"""HEMS Vergleich, Add-on v0.1: Dashboard und Konfiguration.

Alles wird lokal aus der Home-Assistant-Historie gerechnet. Es wird nichts gesendet.
"""
import json
import os
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import requests
from flask import Flask, jsonify, render_template, request

DATA_DIR = os.environ.get("DATA_DIR", "/data")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
HA_URL = os.environ.get("HA_URL", "http://supervisor/core/api")
HA_TOKEN = os.environ.get("SUPERVISOR_TOKEN", "")
PORT = int(os.environ.get("PORT", "8099"))

# Messwerte, die der Nutzer zuordnet. "energy" = kumulierter Zähler (kWh oder Wh).
ROLES = [
    ("grid_import", "Netzbezug (Zähler)", "energy", True),
    ("grid_export", "Netzeinspeisung (Zähler)", "energy", True),
    ("pv_energy", "PV-Erzeugung (Zähler)", "energy", False),
    ("price", "Strompreis (dynamischer Tarif, optional)", "price", False),
]

DEFAULTS = {
    "installation_id": "",
    "entities": {},
    "tariff_type": "fixed",  # fixed | dynamic
    "fixed_price_ct": 35.0,
    "feed_in_ct": 8.0,
    "setup": {
        "pv_kwp": None,
        "battery_kwh": None,
        "heat_pump": False,
        "ev": False,
    },
    "share_opt_in": False,
}

app = Flask(__name__)


def load_settings():
    settings = json.loads(json.dumps(DEFAULTS))
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            saved = json.load(f)
        for key, value in saved.items():
            if isinstance(value, dict) and isinstance(settings.get(key), dict):
                settings[key].update(value)
            else:
                settings[key] = value
    except FileNotFoundError:
        pass
    if not settings["installation_id"]:
        settings["installation_id"] = uuid.uuid4().hex
        save_settings(settings)
    return settings


def save_settings(settings):
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2, ensure_ascii=False)


def ha_get(path, **params):
    response = requests.get(
        f"{HA_URL}{path}",
        headers={"Authorization": f"Bearer {HA_TOKEN}"},
        params=params,
        timeout=60,
    )
    response.raise_for_status()
    return response.json()


def to_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def energy_factor(unit):
    """Faktor nach kWh."""
    unit = (unit or "").strip().lower()
    if unit == "wh":
        return 0.001
    if unit == "mwh":
        return 1000.0
    return 1.0


def price_factor(unit):
    """Faktor nach EUR/kWh."""
    unit = (unit or "").lower()
    if "ct" in unit or "cent" in unit:
        return 0.01
    return 1.0


def daily_energy(samples, factor):
    """Tagesverbrauch aus einem kumulierten Zähler. Rücksetzer werden übersprungen."""
    days = defaultdict(float)
    previous = None
    for ts, value in samples:
        if previous is not None:
            delta = value - previous
            if delta > 0:
                days[ts.astimezone().date().isoformat()] += delta * factor
        previous = value
    return days


def daily_mean(samples, factor):
    sums = defaultdict(lambda: [0.0, 0])
    for ts, value in samples:
        entry = sums[ts.astimezone().date().isoformat()]
        entry[0] += value * factor
        entry[1] += 1
    return {day: total / count for day, (total, count) in sums.items() if count}


