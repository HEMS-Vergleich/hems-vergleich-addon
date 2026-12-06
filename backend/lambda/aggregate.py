"""Aggregation: liest alle Installationen und schreibt die öffentlichen JSON-Dateien nach public/data/v1/.

Läuft stündlich und nach jedem Upload (dann höchstens alle DEBOUNCE Sekunden). Veröffentlicht werden
nur Gruppen mit mindestens MIN_GROUP Installationen.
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


def group_table(groups, label_key="name"):
    rows = []
    for name, values in sorted(groups.items(), key=lambda item: -len(item[1])):
        entry = stats(values)
        if entry:
            rows.append({label_key: name, **entry})
    return rows


def handler(event, context):
    now = time.time()
    meta = read(PREFIX + "meta.json")
    if event.get("source") == "ingest" and meta and now - meta.get("generated_at", 0) < DEBOUNCE:
        return {"skipped": True}

    today = datetime.now(timezone.utc).date()
    recent = (today - timedelta(days=30)).isoformat()
    with ThreadPoolExecutor(max_workers=16) as pool:
        records = [r for r in pool.map(read, list(keys("installations/"))) if r]

    contributing, active = [], 0
    for record in records:
        if record.get("last_received", "") >= recent:
            active += 1
        value = peers.efficiency_30d(record, today)
        if value is not None:
            contributing.append((record, value))

    ratios = [r for r in (peers.solar_ratio(record, today) for record, _ in contributing) if r is not None]
    cuts = None
    if len(ratios) >= peers.SOLAR_MIN_PV:
        ordered = sorted(ratios)
        cuts = [round(peers.quantile(ordered, 1 / 3), 3), round(peers.quantile(ordered, 2 / 3), 3)]
    by_class = defaultdict(list)
    by_class7 = defaultdict(list)
    for record in records:
        value7 = peers.efficiency_7d(record, today)
        if value7 is None:
            continue
        band = peers.solar_band(peers.solar_ratio(record, today), cuts)
        for class_id in peers.class_ids(record["setup"], band):
            by_class7[class_id].append(round(value7))
    by_hems = defaultdict(list)
    by_devices = defaultdict(list)
    by_tariff = defaultdict(list)
    for record, value in contributing:
        setup = record["setup"]
        band = peers.solar_band(peers.solar_ratio(record, today), cuts)
        for class_id in peers.class_ids(setup, band):
            by_class[class_id].append(value)
        by_hems[record.get("hems") or "Keine Angabe"].append(value)
        by_devices[peers.device_key(setup["devices"])].append(value)
        by_tariff[setup["tariff"]["type"]].append(value)

    # HEMS mit zu kleiner Gruppe werden zu "Sonstige" zusammengefasst, sofern das selbst eine Gruppe ergibt
    listed = {name: values for name, values in by_hems.items() if len(values) >= peers.MIN_GROUP}
    rest = [v for name, values in by_hems.items() if name not in listed for v in values]
    if len(rest) >= peers.MIN_GROUP:
        listed["Sonstige"] = rest

    published = {}
    for class_id, values in by_class.items():
        dist = peers.distribution(values)
        if dist:
            published[class_id] = dist
            ranking = sorted(by_class7.get(class_id, []))
            put(f"peers/{class_id}.json", {"class": class_id, "window_days": peers.WINDOW_DAYS,
                                           "generated_at": int(now), **dist,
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
        "min_group_size": peers.MIN_GROUP,
        "installations": len(records),
        "active_30d": active,
        "contributing": len(contributing),
        "efficiency": stats([v for _, v in contributing]),
        "by_hems": group_table(listed),
        "by_devices": group_table(by_devices, "devices"),
        "by_tariff": group_table(by_tariff, "tariff"),
    })
    put("meta.json", {"generated_at": int(now), "schema_version": 1, "min_group_size": peers.MIN_GROUP,
                      "installations": len(records), "contributing": len(contributing)})
    return {"installations": len(records), "contributing": len(contributing), "classes": len(published)}
