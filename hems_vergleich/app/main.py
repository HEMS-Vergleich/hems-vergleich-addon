"""HEMS-Vergleich Add-on: Dashboard und Konfiguration.

Alles wird lokal gerechnet. Nach außen gehen nur Abfragen von Börsenpreisen (energy-charts.info)
und Wetter (open-meteo.com, mit auf zwei Nachkommastellen gerundetem Standort).
"""
import json
import os
import threading
from datetime import date

import requests
from flask import Flask, jsonify, render_template, request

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


@app.post("/api/compute")
def api_compute():
    gaps = config.missing(config.load())
    if gaps:
        return jsonify({"error": "Konfiguration unvollständig", "missing": gaps}), 400
    try:
        report = engine.run_recent(days=7, force=True)
    except requests.RequestException as error:
        return jsonify({"error": f"Home Assistant nicht erreichbar: {error}"}), 502
    if not any(item["ok"] for item in report):
        return jsonify({"error": report[-1]["note"] or "Keine Messwerte", "report": report}), 422
    return jsonify({"ok": True, "report": report})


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
    app.run(host="0.0.0.0", port=PORT, threaded=True)
