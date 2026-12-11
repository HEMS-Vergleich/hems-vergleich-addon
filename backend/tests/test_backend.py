import copy
import importlib
import json

import jsonschema
import pytest

from conftest import make_report, post

SCHEMA = json.load(open("schema/report.v1.schema.json"))


def load(name):
    return importlib.import_module(name)


def test_validator_agrees_with_jsonschema(aws):
    from schema_validate import validate
    good = make_report()
    assert validate(good, SCHEMA) == []
    jsonschema.validate(good, SCHEMA)
    broken = []
    for mutate in (
        lambda r: r.pop("setup"),
        lambda r: r.update(extra=1),
        lambda r: r["setup"].update(sensor="sensor.x"),
        lambda r: r.update(installation_id="XYZ"),
        lambda r: r["days"][0].update(date="2026-13-40"),
        lambda r: r["days"][0]["kpi"].update(cost_actual=5000),
        lambda r: r["days"][0]["kpi"].update(cost_actual="1"),
        lambda r: r["setup"]["tariff"].update(type="gas"),
        lambda r: r["setup"].update(geo={"lat": 52, "lon": 13}),     # Ortsangaben sind nicht mehr erlaubt
        lambda r: r["setup"].update(wallboxes=3),
        lambda r: r.update(days=[]),
        lambda r: r["setup"].update(battery_kwh=0),
        lambda r: r["setup"]["devices"].update(pv="ja"),
    ):
        report = copy.deepcopy(good)
        mutate(report)
        broken.append(report)
    for report in broken:
        assert validate(report, SCHEMA), report
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(report, SCHEMA, format_checker=jsonschema.FormatChecker())


def test_ingest_stores_rounded_and_drops_unknown_in_nested(aws):
    ingest = load("ingest")
    response = post(ingest, make_report())
    assert response["statusCode"] == 200, response
    body = json.loads(response["body"])
    assert body["ok"] and body["stored_days"] == 8 and body["peer"] is None
    record = json.loads(aws.get_object(Bucket="test-bucket", Key="installations/" + "a" * 32 + ".json")["Body"].read())
    assert record["setup"]["battery_kwh"] == 8.5          # 8,37 -> 0,5er-Schritt
    assert record["setup"]["ev_kwh"] == 60                # 59,6 -> 1er-Schritt
    assert "geo" not in record["setup"] and "pv_kwp" not in record["setup"]
    assert record["setup"]["wallboxes"] == 1 and record["setup"]["devices"]["ev2"] is False
    assert "installation_id" not in record                # nur im Dateinamen
    assert record["hems"] == "EVCC"


def test_ingest_is_idempotent_and_resets_on_setup_change(aws):
    ingest = load("ingest")
    post(ingest, make_report(days=8))
    again = json.loads(post(ingest, make_report(days=8))["body"])
    assert again["stored_days"] == 8
    changed = make_report(days=2)
    changed["setup"]["battery_kwh"] = 13.5
    assert json.loads(post(ingest, changed)["body"])["stored_days"] == 2


def test_ingest_rejects(aws):
    ingest = load("ingest")
    bad = make_report()
    bad["setup"]["entities"] = {"grid_import": "sensor.mein_zaehler"}
    response = post(ingest, bad)
    assert response["statusCode"] == 400
    assert "sensor.mein_zaehler" not in response["body"]          # Fehler nennen nie den Wert
    assert post(ingest, None, raw="{kaputt")["statusCode"] == 400
    assert post(ingest, None, raw="x" * 70000)["statusCode"] == 413
    other = ingest.handler({"requestContext": {"http": {"method": "GET"}}, "rawPath": "/v1/reports",
                            "headers": {"x-origin-verify": "origin-secret"}}, None)
    assert other["statusCode"] == 405


def test_delete_is_idempotent(aws):
    ingest = load("ingest")
    post(ingest, make_report())
    event = {"requestContext": {"http": {"method": "DELETE"}}, "rawPath": "/v1/installations/" + "a" * 32,
             "headers": {"x-origin-verify": "origin-secret"}}
    assert ingest.handler(event, None)["statusCode"] == 200
    assert ingest.handler(event, None)["statusCode"] == 200
    assert "Contents" not in aws.list_objects_v2(Bucket="test-bucket", Prefix="installations/")
    bad = {"requestContext": {"http": {"method": "DELETE"}}, "rawPath": "/v1/installations/../x",
           "headers": {"x-origin-verify": "origin-secret"}}
    assert ingest.handler(bad, None)["statusCode"] == 400


