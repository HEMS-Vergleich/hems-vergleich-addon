import json
import os
import sys

import boto3
import pytest
from moto import mock_aws

os.environ.setdefault("AWS_DEFAULT_REGION", "eu-central-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.update(DATA_BUCKET="test-bucket", RATE_TABLE="rate", ORIGIN_SECRET="origin-secret",
                  HASH_SECRET="hash-secret", POW_BITS="8", MIN_REPORT_INTERVAL="0")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "lambda"))


@pytest.fixture
def aws():
    with mock_aws():
        client = boto3.client("s3", region_name="eu-central-1")
        client.create_bucket(Bucket="test-bucket",
                             CreateBucketConfiguration={"LocationConstraint": "eu-central-1"})
        boto3.client("dynamodb", region_name="eu-central-1").create_table(
            TableName="rate", KeySchema=[{"AttributeName": "k", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "k", "AttributeType": "S"}], BillingMode="PAY_PER_REQUEST")
        for name in ("ingest", "aggregate", "peers"):
            sys.modules.pop(name, None)
        yield client


def make_report(install="a" * 32, days=8, **overrides):
    from datetime import date, timedelta
    today = date.today()
    report = {
        "schema_version": 1, "installation_id": install, "addon_version": "0.3.4", "rules_version": 5,
        "hems": "EVCC",
        "setup": {
            "devices": {"pv": True, "battery": True, "hp": False, "ev": True, "ev2": False},
            "battery_kwh": 8.37, "ev_kwh": 59.6, "ev2_kwh": None, "wallboxes": 1, "hp_max_kw": None, "hp_annual_kwh": None,
            "tariff": {"type": "dynamic", "fixed_ct": None, "modul3": False,
                       "m3": {"quarters": [1, 2, 3, 4], "ht_ct": None, "st_ct": None, "nt_ct": None,
                              "ht_windows": [], "nt_windows": []},
                       "tiers": {"ht_ct": None, "st_ct": None, "nt_ct": None, "ht_windows": [],
                                 "nt_windows": [{"from": "22:00", "to": "06:00", "days": "all"}]}},
            "feed_in": {"type": "fixed", "ct": 7.8},
            "time_zone": "Europe/Berlin",
        },
        "summary_7d": {"efficiency": 61.2, "days": 7, "achieved_eur": 3.2, "potential_eur": 5.2},
        "days": [{
            "date": (today - timedelta(days=i + 1)).isoformat(), "complete": True, "coverage": 1.0,
            "efficiency": 60.0,
            "kpi": {"cost_actual": 2.0, "cost_optimum": 1.0, "cost_reference": 3.5, "consumption_kwh": 18.4,
                    "import_kwh": 10.0, "export_kwh": 4.0, "pv_kwh": 12.0, "import_optimum_kwh": 9.0,
                    "export_optimum_kwh": 4.5, "hp_kwh": None, "ev_home_kwh": 6.0, "ev_external_kwh": 0.0,
                    "ev2_home_kwh": None, "ev2_external_kwh": None},
        } for i in range(days)],
    }
    report.update(overrides)
    return report


def solve(body: bytes, bits=8):
    """Gleiche Rechenaufgabe wie im Add-on (community.py)."""
    import hashlib
    prefix = hashlib.sha256(body).hexdigest()
    nonce = 0
    while int.from_bytes(hashlib.sha256(f"{prefix}:{nonce}".encode()).digest(), "big") >> (256 - bits):
        nonce += 1
    return str(nonce)


def post(handler_module, report, raw=None, ip="203.0.113.5:4000", pow_nonce="auto", origin="origin-secret"):
    body = raw if raw is not None else json.dumps(report)
    headers = {"cloudfront-viewer-address": ip}
    if origin is not None:
        headers["x-origin-verify"] = origin
    if pow_nonce == "auto":
        pow_nonce = solve(body.encode())
    if pow_nonce is not None:
        headers["x-hems-pow"] = pow_nonce
    return handler_module.handler({"requestContext": {"http": {"method": "POST"}}, "rawPath": "/v1/reports",
                                   "headers": headers, "body": body, "isBase64Encoded": False}, None)
