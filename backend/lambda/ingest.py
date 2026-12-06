"""Ingest: POST /v1/reports, DELETE /v1/installations/{id}.

Speichert je Installation genau ein JSON unter installations/{id}.json (wiederholbarer Upload,
spätere Uploads überschreiben dieselben Tage). Unbekannte Felder werden verworfen, Zahlen gerundet.
Es wird weder die IP noch der Body geloggt.
"""
import base64
import datetime
import hashlib
import hmac
import ipaddress
import json
import os
import re
import time

import boto3
from botocore.exceptions import ClientError

import peers
from schema_validate import validate

BUCKET = os.environ["DATA_BUCKET"]
AGGREGATE_FUNCTION = os.environ.get("AGGREGATE_FUNCTION", "")
MAX_BODY = 64 * 1024
HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "report.v1.schema.json"), encoding="utf-8") as _f:
    SCHEMA = json.load(_f)

RATE_TABLE = os.environ.get("RATE_TABLE", "")
ORIGIN_SECRET = os.environ.get("ORIGIN_SECRET", "")      # nur CloudFront kennt ihn: kein Umgehen der Prüfungen
HASH_SECRET = os.environ.get("HASH_SECRET", "")
POW_BITS = int(os.environ.get("POW_BITS", "20"))
IP_LIMIT_PER_HOUR = int(os.environ.get("IP_LIMIT_PER_HOUR", "30"))
NEW_INSTALLATIONS_PER_IP_AND_DAY = int(os.environ.get("NEW_PER_IP_DAY", "20"))
MIN_SECONDS_BETWEEN_REPORTS = int(os.environ.get("MIN_REPORT_INTERVAL", "60"))

s3 = boto3.client("s3")
lambda_client = boto3.client("lambda")
dynamodb = boto3.client("dynamodb") if RATE_TABLE else None
ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")


def header(event, name):
    return (event.get("headers") or {}).get(name, "")


def from_cloudfront(event):
    return not ORIGIN_SECRET or hmac.compare_digest(header(event, "x-origin-verify"), ORIGIN_SECRET)


def client_key(event):
    """Pseudonym des Absenders für die Mengenbegrenzung: HMAC aus IP und Tag, IPv6 auf /64 gekürzt.
    Die IP selbst wird nirgends gespeichert; der Zähler lebt höchstens zwei Tage (TTL)."""
    viewer = header(event, "cloudfront-viewer-address")
    address = viewer.rsplit(":", 1)[0].strip("[]") if viewer else event.get("requestContext", {}).get("http", {}).get("sourceIp", "")
    try:
        ip = ipaddress.ip_address(address)
        if ip.version == 6:
            ip = ipaddress.ip_network(f"{ip}/64", strict=False)
        address = str(ip)
    except ValueError:
        address = "unbekannt"
    day = datetime.date.today().isoformat()
    return hmac.new(HASH_SECRET.encode(), f"{day}|{address}".encode(), hashlib.sha256).hexdigest()[:32]


def over_limit(key, limit, seconds):
    """Zählt einen Aufruf und sagt, ob das Limit überschritten ist. Ohne Tabelle (Tests) immer nein."""
    if not dynamodb:
        return False
    answer = dynamodb.update_item(
        TableName=RATE_TABLE, Key={"k": {"S": key}},
        UpdateExpression="ADD hits :one SET expires = if_not_exists(expires, :ttl)",
        ExpressionAttributeValues={":one": {"N": "1"}, ":ttl": {"N": str(int(time.time()) + seconds)}},
        ReturnValues="UPDATED_NEW")
    return int(answer["Attributes"]["hits"]["N"]) > limit


def proof_ok(body, nonce, bits):
    """Rechenaufgabe pro Upload: SHA-256 über Body-Hash und Nonce muss mit `bits` Nullbits beginnen."""
    if not re.fullmatch(r"[0-9]{1,20}", nonce or ""):
        return False
    digest = hashlib.sha256(f"{hashlib.sha256(body).hexdigest()}:{nonce}".encode()).digest()
    return int.from_bytes(digest, "big") >> (256 - bits) == 0


def respond(status, body):
    return {"statusCode": status,
            "headers": {"content-type": "application/json", "cache-control": "no-store"},
            "body": json.dumps(body, ensure_ascii=False)}