def public(aws, key):
    return json.loads(aws.get_object(Bucket="test-bucket", Key="public/data/v1/" + key)["Body"].read())


def test_aggregate_k_anonymity_and_peer_response(aws):
    ingest, aggregate = load("ingest"), load("aggregate")
    for n in range(4):
        post(ingest, make_report(install=f"{n:032x}"))
    aggregate.handler({}, None)
    overview = public(aws, "overview.json")
    # Webseite zeigt jede Installation, Peer-Gruppen für die App erst ab 5
    assert overview["contributing"] == 4 and overview["efficiency"]["n"] == 4
    assert overview["by_hems"][0]["name"] == "EVCC" and overview["by_hems"][0]["n"] == 4
    assert len(public(aws, "points.json")["points"]) == 4
    assert public(aws, "peers/index.json")["classes"] == {}
    # fünfte Installation: Gruppe wird veröffentlicht
    post(ingest, make_report(install=f"{4:032x}"))
    aggregate.handler({}, None)
    overview = public(aws, "overview.json")
    assert overview["efficiency"]["n"] == 5 and overview["efficiency"]["p50"] == 60.0
    assert overview["by_hems"][0]["name"] == "EVCC"
    classes = public(aws, "peers/index.json")["classes"]
    assert classes["pv-bat-ev__dynamic"] == 5 and classes["all"] == 5
    assert public(aws, "peers/index.json")["solar_cuts"] is None      # unter 15 PV-Teilnehmern keine Solarklassen
    assert len(public(aws, "peers/all.json")["q"]) == 19
    # Der nächste Upload bekommt die Gruppe in der Antwort
    reply = json.loads(post(ingest, make_report(install=f"{5:032x}"))["body"])
    assert reply["peer"]["class"] == "pv-bat-ev__dynamic" and reply["peer"]["n"] == 5
    assert reply["candidates"] == ["pv-bat-ev__dynamic", "pv-bat-ev", "all"]
    assert reply["peer"]["url"] == "/data/v1/peers/pv-bat-ev__dynamic.json"


def test_aggregate_removes_stale_group_and_debounces(aws):
    ingest, aggregate = load("ingest"), load("aggregate")
    for n in range(5):
        post(ingest, make_report(install=f"{n:032x}"))
    aggregate.handler({}, None)
    assert "Contents" in aws.list_objects_v2(Bucket="test-bucket", Prefix="public/data/v1/peers/all.json")
    assert aggregate.handler({"source": "ingest"}, None) == {"skipped": True}
    ingest.handler({"requestContext": {"http": {"method": "DELETE"}}, "rawPath": "/v1/installations/" + f"{0:032x}",
                    "headers": {"x-origin-verify": "origin-secret"}}, None)
    aggregate.handler({}, None)
    assert "Contents" not in aws.list_objects_v2(Bucket="test-bucket", Prefix="public/data/v1/peers/all.json")


def test_too_few_days_do_not_count(aws):
    ingest, aggregate = load("ingest"), load("aggregate")
    for n in range(6):
        post(ingest, make_report(install=f"{n:032x}", days=3))
    aggregate.handler({}, None)
    assert public(aws, "overview.json")["contributing"] == 0


def test_second_car_is_normalized_and_changes_class(aws):
    ingest = load("ingest")
    report = make_report()
    report["setup"]["devices"]["ev2"] = True
    report["setup"]["ev2_kwh"] = 51.4
    report["setup"]["wallboxes"] = 2
    reply = json.loads(post(ingest, report)["body"])
    assert reply["candidates"][-2] == "pv-bat-ev2" and reply["candidates"][0] == "pv-bat-ev2__dynamic"
    record = json.loads(aws.get_object(Bucket="test-bucket", Key="installations/" + "a" * 32 + ".json")["Body"].read())
    assert record["setup"]["ev2_kwh"] == 51 and record["setup"]["wallboxes"] == 2


