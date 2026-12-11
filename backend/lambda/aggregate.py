"""Aggregation: liest alle Installationen und schreibt die öffentlichen JSON-Dateien nach public/data/v1/.

Läuft stündlich und nach jedem Upload (dann höchstens alle DEBOUNCE Sekunden). Peer-Gruppen für die App
gibt es ab MIN_GROUP Installationen; Übersicht und Punktwolke der Webseite zeigen jede Installation.
"""
import json
import os
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import boto3
from botocore.exceptions import ClientError

import peers
import potential

BUCKET = os.environ["DATA_BUCKET"]
DEBOUNCE = int(os.environ.get("DEBOUNCE_SECONDS", "300"))
PREFIX = "public/data/v1/"
CACHE = "public, max-age=30"
s3 = boto3.client("s3")


def put(key, data):
    s3.put_object(Bucket=BUCKET, Key=PREFIX + key, ContentType="application/json", CacheControl=CACHE,
                  Body=json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())


def read(key):
    try:
        return json.loads(s3.get_object(Bucket=BUCKET, Key=key)["Body"].read())
    except ClientError as error:
        if error.response["Error"]["Code"] in ("NoSuchKey", "404"):
            return None
        raise


def keys(prefix):
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=BUCKET, Prefix=prefix):
        for item in page.get("Contents", []):
            yield item["Key"]


def stats(values):
    dist = peers.distribution(values)
    if not dist:
        return None
    q = dist["q"]            # Index 1 = p10, 4 = p25, 9 = p50, 14 = p75, 17 = p90
    return {"n": dist["n"], "p10": q[1], "p25": q[4], "p50": q[9], "p75": q[14], "p90": q[17]}


def open_stats(values):
    """Wie stats, aber ohne Mindestgröße: für die Webseite wird jede Gruppe gezeigt."""
    if not values:
        return None
    ordered = sorted(values)
    q = {f"p{p}": round(peers.quantile(ordered, p / 100), 1) for p in (10, 25, 50, 75, 90)}
    return {"n": len(ordered), **q}


def group_table(groups, label_key="name", by_median=False):
    rows = []
    for name, values in groups.items():
        entry = open_stats(values)
        if entry:
            rows.append({label_key: name, **entry})
    rows.sort(key=(lambda r: (-r["p50"], -r["n"])) if by_median else (lambda r: -r["n"]))
    return rows


DEMO_UNTIL = 20   # Testinstallationen werden gezeigt, solange es weniger echte Installationen gibt


def demo_today(record):
    """Testinstallationen altern nicht: ihr Fenster endet am Tag nach ihrem letzten Datentag."""
    last = max(record.get("days", {}) or ["2000-01-01"])
    return datetime.fromisoformat(last).date() + timedelta(days=1)


def point(record, value, today):
    parts = potential.components(record, today, peers.WINDOW_DAYS)
    devices = record["setup"]["devices"]
    return {"e": round(value, 1), "x": potential.score(parts), "h": record.get("hems") or "Keine Angabe",
            "pv": parts["pv_kwp"], "bat": parts["battery_kwh"], "ev": parts["ev_kwh"], "hp": parts["hp_kw"],
            "cars": 2 if devices.get("ev") and devices.get("ev2") else 1 if devices.get("ev") else 0,
            "wb": record["setup"].get("wallboxes") or 0, "t": parts["tariff"], "m3": parts["modul3"],
            "demo": bool(record.get("dummy"))}


