"""Community: Kennzahlen anonym senden (Opt-in) und die Vergleichsdaten abrufen.

Gesendet wird ein Report nach docs/report.v1.schema.json: Konfiguration (gerundet, ohne Sensor-IDs),
Tageskennzahlen und die zufällige Installations-ID. Keine Zeitreihen. Nach jedem Senden holt das Add-on
die vom Backend veröffentlichten JSON-Dateien (Übersicht und Peer-Gruppe) und legt sie unter
/data/community.json ab, damit das Dashboard sie ohne weitere Abfrage anzeigen kann.

Ohne Opt-in liest das Add-on nur die öffentlichen Vergleichsdateien (public_stats, höchstens alle 6 Stunden).
Dabei wird nichts gesendet außer der üblichen Anfrage (IP-Adresse).
"""
import hashlib
import json
import os
import threading
import time
from datetime import date, timedelta

import requests

import engine
import settings as config

API_BASE = os.environ.get("HEMS_API_BASE", "https://api.hems-vergleich.org").rstrip("/")
STATE_FILE = os.path.join(engine.DATA_DIR, "community.json")
SCHEMA_VERSION = 1
HERE = os.path.dirname(os.path.abspath(__file__))
MAX_DAYS = 35
POW_START_BITS = 20                # Rechenaufgabe pro Upload, der Server nennt bei Bedarf mehr
POW_MAX_BITS = 24                  # darüber gibt das Add-on auf (etwa 15 Sekunden Rechenzeit)
PUSH_EVERY = 20 * 3600
RETRY_AFTER = 3600
POLL_DELAYS = (3, 10, 30)          # Sekunden; so lange wartet das Add-on auf die neue Aggregation
LOCK = threading.Lock()
PUBLIC_TTL = 6 * 3600              # öffentliche Vergleichsdaten ohne Teilen: höchstens alle 6 Stunden holen
PUBLIC_RETRY = 600                 # nach einem Fehler frühestens nach 10 Minuten wieder versuchen
_public = {"next": 0.0, "data": None}
_public_lock = threading.Lock()
KPI_KEYS = ("cost_actual", "cost_optimum", "cost_reference", "consumption_kwh", "import_kwh", "export_kwh",
            "pv_kwh", "import_optimum_kwh", "export_optimum_kwh", "hp_kwh", "ev_home_kwh", "ev_external_kwh",
            "ev2_home_kwh", "ev2_external_kwh")


class Failed(Exception):
    pass


def addon_version():
    try:
        with open(os.path.join(HERE, "VERSION"), encoding="utf-8") as f:
            return f.read().strip()[:20] or "dev"
    except OSError:
        return "dev"


