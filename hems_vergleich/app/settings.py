"""Einstellungen laden, speichern und auf Vollständigkeit prüfen."""
import json
import os
import threading
import uuid

DATA_DIR = os.environ.get("DATA_DIR", "/data")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
LOCK = threading.Lock()

DEFAULTS = {
    "version": 2,
    "installation_id": "",
    "hems": "",
    "devices": {"pv": False, "battery": False, "hp": False, "ev": False, "ev2": False},
    "entities": {
        "grid_import": "", "grid_export": "", "pv_power": "",
        "battery_soc": "", "ev_soc": "", "ev2_soc": "",
    },
    "grid_invert": False,
    "battery_kwh": None,
    "ev_kwh": None,
    "ev2_kwh": None,
    "two_wallboxes": False,
    "hp_max_kw": None,
    "hp_annual_kwh": None,
    "tariff": {
        "type": "dynamic",
        "fixed_ct": None,
        "modul3": False,
        "m3": {"quarters": [1, 2, 3, 4], "ht_ct": None, "st_ct": None, "nt_ct": None,
               "ht_windows": [], "nt_windows": []},
        "tiers": {"ht_ct": None, "st_ct": None, "nt_ct": None, "ht_windows": [], "nt_windows": []},
    },
    "feed_in": {"type": "fixed", "ct": 7.8},
    # Woher die Modul-3-Werte stammen (nur für die Erinnerung zum Jahreswechsel, wird nicht gesendet)
    "grid_operator": {"id": "", "name": "", "year": None, "status": ""},
    "community": {"share": False},
}


def _merge(base, incoming):
    for key, value in incoming.items():
        if key not in base:
            continue
        if isinstance(base[key], dict):
            if isinstance(value, dict):
                _merge(base[key], value)
        else:
            base[key] = value


def _migrate(saved):
    """Einstellungen aus Version 0.2 übernehmen. Die alten Zählersensoren passen nicht mehr."""
    setup = saved.get("setup", {})
    return {
        "installation_id": saved.get("installation_id", ""),
        "devices": {
            "pv": bool((saved.get("entities") or {}).get("pv_energy") or setup.get("pv_kwp")),
            "battery": bool(setup.get("battery_kwh")),
            "hp": bool(setup.get("heat_pump")),
            "ev": bool(setup.get("ev")),
        },
        "battery_kwh": setup.get("battery_kwh"),
        "feed_in": {"ct": saved.get("feed_in_ct", 7.8)},
    }


def load():
    settings = json.loads(json.dumps(DEFAULTS))
    saved = None
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        pass
    if saved is not None:
        _merge(settings, saved if saved.get("version") == 2 else _migrate(saved))
    if not settings["installation_id"]:
        settings["installation_id"] = uuid.uuid4().hex
        _write(settings)
    return settings


def rotate_installation_id():
    """Neue zufällige ID, z. B. nach dem Löschen der Daten auf dem Server."""
    with LOCK:
        settings = load()
        settings["installation_id"] = uuid.uuid4().hex
        _write(settings)
        return settings["installation_id"]


def _write(settings):
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(SETTINGS_FILE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2, ensure_ascii=False)
    os.replace(SETTINGS_FILE + ".tmp", SETTINGS_FILE)


def update(incoming):
    with LOCK:
        settings = load()
        _merge(settings, {k: v for k, v in incoming.items() if k not in ("version", "installation_id")})
        _write(settings)
        return settings


def has_second_car(settings):
    """Das zweite Auto zählt nur zusammen mit dem ersten."""
    return bool(settings["devices"]["ev"] and settings["devices"].get("ev2"))


def _positive(value):
    return isinstance(value, (int, float)) and value > 0


def missing(settings):
    """Was für eine Berechnung noch fehlt, in Klartext."""
    devices, entities = settings["devices"], settings["entities"]
    result = []
    if not entities["grid_import"]:
        result.append("Sensor für den Strombezug")
    if devices["pv"]:
        if not entities["pv_power"]:
            result.append("Sensor für die PV-Leistung")
        if settings["feed_in"]["type"] == "fixed" and settings["feed_in"]["ct"] is None:
            result.append("Einspeisevergütung")
    if devices["battery"]:
        if not _positive(settings["battery_kwh"]):
            result.append("Kapazität des Heimspeichers")
        if not entities["battery_soc"]:
            result.append("Ladestand-Sensor des Heimspeichers")
    if devices["ev"]:
        if not _positive(settings["ev_kwh"]):
            result.append("Batteriegröße des E-Autos")
        if not entities["ev_soc"]:
            result.append("Ladestand-Sensor des E-Autos")
    if has_second_car(settings):
        if not _positive(settings["ev2_kwh"]):
            result.append("Batteriegröße des zweiten E-Autos")
        if not entities["ev2_soc"]:
            result.append("Ladestand-Sensor des zweiten E-Autos")
    if devices["hp"]:
        if not _positive(settings["hp_max_kw"]):
            result.append("Maximale elektrische Leistung der Wärmepumpe")
        if not _positive(settings["hp_annual_kwh"]):
            result.append("Jahresstromverbrauch der Wärmepumpe")
    if not any(devices[k] for k in ("battery", "hp", "ev")):
        result.append("Mindestens ein verschiebbares Gerät (Speicher, Wärmepumpe oder E-Auto)")
    tariff = settings["tariff"]
    if tariff["type"] == "fixed" and not _positive(tariff["fixed_ct"]):
        result.append("Arbeitspreis")
    for active, block, name in ((tariff["type"] == "tiered", "tiers", "Stufentarif"),
                                (tariff["type"] == "dynamic" and tariff["modul3"], "m3", "Modul 3")):
        if not active:
            continue
        data = tariff[block]
        if data["st_ct"] is None:
            result.append(f"{name}: Preis Standardstufe")
        for key, label in (("ht", "Hochtarif"), ("nt", "Niedertarif")):
            if data[f"{key}_windows"] and data[f"{key}_ct"] is None:
                result.append(f"{name}: Preis {label}")
        if not data["ht_windows"] and not data["nt_windows"]:
            result.append(f"{name}: mindestens ein Zeitfenster")
    return result