def test_second_car_without_first_is_ignored(aws):
    ingest = load("ingest")
    report = make_report()
    report["setup"]["devices"].update(ev=False, ev2=True)
    report["setup"]["ev_kwh"], report["setup"]["ev2_kwh"], report["setup"]["wallboxes"] = None, 50, None
    post(ingest, report)
    record = json.loads(aws.get_object(Bucket="test-bucket", Key="installations/" + "a" * 32 + ".json")["Body"].read())
    assert record["setup"]["devices"]["ev2"] is False and record["setup"]["ev2_kwh"] is None


def test_solar_terciles_split_pv_installations_and_reach_the_reply(aws):
    ingest, aggregate = load("ingest"), load("aggregate")
    for n in range(15):
        report = make_report(install=f"{n:032x}")
        for day in report["days"]:                           # Solaranteil 0,1 bis 1,5 des Verbrauchs
            day["kpi"]["consumption_kwh"] = 20.0
            day["kpi"]["pv_kwh"] = 2.0 + n * 2.0
        post(ingest, report)
    aggregate.handler({}, None)
    index = public(aws, "peers/index.json")
    cuts = index["solar_cuts"]
    assert cuts is not None and cuts[0] < cuts[1]
    bands = {k: v for k, v in index["classes"].items() if "__s" in k}
    assert sorted(bands) == ["pv-bat-ev__dynamic__s1", "pv-bat-ev__dynamic__s2", "pv-bat-ev__dynamic__s3"]
    assert all(n == 5 for n in bands.values())
    top = make_report(install=f"{99:032x}")
    for day in top["days"]:
        day["kpi"]["pv_kwh"] = 30.0
    reply = json.loads(post(ingest, top)["body"])
    assert reply["candidates"][0] == "pv-bat-ev__dynamic__s3" and reply["peer"]["class"] == "pv-bat-ev__dynamic__s3"


def test_no_pv_means_no_solar_class(aws):
    ingest = load("ingest")
    report = make_report()
    report["setup"]["devices"]["pv"] = False
    for day in report["days"]:
        day["kpi"]["pv_kwh"] = None
    reply = json.loads(post(ingest, report)["body"])
    assert reply["candidates"] == ["bat-ev__dynamic", "bat-ev", "all"]


def test_proof_of_work_is_required_and_bound_to_the_body(aws):
    ingest = load("ingest")
    report = make_report()
    assert post(ingest, report, pow_nonce=None)["statusCode"] == 428
    reply = post(ingest, report, pow_nonce="12345678901")
    assert reply["statusCode"] == 428 and json.loads(reply["body"])["bits"] == 8
    body, other = json.dumps(report), json.dumps(make_report(install="b" * 32))
    nonce = next(str(n) for n in range(100000)
                 if ingest.proof_ok(body.encode(), str(n), 8) and not ingest.proof_ok(other.encode(), str(n), 8))
    assert post(ingest, None, raw=other, pow_nonce=nonce)["statusCode"] == 428     # Lösung gilt nur für diesen Body
    assert post(ingest, None, raw=body, pow_nonce=nonce)["statusCode"] == 200


def test_direct_calls_without_cloudfront_secret_are_refused(aws):
    ingest = load("ingest")
    assert post(ingest, make_report(), origin=None)["statusCode"] == 403
    assert post(ingest, make_report(), origin="falsch")["statusCode"] == 403


def test_hourly_limit_per_sender_counts_ipv6_by_prefix(aws, monkeypatch):
    ingest = load("ingest")
    monkeypatch.setattr(ingest, "IP_LIMIT_PER_HOUR", 3)
    codes = [post(ingest, make_report(install=f"{n:032x}"), ip=f"2001:db8:1:2:{n}::7:4000")["statusCode"] for n in range(5)]
    assert codes == [200, 200, 200, 429, 429]                # alle aus demselben /64
    assert post(ingest, make_report(install="c" * 32), ip="198.51.100.9:1")["statusCode"] == 200   # anderer Absender


