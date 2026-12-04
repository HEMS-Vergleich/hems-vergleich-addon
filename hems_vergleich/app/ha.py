"""Zugriff auf Home Assistant (Core-API über den Supervisor)."""
import os
from datetime import datetime

import requests

HA_URL = os.environ.get("HA_URL", "http://supervisor/core/api")


def token():
    """Supervisor-Token. Unter s6-overlay fehlt es in der Umgebung des CMD-Prozesses,
    liegt dann aber als Datei vor."""
    value = os.environ.get("SUPERVISOR_TOKEN")
    if value:
        return value
    try:
        with open("/run/s6/container_environment/SUPERVISOR_TOKEN", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def get(path, **params):
    response = requests.get(
        f"{HA_URL}{path}",
        headers={"Authorization": f"Bearer {token()}"},
        params=params,
        timeout=60,
    )
    response.raise_for_status()
    return response.json()


def entities():
    items = []
    for state in get("/states"):
        entity_id = state["entity_id"]
        if not entity_id.startswith(("sensor.", "input_number.", "number.")):
            continue
        attributes = state.get("attributes", {})
        items.append({
            "id": entity_id,
            "name": attributes.get("friendly_name", entity_id),
            "unit": attributes.get("unit_of_measurement", ""),
            "device_class": attributes.get("device_class", ""),
            "state": state.get("state", ""),
        })
    items.sort(key=lambda item: item["name"].lower())
    return items


def unit_of(entity_id):
    return get(f"/states/{entity_id}").get("attributes", {}).get("unit_of_measurement", "")


def config():
    data = get("/config")
    return {
        "latitude": data.get("latitude"),
        "longitude": data.get("longitude"),
        "time_zone": data.get("time_zone") or "Europe/Berlin",
    }


def history(entity_ids, start, end):
    """Je Entität eine Liste (Unix-Sekunden, Zahl oder None bei nicht verfügbar)."""
    result = {entity_id: [] for entity_id in entity_ids}
    if not entity_ids:
        return result
    data = get(
        f"/history/period/{start.isoformat()}",
        end_time=end.isoformat(),
        filter_entity_id=",".join(entity_ids),
        minimal_response="",
        no_attributes="",
    )
    for series in data:
        if not series:
            continue
        entity_id = series[0].get("entity_id")
        points = []
        for point in series:
            stamp = point.get("last_changed") or point.get("last_updated")
            if not stamp:
                continue
            try:
                value = float(point.get("state"))
            except (TypeError, ValueError):
                value = None
            if value is not None and value != value:
                value = None
            points.append((datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp(), value))
        points.sort(key=lambda p: p[0])
        result[entity_id] = points
    return result
