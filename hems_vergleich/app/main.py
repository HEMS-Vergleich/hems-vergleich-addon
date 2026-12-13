"""HEMS-Vergleich Add-on: Dashboard und Konfiguration.

Alles wird lokal gerechnet. Nach außen gehen Abfragen von Börsenpreisen (energy-charts.info) und Wetter
(open-meteo.com, mit auf zwei Nachkommastellen gerundetem Standort), bei § 14a Modul 3 der Abruf der
Netzentgelt-Datenbank (netz.py, ohne eigene Angaben) sowie, nur nach Opt-in, die Kennzahlen an api.hems-vergleich.org (siehe community.py).
"""
import json
import os
import threading
import time
from zoneinfo import ZoneInfo
from datetime import date

import requests
from flask import Flask, jsonify, render_template, request

import community
import engine
import ha
import netz
import settings as config

PORT = int(os.environ.get("PORT", "8099"))
HERE = os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__)


def hems_list():
    with open(os.path.join(HERE, "hems_list.json"), encoding="utf-8") as f:
        return json.load(f)


@app.context_processor
def status_context():
    settings = config.load()
    return {"missing": config.missing(settings), "has_results": bool(engine.stored_days()),
            "sharing": settings["community"]["share"],
            "tariff_outdated": netz.outdated(settings), "year": netz.current_year()}


@app.get("/")
def dashboard():
    return render_template("dashboard.html", page="dashboard")


@app.get("/config")
def config_page():
    return render_template("config.html", page="config")


@app.get("/api/settings")
def api_get_settings():
    current = config.load()
    return jsonify({"settings": current, "missing": config.missing(current)})


@app.post("/api/settings")
def api_set_settings():
    incoming = request.get_json(silent=True)
    if not isinstance(incoming, dict):
        return jsonify({"error": "ungültige Daten"}), 400
    current = config.update(incoming)
    schedule_recompute()
    return jsonify({"ok": True, "missing": config.missing(current)})


@app.get("/api/netz")
def api_netz():
    try:
        return jsonify(netz.operators())
    except netz.Failed as error:
        return jsonify({"error": str(error)}), 502


@app.post("/api/netz/apply")
def api_netz_apply():
    """Modul-3-Werte eines Netzbetreibers abrufen und in die Einstellungen übernehmen."""
    body = request.get_json(silent=True) or {}
    try:
        result = netz.tariff_for(body.get("id", ""))
    except netz.Failed as error:
        return jsonify({"error": str(error)}), 502
    result["previous"] = config.load()["tariff"]["m3"]
    current = config.update({"tariff": {"m3": result["m3"]}, "grid_operator": result["operator"]})
    schedule_recompute()
    return jsonify({**result, "missing": config.missing(current)})


@app.get("/api/entities")
def api_entities():
    try:
        return jsonify(ha.entities())
    except requests.RequestException as error:
        return jsonify({"error": f"Home Assistant nicht erreichbar: {error}"}), 502


@app.get("/api/hems")
def api_hems():
    return jsonify(hems_list())


# Die Berechnung läuft im Hintergrund: Eine Anfrage, die bis zum Ende offen bleibt, kann
# unterwegs abreißen (Browser meldet dann nur "Failed to fetch"). Die Seite fragt den Stand ab.
job = {"run": 0, "running": False, "done": 0, "total": 0, "ok": None, "error": None}
job_lock = threading.Lock()


def compute_job(force=True):
    def progress(done, total):
        job.update(done=done, total=total)

    ok, error = False, None
    try:
        report = engine.run_recent(days=7, force=force, progress=progress)
        ok = any(item["ok"] for item in report)
        if not ok:
            error = report[-1]["note"] or "Keine Messwerte"
    except requests.RequestException as exception:
        error = f"Home Assistant nicht erreichbar: {exception}"
    except Exception as exception:
        app.logger.exception("Berechnung fehlgeschlagen")
        error = f"Berechnung fehlgeschlagen: {exception}"
    job.update(running=False, ok=ok, error=error)


def start_job(force):
    with job_lock:
        if job["running"]:
            return
        job.update(run=job["run"] + 1, running=True, done=0, total=0, ok=None, error=None)
        threading.Thread(target=compute_job, args=(force,), daemon=True).start()