def handler(event, context):
    now = time.time()
    meta = read(PREFIX + "meta.json")
    if event.get("source") == "ingest" and meta and now - meta.get("generated_at", 0) < DEBOUNCE:
        return {"skipped": True}

    today = datetime.now(timezone.utc).date()
    recent = (today - timedelta(days=30)).isoformat()
    with ThreadPoolExecutor(max_workers=16) as pool:
        records = [r for r in pool.map(read, list(keys("installations/"))) if r]

    real = [peers.carry_forward(r, today) for r in records if not r.get("dummy")]
    show_demo = len(real) < DEMO_UNTIL
    contributing, active, points = [], 0, []
    for record in real:
        if record.get("last_received", "") >= recent:
            active += 1
        value = peers.efficiency_30d(record, today)
        if value is not None:
            contributing.append((record, value))
            points.append(point(record, value, today))
    # Testinstallationen zählen, solange es weniger als DEMO_UNTIL echte gibt: für die Webseite (Übersicht, Punktwolke)
    # und für die Peer-Gruppen der App (so sieht man von Anfang an eine Auswertung). Gruppen nennen ihre Zahl in "demo".
    web = list(contributing)
    demos = []
    if show_demo:
        for record in records:
            if record.get("dummy"):
                day = demo_today(record)
                value = peers.efficiency_30d(record, day)
                if value is not None:
                    web.append((record, value))
                    demos.append((record, value, day))
                    points.append(point(record, value, day))

    ratios = [r for r in (peers.solar_ratio(record, today) for record, _ in contributing) if r is not None]
    cuts = None
    if len(ratios) >= peers.SOLAR_MIN_PV:
        ordered = sorted(ratios)
        cuts = [round(peers.quantile(ordered, 1 / 3), 3), round(peers.quantile(ordered, 2 / 3), 3)]
    by_class = defaultdict(list)
    by_class7 = defaultdict(list)
    for record in real:
        value7 = peers.efficiency_7d(record, today)
        if value7 is None:
            continue
        band = peers.solar_band(peers.solar_ratio(record, today), cuts)
        for class_id in peers.class_ids(record["setup"], band):
            by_class7[class_id].append(round(value7))
    demo_count = defaultdict(int)
    for record, value, day in demos:
        band = peers.solar_band(peers.solar_ratio(record, day), cuts)
        value7 = peers.efficiency_7d(record, day)
        for class_id in peers.class_ids(record["setup"], band):
            by_class[class_id].append(value)
            demo_count[class_id] += 1
            if value7 is not None:
                by_class7[class_id].append(round(value7))
    by_hems = defaultdict(list)
    by_devices = defaultdict(list)
    by_tariff = defaultdict(list)
    for record, value in contributing:
        setup = record["setup"]
        band = peers.solar_band(peers.solar_ratio(record, today), cuts)
        for class_id in peers.class_ids(setup, band):
            by_class[class_id].append(value)
    for record, value in web:
        setup = record["setup"]
        by_hems[record.get("hems") or "Keine Angabe"].append(value)
        by_devices[peers.device_key(setup["devices"])].append(value)
        by_tariff[setup["tariff"]["type"]].append(value)

    published = {}
    for class_id, values in by_class.items():
        dist = peers.distribution(values)
        if dist:
            published[class_id] = dist
            ranking = sorted(by_class7.get(class_id, []))
            put(f"peers/{class_id}.json", {"class": class_id, "window_days": peers.WINDOW_DAYS,
                                           "generated_at": int(now), **dist, "demo": demo_count.get(class_id, 0),
                                           # Rangliste: anonyme 7-Tage-Werte (ganze Prozent), nur ab Mindestgröße
                                           "e7": ranking if len(ranking) >= peers.MIN_GROUP else None})
    put("peers/index.json", {"generated_at": int(now), "solar_cuts": cuts,
                             "classes": {k: v["n"] for k, v in published.items()}})
    stale = [k for k in keys(PREFIX + "peers/")
             if k[len(PREFIX + "peers/"):-5] not in published and not k.endswith("/index.json")]
    if stale:
        s3.delete_objects(Bucket=BUCKET, Delete={"Objects": [{"Key": k} for k in stale]})

    put("overview.json", {
        "generated_at": int(now),
        "window_days": peers.WINDOW_DAYS,
        "installations": len(real),
        "active_30d": active,
        "contributing": len(contributing),
        "demo": sum(1 for r, _ in web if r.get("dummy")),
        "efficiency": open_stats([v for _, v in web]),
        "by_hems": group_table(by_hems, by_median=True),
        "by_devices": group_table(by_devices, "devices"),
        "by_tariff": group_table(by_tariff, "tariff"),
    })
    put("points.json", {"generated_at": int(now), "window_days": peers.WINDOW_DAYS,
                        "potential": potential.public_weights(),
                        "points": sorted(points, key=lambda p: (p["x"], p["e"]))})
    put("meta.json", {"generated_at": int(now), "schema_version": 1, "min_group_size": peers.MIN_GROUP,
                      "installations": len(real), "contributing": len(contributing)})
    return {"installations": len(records), "contributing": len(contributing), "classes": len(published)}