def test_new_installations_per_sender_and_day_are_limited(aws, monkeypatch):
    ingest = load("ingest")
    monkeypatch.setattr(ingest, "NEW_INSTALLATIONS_PER_IP_AND_DAY", 2)
    codes = [post(ingest, make_report(install=f"{n:032x}"))["statusCode"] for n in range(4)]
    assert codes == [200, 200, 429, 429]
    assert post(ingest, make_report(install=f"{0:032x}"))["statusCode"] == 200      # bekannte Installation bleibt erlaubt


def test_same_installation_cannot_send_every_second(aws, monkeypatch):
    ingest = load("ingest")
    monkeypatch.setattr(ingest, "MIN_SECONDS_BETWEEN_REPORTS", 60)
    assert post(ingest, make_report())["statusCode"] == 200
    assert post(ingest, make_report())["statusCode"] == 429


def test_sender_pseudonym_contains_no_ip_and_stores_nothing_else(aws):
    ingest = load("ingest")
    post(ingest, make_report())
    import boto3
    items = boto3.client("dynamodb", region_name="eu-central-1").scan(TableName="rate")["Items"]
    assert items and all("203.0.113.5" not in json.dumps(item) for item in items)
    assert all(set(item) == {"k", "hits", "expires"} for item in items)


def test_ranking_in_reply_uses_anonymous_seven_day_values(aws):
    ingest, aggregate = load("ingest"), load("aggregate")
    for n in range(5):
        report = make_report(install=f"{n:032x}")
        for day in report["days"]:                      # Installation n spart n*0,2 € mehr
            day["kpi"]["cost_actual"] = 2.5 - 0.2 * n
        post(ingest, report)
    aggregate.handler({}, None)
    group = public(aws, "peers/pv-bat-ev__dynamic.json")
    assert group["e7"] == sorted(group["e7"]) and len(group["e7"]) == 5
    assert "installation" not in json.dumps(group)
    report = make_report(install=f"{3:032x}")
    for day in report["days"]:
        day["kpi"]["cost_actual"] = 2.5 - 0.2 * 3
    reply = json.loads(post(ingest, report)["body"])
    assert reply["ranking"]["rank"] == 2 and reply["ranking"]["n"] == 5       # eine bessere Installation (n=4)
    assert reply["ranking"]["class"] == "pv-bat-ev__dynamic"


def test_points_potential_and_demo(aws):
    ingest, aggregate, potential = load("ingest"), load("aggregate"), load("potential")
    post(ingest, make_report(install="1" * 32))
    record = json.loads(aws.get_object(Bucket="test-bucket", Key="installations/" + "1" * 32 + ".json")["Body"].read())
    demo = copy.deepcopy(record)
    demo["dummy"] = True
    demo["hems"] = "Sonstige"
    # Testdaten liegen weit zurück, zählen aber trotzdem (eigenes Fenster)
    demo["days"] = {k.replace("2026", "2025", 1): v for k, v in record["days"].items()}
    aws.put_object(Bucket="test-bucket", Key="installations/" + "d" * 32 + ".json", Body=json.dumps(demo))
    aggregate.handler({}, None)
    overview = public(aws, "overview.json")
    assert overview["installations"] == 1 and overview["demo"] == 1 and overview["efficiency"]["n"] == 2
    names = [row["name"] for row in overview["by_hems"]]
    assert set(names) == {"EVCC", "Sonstige"}
    pts = public(aws, "points.json")
    assert len(pts["points"]) == 2 and sum(p["demo"] for p in pts["points"]) == 1
    real = [p for p in pts["points"] if not p["demo"]][0]
    parts = {"pv_kwp": real["pv"], "battery_kwh": real["bat"], "ev_kwh": real["ev"], "hp_kw": real["hp"],
             "tariff": real["t"], "modul3": real["m3"]}
    assert real["x"] == potential.score(parts) and real["t"] == "dynamic" and real["x"] >= 27
    assert pts["potential"]["tariff"]["dynamic"] == 27
    # ab 20 echten Installationen verschwinden die Testdaten
    aggregate.DEMO_UNTIL = 1
    aggregate.handler({}, None)
    assert public(aws, "overview.json")["demo"] == 0
    assert len(public(aws, "points.json")["points"]) == 1
    aggregate.DEMO_UNTIL = 20