def parse_time(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def fetch_samples(entity_ids, start):
    """Historie je Entität als Liste (Zeit, Zahl)."""
    result = {entity_id: [] for entity_id in entity_ids}
    if not entity_ids:
        return result
    data = ha_get(
        f"/history/period/{start.isoformat()}",
        filter_entity_id=",".join(entity_ids),
        minimal_response="",
        no_attributes="",
    )
    for series in data:
        if not series:
            continue
        entity_id = series[0].get("entity_id")
        for point in series:
            value = to_float(point.get("state"))
            stamp = point.get("last_changed") or point.get("last_updated")
            if value is not None and stamp:
                result.setdefault(entity_id, []).append((parse_time(stamp), value))
    return result


def entity_unit(entity_id):
    try:
        return ha_get(f"/states/{entity_id}").get("attributes", {}).get("unit_of_measurement")
    except requests.RequestException:
        return None


@app.get("/")
def dashboard():
    return render_template("dashboard.html", page="dashboard")


@app.get("/config")
def config_page():
    return render_template("config.html", page="config", roles=ROLES)


@app.get("/api/settings")
def api_get_settings():
    return jsonify(load_settings())


@app.post("/api/settings")
def api_set_settings():
    incoming = request.get_json(force=True) or {}
    settings = load_settings()
    allowed = ("entities", "tariff_type", "fixed_price_ct", "feed_in_ct", "setup")
    for key in allowed:
        if key in incoming:
            settings[key] = incoming[key]
    # Teilen bleibt in v0.1 aus, es gibt noch keinen Empfänger.
    settings["share_opt_in"] = False
    save_settings(settings)
    return jsonify({"ok": True})


@app.get("/api/entities")
def api_entities():
    try:
        states = ha_get("/states")
    except requests.RequestException as error:
        return jsonify({"error": str(error)}), 502
    items = []
    for state in states:
        entity_id = state["entity_id"]
        if not entity_id.startswith("sensor."):
            continue
        attributes = state.get("attributes", {})
        items.append(
            {
                "id": entity_id,
                "name": attributes.get("friendly_name", entity_id),
                "unit": attributes.get("unit_of_measurement", ""),
                "device_class": attributes.get("device_class", ""),
            }
        )
    items.sort(key=lambda item: item["name"].lower())
    return jsonify(items)


@app.get("/api/summary")
def api_summary():
    days = max(1, min(int(request.args.get("days", 7)), 90))
    settings = load_settings()
    entities = settings["entities"]
    configured = {role: entities.get(role) for role, *_ in ROLES if entities.get(role)}
    if not configured.get("grid_import") or not configured.get("grid_export"):
        return jsonify({"configured": False})

    start = datetime.now(timezone.utc) - timedelta(days=days)
    try:
        samples = fetch_samples(list(configured.values()), start)
    except requests.RequestException as error:
        return jsonify({"configured": True, "error": f"Home Assistant nicht erreichbar: {error}"}), 502

    series = {}
    for role, entity_id in configured.items():
        unit = entity_unit(entity_id)
        if role == "price":
            series[role] = daily_mean(samples[entity_id], price_factor(unit))
        else:
            series[role] = daily_energy(samples[entity_id], energy_factor(unit))

    day_list = sorted(set().union(*[set(values) for values in series.values()]))
    fixed_price = settings["fixed_price_ct"] / 100
    feed_in = settings["feed_in_ct"] / 100
    rows = []
    for day in day_list:
        imported = series["grid_import"].get(day, 0.0)
        exported = series["grid_export"].get(day, 0.0)
        pv = series.get("pv_energy", {}).get(day)
        if settings["tariff_type"] == "dynamic" and day in series.get("price", {}):
            price = series["price"][day]
        else:
            price = fixed_price
        cost = imported * price - exported * feed_in
        rows.append(
            {
                "day": day,
                "import_kwh": round(imported, 2),
                "export_kwh": round(exported, 2),
                "pv_kwh": None if pv is None else round(pv, 2),
                "price_eur_kwh": round(price, 4),
                "cost_eur": round(cost, 2),
            }
        )

    totals = {
        "import_kwh": round(sum(r["import_kwh"] for r in rows), 1),
        "export_kwh": round(sum(r["export_kwh"] for r in rows), 1),
        "pv_kwh": round(sum(r["pv_kwh"] or 0 for r in rows), 1) if "pv_energy" in series else None,
        "cost_eur": round(sum(r["cost_eur"] for r in rows), 2),
    }
    return jsonify(
        {
            "configured": True,
            "days": days,
            "tariff_type": settings["tariff_type"],
            "rows": rows,
            "totals": totals,
            # Baseline und Optimum folgen mit dem Optimierer (Roadmap Schritt 2 und 3).
            "baseline_eur": None,
            "optimum_eur": None,
        }
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=PORT)