def step(value, size, digits=1):
    if value is None:
        return None
    return max(size, round(round(value / size) * size, digits))


def normalize_setup(setup):
    """Nur bekannte Felder, Geräteeigenschaften gerundet (Konzept Abschnitt 8)."""
    def tiers(block):
        if not block:
            return None
        return {
            "quarters": sorted(set(block.get("quarters", []))),
            **{key: (None if block.get(key) is None else round(block[key], 1))
               for key in ("ht_ct", "st_ct", "nt_ct")},
            "ht_windows": [dict(w) for w in block.get("ht_windows", [])],
            "nt_windows": [dict(w) for w in block.get("nt_windows", [])],
        }

    tariff = setup["tariff"]
    feed_in = setup["feed_in"]
    second_car = bool(setup["devices"].get("ev2") and setup["devices"]["ev"])
    return {
        "devices": {**{k: bool(setup["devices"][k]) for k in ("pv", "battery", "hp", "ev")},
                    "ev2": second_car},
        "battery_kwh": step(setup.get("battery_kwh"), 0.5),
        "ev_kwh": step(setup.get("ev_kwh"), 1.0, 0),
        "ev2_kwh": step(setup.get("ev2_kwh"), 1.0, 0) if second_car else None,
        "wallboxes": setup.get("wallboxes") if setup["devices"]["ev"] else None,
        "hp_max_kw": step(setup.get("hp_max_kw"), 0.5),
        "hp_annual_kwh": step(setup.get("hp_annual_kwh"), 100.0, 0),
        "tariff": {
            "type": tariff["type"],
            "fixed_ct": None if tariff.get("fixed_ct") is None else round(tariff["fixed_ct"], 1),
            "modul3": bool(tariff.get("modul3", False)),
            "m3": tiers(tariff.get("m3")),
            "tiers": tiers(tariff.get("tiers")),
        },
        "feed_in": {"type": feed_in["type"],
                    "ct": None if feed_in.get("ct") is None else round(feed_in["ct"], 1)},
        "time_zone": setup.get("time_zone", ""),
    }


def clean_text(text):
    return re.sub(r"[\x00-\x1f\x7f]", "", text or "").strip()[:120]


def normalize_day(day):
    kpi = {key: (None if value is None else round(value, 3)) for key, value in day["kpi"].items()}
    out = {"complete": day["complete"], "coverage": round(day.get("coverage", 1.0), 3),
           "efficiency": None if day.get("efficiency") is None else round(day["efficiency"], 1),
           "kpi": kpi}
    if day.get("hp_model"):
        out["hp_model"] = {k: round(v, 1) for k, v in day["hp_model"].items()}
    return out


def read_json(key):
    try:
        return json.loads(s3.get_object(Bucket=BUCKET, Key=key)["Body"].read())
    except ClientError as error:
        if error.response["Error"]["Code"] in ("NoSuchKey", "404"):
            return None
        raise


def write_json(key, data):
    s3.put_object(Bucket=BUCKET, Key=key, Body=json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode(),
                  ContentType="application/json")


def trigger_aggregation():
    if not AGGREGATE_FUNCTION:
        return
    try:
        lambda_client.invoke(FunctionName=AGGREGATE_FUNCTION, InvocationType="Event",
                             Payload=json.dumps({"source": "ingest"}).encode())
    except ClientError:
        pass   # der stündliche Lauf holt es nach


def peer_for(record):
    """Kandidaten (speziell zuerst) und die speziellste Gruppe, die schon veröffentlicht ist."""
    index = read_json("public/data/v1/peers/index.json") or {}
    classes = index.get("classes", {})
    ratio = peers.solar_ratio(record, datetime.date.today())
    ids = peers.class_ids(record["setup"], peers.solar_band(ratio, index.get("solar_cuts")))
    for class_id in ids:
        if classes.get(class_id, 0) >= peers.MIN_GROUP:
            return ids, {"class": class_id, "n": classes[class_id], "url": f"/data/v1/peers/{class_id}.json"}
    return ids, None


def ranking_for(record, peer):
    """Rang der Installation (7-Tage-Effizienz) in der speziellsten veröffentlichten Gruppe."""
    if not peer:
        return None
    own = peers.efficiency_7d(record, datetime.date.today())
    group = read_json(f"public/data/v1/peers/{peer['class']}.json") or {}
    result = peers.rank_in(None if own is None else round(own), group.get("e7") or [])
    return None if result is None else {**result, "class": peer["class"], "efficiency_7d": own}