def test_demo_counts_for_peer_groups_until_enough_real(aws):
    ingest, aggregate = load("ingest"), load("aggregate")
    post(ingest, make_report(install="1" * 32))
    record = json.loads(aws.get_object(Bucket="test-bucket", Key="installations/" + "1" * 32 + ".json")["Body"].read())
    for i in range(4):
        demo = copy.deepcopy(record)
        demo["dummy"] = True
        demo["hems"] = "Sonstige"
        demo["days"] = {k.replace("2026", "2025", 1): v for k, v in record["days"].items()}
        aws.put_object(Bucket="test-bucket", Key="installations/d" + str(i) * 31 + ".json", Body=json.dumps(demo))
    aggregate.handler({}, None)
    group = public(aws, "peers/all.json")
    assert group["n"] == 5 and group["demo"] == 4          # 1 echte + 4 Testinstallationen ergeben eine Gruppe
    assert public(aws, "peers/index.json")["classes"]["all"] == 5
    # ab genug echten Installationen fallen die Testdaten aus den Gruppen heraus, die Gruppe verschwindet
    aggregate.DEMO_UNTIL = 1
    aggregate.handler({}, None)
    with pytest.raises(Exception):
        public(aws, "peers/all.json")
    aggregate.DEMO_UNTIL = 20


def test_carry_forward(aws):
    from datetime import date, timedelta
    peers, potential = load("peers"), load("potential")

    def record(first, last, cost=lambda d: 2.0):
        days, d = {}, first
        while d <= last:
            days[d.isoformat()] = {"complete": True, "kpi": {"cost_reference": 3.0, "cost_actual": cost(d),
                                                             "cost_optimum": 1.0, "pv_kwh": 20.0}}
            d += timedelta(days=1)
        return {"days": days, "setup": {"devices": {"pv": True}}}

    today = date(2027, 12, 15)
    fresh = record(date(2027, 11, 1), today - timedelta(days=4))
    assert peers.carry_forward(fresh, today) is fresh

    # kurze Historie: letzter Tag rückt auf gestern, Werte und PV-Größe bleiben
    old = record(date(2027, 6, 1), date(2027, 6, 30))
    assert peers.efficiency_30d(old, today) is None
    moved = peers.carry_forward(old, today)
    assert max(moved["days"]) == "2027-12-14" and len(old["days"]) == 30
    assert peers.efficiency_30d(moved, today) == peers.efficiency_7d(moved, today) == 50.0
    assert potential.effective_kwp(moved, today, 30) == potential.effective_kwp(old, date(2027, 7, 1), 30)

    # ab einem Jahr Historie: gleicher Kalendertag aus dem Vorjahr
    long = record(date(2026, 1, 1), date(2027, 3, 31), cost=lambda d: 1.0 if d.month in (11, 12) else 2.0)
    year = peers.carry_forward(long, today)
    assert year["days"]["2027-12-14"]["source_date"] == "2026-12-14" and len(year["days"]) == 30
    assert peers.efficiency_30d(year, today) == 100.0
    # auch mehrere Jahre später
    later = peers.carry_forward(long, date(2029, 12, 15))
    assert later["days"]["2029-12-14"]["source_date"] == "2026-12-14"

    # zu wenig Tage bleiben zu wenig
    tiny = peers.carry_forward(record(date(2027, 6, 1), date(2027, 6, 3)), today)
    assert peers.efficiency_30d(tiny, today) is None


def test_silent_installation_stays_in_public_data(aws):
    from datetime import date, timedelta
    ingest, aggregate = load("ingest"), load("aggregate")
    post(ingest, make_report(install="1" * 32))
    key = "installations/" + "1" * 32 + ".json"
    record = json.loads(aws.get_object(Bucket="test-bucket", Key=key)["Body"].read())
    record["days"] = {(date.fromisoformat(d) - timedelta(days=200)).isoformat(): v for d, v in record["days"].items()}
    record["last_received"] = "2000-01-01"
    aws.put_object(Bucket="test-bucket", Key=key, Body=json.dumps(record))
    aggregate.handler({}, None)
    overview = public(aws, "overview.json")
    assert overview["contributing"] == 1 and overview["active_30d"] == 0
    assert len(public(aws, "points.json")["points"]) == 1