def _state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save(state):
    os.makedirs(engine.DATA_DIR, exist_ok=True)
    with open(STATE_FILE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(STATE_FILE + ".tmp", STATE_FILE)


def _windows(items):
    return [{"from": w["from"], "to": w["to"], "days": w.get("days", "all")} for w in items or []
            if w.get("from") and w.get("to")]


def _tiers(block):
    return {"quarters": list(block.get("quarters", [])),
            **{key: block.get(key) for key in ("ht_ct", "st_ct", "nt_ct")},
            "ht_windows": _windows(block.get("ht_windows")), "nt_windows": _windows(block.get("nt_windows"))}


def setup_from(settings, info):
    """Alle Geräteeigenschaften aus der Konfiguration. Werte abgeschalteter Geräte werden nicht gesendet."""
    devices = {name: bool(settings["devices"][name]) for name in ("pv", "battery", "hp", "ev")}
    second_car = config.has_second_car(settings)
    devices["ev2"] = second_car
    tariff = settings["tariff"]
    send_m3 = tariff["type"] == "dynamic" and tariff["modul3"]
    setup = {
        "devices": devices,
        "battery_kwh": settings["battery_kwh"] if devices["battery"] else None,
        "ev_kwh": settings["ev_kwh"] if devices["ev"] else None,
        "ev2_kwh": settings["ev2_kwh"] if second_car else None,
        "wallboxes": (2 if settings["two_wallboxes"] else 1) if devices["ev"] else None,
        "hp_max_kw": settings["hp_max_kw"] if devices["hp"] else None,
        "hp_annual_kwh": settings["hp_annual_kwh"] if devices["hp"] else None,
        "tariff": {
            "type": tariff["type"],
            "fixed_ct": tariff["fixed_ct"] if tariff["type"] == "fixed" else None,
            "modul3": bool(tariff["modul3"]) if tariff["type"] == "dynamic" else False,
            "m3": _tiers(tariff["m3"]) if send_m3 else None,
            "tiers": _tiers(tariff["tiers"]) if tariff["type"] == "tiered" else None,
        },
        "feed_in": {"type": settings["feed_in"]["type"],
                    "ct": settings["feed_in"]["ct"] if settings["feed_in"]["type"] == "fixed" else None}
        if devices["pv"] else {"type": "fixed", "ct": None},
        "time_zone": info["time_zone"],
    }
    for name in ("m3", "tiers"):          # nicht belegte Tarifblöcke weglassen statt null senden
        if setup["tariff"][name] is None:
            del setup["tariff"][name]
    return setup


def days_from_storage(settings, today):
    """Vollständige Tage der letzten 35 Tage, die mit der aktuellen Konfiguration gerechnet wurden."""
    fingerprint = engine.fingerprint(settings)
    first = (today - timedelta(days=MAX_DAYS)).isoformat()
    result = []
    for name in engine.stored_days():
        if name < first:
            continue
        data = engine.read(date.fromisoformat(name))
        if not data or not data.get("complete") or data.get("fingerprint") != fingerprint:
            continue
        kpi = {key: data["kpi"].get(key) for key in KPI_KEYS}
        day = {"date": name, "complete": True, "coverage": data.get("coverage", 1.0),
               "efficiency": data.get("efficiency"), "kpi": kpi}
        model = data.get("hp_model")
        if model:
            day["hp_model"] = {"mean_temperature": model["mean_temperature"],
                               "degree_days_year": model["degree_days_year"]}
        result.append(day)
    return result[-MAX_DAYS:]


def build_payload(settings, info, today):
    days = days_from_storage(settings, today)
    if not days:
        raise Failed("Noch keine vollständigen Tage mit der aktuellen Konfiguration berechnet.")
    week = engine.summary()
    summary = {"efficiency": week.get("efficiency"), "days": week["days"]}
    if week.get("efficiency") is not None:
        summary.update(achieved_eur=week["achieved_eur"], potential_eur=week["potential_eur"])
    return {"schema_version": SCHEMA_VERSION, "installation_id": settings["installation_id"],
            "addon_version": addon_version(), "rules_version": engine.RULES_VERSION,
            "hems": settings["hems"], "setup": setup_from(settings, info), "summary_7d": summary, "days": days}


def percentile(value, quantiles):
    """Wie viel Prozent der Gruppe liegen unter dem eigenen Wert. quantiles = p5, p10 ... p95."""
    if value is None or not quantiles:
        return None
    points = [(5 * (i + 1), q) for i, q in enumerate(quantiles)]
    if value <= points[0][1]:
        return 5.0
    if value >= points[-1][1]:
        return 95.0
    for (p0, q0), (p1, q1) in zip(points, points[1:]):
        if q0 <= value <= q1:
            return float(p0) if q1 == q0 else p0 + (p1 - p0) * (value - q0) / (q1 - q0)


def _get(path, stamp):
    response = requests.get(f"{API_BASE}{path}", params={"v": stamp}, timeout=20)
    response.raise_for_status()
    return response.json()


def refresh_stats(candidates, since, sleep=time.sleep):
    """Holt Übersicht und Peer-Gruppe. Wartet kurz, bis die Aggregation nach dem Upload durch ist."""
    meta, stale = None, True
    for delay in (0,) + POLL_DELAYS:
        sleep(delay)
        meta = _get("/data/v1/meta.json", time.time_ns())
        if meta.get("generated_at", 0) >= since:
            stale = False
            break
    stamp = meta.get("generated_at", 0)
    index = _get("/data/v1/peers/index.json", stamp).get("classes", {})
    peer = None
    for class_id in candidates or ["all"]:
        if index.get(class_id, 0) >= 5:
            dist = _get(f"/data/v1/peers/{class_id}.json", stamp)
            peer = {"class": class_id, "n": dist["n"], "q": dist["q"], "window_days": dist.get("window_days", 30),
                    "demo": dist.get("demo", 0)}
            break
    return {"fetched_at": time.time(), "generated_at": stamp, "stale": stale,
            "overview": _get("/data/v1/overview.json", stamp), "peer": peer}


def public_stats():
    """Übersicht (je HEMS) und Verteilung aller Haushalte, ohne Opt-in. Nur Lesezugriffe, gecacht.
    Bei Fehlern bleibt der letzte Stand erhalten (oder None)."""
    with _public_lock:
        now = time.time()
        if now < _public["next"]:
            return _public["data"]
        try:
            stamp = _get("/data/v1/meta.json", time.time_ns()).get("generated_at", 0)
            overview = _get("/data/v1/overview.json", stamp)
            index = _get("/data/v1/peers/index.json", stamp).get("classes", {})
            everyone = None
            if index.get("all", 0) >= 5:
                dist = _get("/data/v1/peers/all.json", stamp)
                everyone = {"n": dist["n"], "q": dist["q"]}
            _public["data"] = {"overview": overview, "all": everyone}
            _public["next"] = now + PUBLIC_TTL
        except (requests.RequestException, ValueError, KeyError):
            _public["next"] = now + PUBLIC_RETRY
        return _public["data"]


def solve_pow(body, bits):
    """Findet eine Nonce, sodass SHA-256 über Body-Hash und Nonce mit `bits` Nullbits beginnt."""
    base = hashlib.sha256()
    base.update(hashlib.sha256(body).hexdigest().encode() + b":")
    shift = 256 - bits
    nonce = 0
    while True:
        attempt = base.copy()
        attempt.update(str(nonce).encode())
        if int.from_bytes(attempt.digest(), "big") >> shift == 0:
            return str(nonce)
        nonce += 1


def _post(body, bits=POW_START_BITS):
    try:
        return requests.post(f"{API_BASE}/v1/reports", data=body, timeout=30,
                             headers={"content-type": "application/json", "x-hems-pow": solve_pow(body, bits)})
    except requests.RequestException as error:
        raise Failed(f"Server nicht erreichbar: {error.__class__.__name__}")


HISTORY_DAYS = 365


def _remember_rank(state, ranking, today):
    """Rang aus der Serverantwort im Verlauf ablegen (ein Eintrag je Tag, der letzte gilt)."""
    if not ranking:
        return
    entry = {"date": today.isoformat(), "rank": ranking["rank"], "n": ranking["n"],
             "percentile": ranking["percentile"], "class": ranking["class"],
             "efficiency": ranking.get("efficiency_7d")}
    history = [h for h in state.get("rank_history", []) if h["date"] != entry["date"]]
    history.append(entry)
    state["rank_history"] = sorted(history, key=lambda h: h["date"])[-HISTORY_DAYS:]


def rank_trend(history, today=None):
    """Aktueller Rang und Veränderung gegenüber dem Eintrag, der etwa 7 Tage zurückliegt (Perzentil-Punkte)."""
    if not history:
        return None
    latest = history[-1]
    older = [h for h in history[:-1] if h["class"] == latest["class"]]
    ref = None
    if older:
        target = (date.fromisoformat(latest["date"]) - timedelta(days=7)).isoformat()
        ref = min(older, key=lambda h: abs((date.fromisoformat(h["date"]) - date.fromisoformat(target)).days))
    return {"latest": latest, "change": None if ref is None else latest["percentile"] - ref["percentile"],
            "since": None if ref is None else ref["date"]}


def push(sleep=time.sleep):
    """Senden und danach Vergleichsdaten abrufen. Wirft Failed mit verständlicher Meldung."""
    with LOCK:
        settings = config.load()
        state = _state()
        state["last_attempt"] = time.time()
        try:
            if not settings["community"]["share"]:
                raise Failed("Teilen ist nicht aktiviert.")
            if config.missing(settings):
                raise Failed("Konfiguration unvollständig.")
            import ha
            from zoneinfo import ZoneInfo
            info = ha.config()
            today = engine.today(ZoneInfo(info["time_zone"]))
            payload = build_payload(settings, info, today)
            started = time.time()
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            response = _post(body)
            if response.status_code == 428:                 # Server verlangt eine schwierigere Rechenaufgabe
                bits = response.json().get("bits", 0)
                if not POW_START_BITS < bits <= POW_MAX_BITS:
                    raise Failed("Server verlangt eine unpassende Rechenaufgabe.")
                response = _post(body, bits)
            if response.status_code != 200:
                detail = ""
                try:
                    detail = "; ".join(response.json().get("details", []) or [response.json().get("error", "")])[:300]
                except ValueError:
                    pass
                raise Failed(f"Server lehnt den Report ab (HTTP {response.status_code}) {detail}".strip())
            reply = response.json()
            candidates = reply.get("candidates") or ["all"]
            _remember_rank(state, reply.get("ranking"), engine.today(ZoneInfo(info["time_zone"])))
            state.update(last_push=time.time(), last_error=None, sent_days=len(payload["days"]),
                         own_efficiency=payload["summary_7d"]["efficiency"])
            _save(state)
            try:
                state["stats"] = refresh_stats(candidates, started, sleep)
            except (requests.RequestException, ValueError, KeyError) as error:
                state["stats_error"] = f"Vergleichsdaten nicht abrufbar: {error.__class__.__name__}"
            else:
                state.pop("stats_error", None)
            _save(state)
            return state
        except Failed as error:
            state["last_error"] = str(error)
            _save(state)
            raise


def status():
    settings = config.load()
    state = _state()
    stats = state.get("stats") or {}
    week = engine.summary()
    own = week.get("efficiency")
    peer = stats.get("peer")
    return {
        "share": settings["community"]["share"], "hems": settings["hems"],
        "own_efficiency": own,
        "week": {"days": week["days"], "potential_eur": week.get("potential_eur")},
        "public": public_stats(),
        "last_push": state.get("last_push"), "last_error": state.get("last_error"),
        "stats_error": state.get("stats_error"), "sent_days": state.get("sent_days"),
        "overview": stats.get("overview"), "stale": stats.get("stale"),
        "ranking": {"trend": rank_trend(state.get("rank_history", [])),
                    "history": state.get("rank_history", [])[-90:]},
        "peer": None if not peer else {**peer, "own": own, "rank": percentile(own, peer["q"])},
    }


def delete_remote():
    """Löscht die Daten auf dem Server, schaltet das Teilen ab und vergibt eine neue Installations-ID."""
    with LOCK:
        settings = config.load()
        try:
            response = requests.delete(f"{API_BASE}/v1/installations/{settings['installation_id']}", timeout=30)
        except requests.RequestException as error:
            raise Failed(f"Server nicht erreichbar: {error.__class__.__name__}")
        if response.status_code != 200:
            raise Failed(f"Löschen fehlgeschlagen (HTTP {response.status_code})")
        config.update({"community": {"share": False}})
        config.rotate_installation_id()
        try:
            os.remove(STATE_FILE)
        except OSError:
            pass


def scheduler(poll=300):
    """Sendet täglich, solange das Teilen aktiv ist; nach einem Fehler frühestens nach einer Stunde."""
    while True:
        time.sleep(poll)
        try:
            if not config.load()["community"]["share"]:
                continue
            state = _state()
            now = time.time()
            if now - state.get("last_push", 0) < PUSH_EVERY or now - state.get("last_attempt", 0) < RETRY_AFTER:
                continue
            push()
        except Failed:
            pass
        except Exception as error:
            print(f"Community: {error!r}", flush=True)