# Nach einer geänderten Einstellung sind die gespeicherten Tage veraltet (anderer Fingerabdruck).
# Dann rechnen wir sie von selbst neu, gebündelt, damit mehrere Eingaben nur einen Lauf auslösen.
RECOMPUTE_DELAY = float(os.environ.get("RECOMPUTE_DELAY", "15"))
_recompute = {"timer": None, "auto": 0.0}
_recompute_lock = threading.Lock()


def _recompute_now():
    with _recompute_lock:
        _recompute["timer"] = None
    if config.missing(config.load()):
        return
    if job["running"]:
        schedule_recompute()
        return
    start_job(force=False)


def schedule_recompute():
    with _recompute_lock:
        if _recompute["timer"]:
            _recompute["timer"].cancel()
        timer = threading.Timer(RECOMPUTE_DELAY, _recompute_now)
        timer.daemon = True
        _recompute["timer"] = timer
        timer.start()


@app.post("/api/compute")
def api_compute():
    gaps = config.missing(config.load())
    if gaps:
        return jsonify({"error": "Konfiguration unvollständig", "missing": gaps}), 400
    start_job(force=True)
    return jsonify(job), 202


@app.get("/api/compute")
def api_compute_status():
    return jsonify({**job, "last": engine.last_computed()})


@app.get("/api/community")
def api_community():
    return jsonify(community.status())


@app.get("/api/community/preview")
def api_community_preview():
    """Genau der Inhalt, der gesendet würde (ohne Absenden)."""
    try:
        info = ha.config()
        payload = community.build_payload(config.load(), info, engine.today(ZoneInfo(info["time_zone"])))
    except community.Failed as error:
        return jsonify({"error": str(error)}), 409
    except requests.RequestException as error:
        return jsonify({"error": f"Home Assistant nicht erreichbar: {error}"}), 502
    return jsonify(payload)


@app.post("/api/community/push")
def api_community_push():
    if not config.load()["community"]["share"]:
        return jsonify({"error": "Teilen ist nicht aktiviert."}), 400
    try:
        community.push()
    except community.Failed as error:
        return jsonify({"error": str(error)}), 502
    return jsonify(community.status())


@app.post("/api/community/delete")
def api_community_delete():
    try:
        community.delete_remote()
    except community.Failed as error:
        return jsonify({"error": str(error)}), 502
    return jsonify({"ok": True, "installation_id": config.load()["installation_id"]})


def week_summary():
    week = engine.summary()
    week["recomputing"] = bool(job["running"] or _recompute["timer"] or engine.BUSY["count"])
    if (not week["days"] and not week["recomputing"] and not config.missing(config.load())
            and time.time() - _recompute["auto"] > 600):
        # Nichts Aktuelles gespeichert und kein Lauf unterwegs: jetzt anstoßen, nicht erst im Stundentakt.
        # Höchstens alle 10 Minuten, falls es wirklich an fehlenden Daten liegt.
        _recompute["auto"] = time.time()
        schedule_recompute()
        week["recomputing"] = True
    return week


@app.get("/api/day")
def api_day():
    try:
        day = date.fromisoformat(request.args.get("date", ""))
    except ValueError:
        try:
            day = engine.today(ZoneInfo(ha.config()["time_zone"]))
        except requests.RequestException as error:
            return jsonify({"error": f"Home Assistant nicht erreichbar: {error}"}), 502
    if config.missing(config.load()):
        stored = engine.read(day)
        return jsonify({"date": day.isoformat(), "data": stored, "note": None, "week": week_summary()})
    data, note = engine.get(day)
    return jsonify({"date": day.isoformat(), "data": data, "note": note, "week": week_summary()})


@app.get("/api/range")
def api_range():
    period = request.args.get("period", "")
    if period not in ("week", "month", "year"):
        return jsonify({"error": "Zeitraum unbekannt"}), 400
    try:
        anchor = date.fromisoformat(request.args.get("date", ""))
    except ValueError:
        try:
            anchor = engine.today(ZoneInfo(ha.config()["time_zone"]))
        except requests.RequestException as error:
            return jsonify({"error": f"Home Assistant nicht erreichbar: {error}"}), 502
    return jsonify(engine.aggregate(period, anchor))


if __name__ == "__main__":
    threading.Thread(target=engine.scheduler, daemon=True).start()
    threading.Thread(target=community.scheduler, daemon=True).start()
    app.run(host="0.0.0.0", port=PORT, threaded=True)