def post_report(event, client):
    body = event.get("body") or ""
    raw = base64.b64decode(body) if event.get("isBase64Encoded") else body.encode("utf-8")
    if len(raw) > MAX_BODY:
        return respond(413, {"ok": False, "error": "Daten zu groß"})
    if not proof_ok(raw, header(event, "x-hems-pow"), POW_BITS):
        return respond(428, {"ok": False, "error": "pow_required", "bits": POW_BITS})
    try:
        report = json.loads(raw.decode("utf-8"))
    except ValueError:
        return respond(400, {"ok": False, "error": "kein gültiges JSON"})
    errors = validate(report, SCHEMA)
    if errors:
        return respond(400, {"ok": False, "error": "Schema verletzt", "details": errors})

    setup = normalize_setup(report["setup"])
    key = f"installations/{report['installation_id']}.json"
    record = read_json(key) or {}
    if not record and over_limit("new:" + client, NEW_INSTALLATIONS_PER_IP_AND_DAY, 2 * 86400):
        return respond(429, {"ok": False, "error": "zu viele neue Installationen von dieser Adresse"})
    if time.time() - record.get("received_ts", 0) < MIN_SECONDS_BETWEEN_REPORTS:
        return respond(429, {"ok": False, "error": "zu oft gesendet, bitte eine Minute warten"})
    now = datetime.datetime.now(datetime.timezone.utc)
    if (record.get("setup") != setup or record.get("rules_version") != report["rules_version"]):
        record["days"] = {}      # andere Konfiguration oder Rechenregeln: alte Tage sind nicht vergleichbar
    record.update({
        "v": 1,
        "first_month": record.get("first_month") or now.strftime("%Y-%m"),
        "last_received": now.date().isoformat(),
        "received_ts": int(time.time()),
        "addon_version": report["addon_version"],
        "rules_version": report["rules_version"],
        "hems": clean_text(report.get("hems")),
        "setup": setup,
        "summary_7d": report.get("summary_7d"),
    })
    days = record.setdefault("days", {})
    for day in report["days"]:
        days[day["date"]] = normalize_day(day)
    keep_from = (now.date() - datetime.timedelta(days=peers.KEEP_DAYS)).isoformat()
    record["days"] = {d: v for d, v in sorted(days.items()) if d >= keep_from}
    write_json(key, record)
    trigger_aggregation()
    candidates, peer = peer_for(record)
    return respond(200, {"ok": True, "received_at": int(time.time()), "stored_days": len(record["days"]),
                         "candidates": candidates, "peer": peer, "ranking": ranking_for(record, peer),
                         "meta": "/data/v1/meta.json"})


def delete_installation(installation_id):
    if not ID_PATTERN.match(installation_id):
        return respond(400, {"ok": False, "error": "ungültige ID"})
    s3.delete_object(Bucket=BUCKET, Key=f"installations/{installation_id}.json")
    trigger_aggregation()
    return respond(200, {"ok": True})     # immer 200: kein Hinweis, ob die ID existierte


def handler(event, context):
    http = event.get("requestContext", {}).get("http", {})
    method, path = http.get("method"), event.get("rawPath", "")
    known = path == "/v1/reports" or path.startswith("/v1/installations/")
    if not known:
        return respond(404, {"ok": False, "error": "nicht gefunden"})
    if not from_cloudfront(event):
        return respond(403, {"ok": False, "error": "nur über api.hems-vergleich.org"})
    client = client_key(event)
    if over_limit("ip:" + client + datetime.datetime.now(datetime.timezone.utc).strftime(":%H"),
                  IP_LIMIT_PER_HOUR, 2 * 3600):
        response = respond(429, {"ok": False, "error": "zu viele Anfragen, bitte später erneut versuchen"})
        response["headers"]["retry-after"] = "3600"
        return response
    if method == "POST" and path == "/v1/reports":
        return post_report(event, client)
    if method == "DELETE" and path.startswith("/v1/installations/"):
        return delete_installation(path.rsplit("/", 1)[-1])
    return respond(405, {"ok": False, "error": "Methode nicht erlaubt"})
