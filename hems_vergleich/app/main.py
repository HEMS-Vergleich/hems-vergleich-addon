"""HEMS-Vergleich Add-on: Dashboard und Konfiguration.

Alles wird lokal gerechnet. Nach außen gehen Abfragen von Börsenpreisen (energy-charts.info) und Wetter
(open-meteo.com, mit auf zwei Nachkommastellen gerundetem Standort) sowie, nur nach Opt-in, die
Kennzahlen an api.hems-vergleich.org (siehe community.py).
"""
import json
import os
import threading
from datetime import date

import requests
from flask import Flask, jsonify, render_template, request

import community
import engine
import ha
import settings as config

PORT = int(os.environ.get("PORT", "8099"))
HERE = os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__)


def hems_list():
    with open(os.path.join(HERE, "hems_list.json"), encoding="utf-8") as f:
        return json.load(f)


@app.context_processor
def status_context():
    return {"missing": config.missing(config.load()), "has_results": bool(engine.stored_days())}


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
    return jsonify({"ok": True, "missing": config.missing(current)})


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


def compute_job():
    def progress(done, total):
        job.update(done=done, total=total)

    ok, error = False, None
    try:
        report = engine.run_recent(days=7, force=True, progress=progress)
        ok = any(item["ok"] for item in report)
        if not ok:
            error = report[-1]["note"] or "Keine Messwerte"
    except requests.RequestException as exception:
        error = f"Home Assistant nicht erreichbar: {exception}"
    except Exception as exception:
        app.logger.exception("Berechnung fehlgeschlagen")
        error = f"Berechnung fehlgeschlagen: {exception}"
    job.update(running=False, ok=ok, error=error)


@app.post("/api/compute")
def api_compute():
    gaps = config.missing(config.load())
    if gaps:
        return jsonify({"error": "Konfiguration unvollständig", "missing": gaps}), 400
    with job_lock:
        if not job["running"]:
            job.update(run=job["run"] + 1, running=True, done=0, total=0, ok=None, error=None)
            threading.Thread(target=compute_job, daemon=True).start()
    return jsonify(job), 202


@app.get("/api/compute")
def api_compute_status():
    return jsonify(job)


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


@app.get("/api/day")
def api_day():
    try:
        day = date.fromisoformat(request.args.get("date", ""))
    except ValueError:
        try:
            from zoneinfo import ZoneInfo
            day = engine.today(ZoneInfo(ha.config()["time_zone"]))
        except requests.RequestException as error:
            return jsonify({"error": f"Home Assistant nicht erreichbar: {error}"}), 502
    if config.missing(config.load()):
        stored = engine.read(day)
        return jsonify({"date": day.isoformat(), "data": stored, "note": None, "week": engine.summary()})
    data, note = engine.get(day)
    return jsonify({"date": day.isoformat(), "data": data, "note": note, "week": engine.summary()})


if __name__ == "__main__":
    threading.Thread(target=engine.scheduler, daemon=True).start()
    threading.Thread(target=community.scheduler, daemon=True).start()
    app.run(host="0.0.0.0", port=PORT, threaded=True)
