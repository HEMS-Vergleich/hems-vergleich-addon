import json
import json as json_module
import sys
from datetime import date, timedelta
from pathlib import Path

import jsonschema
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hems_vergleich" / "app"))

import community  # noqa: E402
import engine  # noqa: E402
import settings as config  # noqa: E402

SCHEMA = json.loads((ROOT / "docs" / "report.v1.schema.json").read_text())
INFO = {"time_zone": "Europe/Berlin", "latitude": 52.4712, "longitude": 13.3189}
TODAY = date(2026, 12, 6)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setattr(engine, "DAYS_DIR", str(tmp_path / "days"))
    monkeypatch.setattr(engine, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(community, "STATE_FILE", str(tmp_path / "community.json"))
    config.update({
        "hems": "EVCC", "devices": {"pv": True, "battery": True, "hp": True, "ev": False},
        "entities": {"grid_import": "sensor.geheim_netz", "pv_power": "sensor.geheim_pv",
                     "battery_soc": "sensor.geheim_soc"},
        "battery_kwh": 8.37, "hp_max_kw": 4.2, "hp_annual_kwh": 4312, "ev_kwh": 77,
        "tariff": {"type": "dynamic", "modul3": True,
                   "m3": {"st_ct": 30.0, "nt_ct": 9.5, "nt_windows": [{"from": "22:00", "to": "06:00", "days": "all"}]}},
        "community": {"share": True},
    })
    settings = config.load()
    fingerprint = engine.fingerprint(settings)
    (tmp_path / "days").mkdir()
    for offset in range(1, 9):
        day = TODAY - timedelta(days=offset)
        stored = {"date": day.isoformat(), "complete": True, "fingerprint": fingerprint, "coverage": 0.99,
                  "efficiency": 60.0, "series": {"time": [0]},
                  "kpi": {"cost_actual": 2.0, "cost_optimum": 1.0, "cost_reference": 3.5, "consumption_kwh": 20.1,
                          "import_kwh": 10.0, "export_kwh": 4.0, "pv_kwh": 12.0, "import_optimum_kwh": 9.0,
                          "export_optimum_kwh": 4.5, "hp_kwh": 6.0, "ev_home_kwh": None, "ev_external_kwh": None},
                  "hp_model": {"mean_temperature": 3.2, "climate_source": "open-meteo", "degree_days_year": 3100}}
        (tmp_path / "days" / f"{day.isoformat()}.json").write_text(json.dumps(stored))
    return settings


def test_payload_matches_schema_and_leaks_nothing(env):
    payload = community.build_payload(env, INFO, TODAY)
    jsonschema.validate(payload, SCHEMA, format_checker=jsonschema.FormatChecker())
    text = json.dumps(payload)
    assert "sensor." not in text and "geheim" not in text                   # keine Sensor-IDs
    assert "geo" not in payload["setup"]                                   # keine Ortsangabe
    assert payload["setup"]["ev_kwh"] is None                              # E-Auto aus: alter Wert wird nicht gesendet
    assert payload["setup"]["battery_kwh"] == 8.37                         # Rundung macht der Server
    assert payload["setup"]["tariff"]["m3"]["nt_windows"] == [{"from": "22:00", "to": "06:00", "days": "all"}]
    assert "tiers" not in payload["setup"]["tariff"]
    assert payload["hems"] == "EVCC" and payload["rules_version"] == engine.RULES_VERSION
    assert len(payload["days"]) == 8 and "climate_source" not in text
    assert payload["summary_7d"]["days"] == 7


def test_days_with_other_configuration_are_not_sent(env):
    config.update({"battery_kwh": 13.5})
    with pytest.raises(community.Failed):
        community.build_payload(config.load(), INFO, TODAY)


def test_community_flag_does_not_invalidate_stored_days(env):
    before = engine.fingerprint(config.load())
    config.update({"community": {"share": False}})
    assert engine.fingerprint(config.load()) == before


def test_percentile():
    q = [float(v) for v in range(5, 100, 5)]           # Verteilung 5..95
    assert community.percentile(50.0, q) == 50.0
    assert community.percentile(52.5, q) == 52.5
    assert community.percentile(-10, q) == 5.0 and community.percentile(99, q) == 95.0
    assert community.percentile(None, q) is None


class Reply:
    def __init__(self, status=200, body=None):
        self.status_code, self.body = status, body or {}

    def json(self):
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise community.requests.HTTPError(str(self.status_code))


def fake_server(monkeypatch, posted, generated_at=lambda: 10**10, classes=None):
    classes = {"pv-bat-hp__dynamic": 7, "all": 9} if classes is None else classes
    q = [float(v) for v in range(5, 100, 5)]

    def post(url, data=None, headers=None, timeout=None):
        import hashlib
        body = json_module.loads(data)
        digest = hashlib.sha256(f"{hashlib.sha256(data).hexdigest()}:{headers['x-hems-pow']}".encode()).digest()
        assert int.from_bytes(digest, "big") >> (256 - community.POW_START_BITS) == 0     # Proof-of-Work gelöst
        posted.append((url, body))
        return Reply(200, {"ok": True, "candidates": ["pv-bat-hp__dynamic", "pv-bat-hp", "all"]})

    def get(url, params=None, timeout=None):
        path = url.replace(community.API_BASE, "")
        data = {"/data/v1/meta.json": {"generated_at": generated_at()},
                "/data/v1/peers/index.json": {"classes": classes},
                "/data/v1/overview.json": {"installations": 9, "contributing": 9, "window_days": 30,
                                           "efficiency": {"n": 9, "p50": 50.0}}}
        if path.startswith("/data/v1/peers/") and not path.endswith("index.json"):
            data[path] = {"n": classes.get(path.split("/")[-1][:-5], 7), "q": q, "window_days": 30}
        return Reply(200, data[path])

    monkeypatch.setattr(community.requests, "post", post)
    monkeypatch.setattr(community.requests, "get", get)
    import ha
    monkeypatch.setattr(ha, "config", lambda: INFO)
    monkeypatch.setattr(engine, "today", lambda zone: TODAY)


def test_push_then_fetch_peer_stats(env, monkeypatch):
    posted = []
    fake_server(monkeypatch, posted)
    state = community.push(sleep=lambda s: None)
    assert posted[0][0].endswith("/v1/reports") and posted[0][1]["installation_id"] == env["installation_id"]
    assert state["stats"]["peer"]["class"] == "pv-bat-hp__dynamic" and not state["stats"]["stale"]
    status = community.status()
    assert status["peer"]["n"] == 7 and status["last_error"] is None
    assert status["overview"]["contributing"] == 9


def test_stale_aggregation_is_reported_and_less_specific_group_used(env, monkeypatch):
    posted, sleeps = [], []
    fake_server(monkeypatch, posted, generated_at=lambda: 0, classes={"all": 9})
    state = community.push(sleep=sleeps.append)
    assert state["stats"]["stale"] is True and sleeps == [0, 3, 10, 30]
    assert state["stats"]["peer"]["class"] == "all"      # speziellere Gruppen sind (noch) zu klein


def test_server_rejection_is_reported(env, monkeypatch):
    monkeypatch.setattr(community, "solve_pow", lambda body, bits: "0")
    monkeypatch.setattr(community.requests, "post", lambda *a, **k: Reply(400, {"details": ["$.days[0].date: kein gültiges Datum"]}))
    import ha
    monkeypatch.setattr(ha, "config", lambda: INFO)
    monkeypatch.setattr(engine, "today", lambda zone: TODAY)
    with pytest.raises(community.Failed, match="HTTP 400.*Datum"):
        community.push(sleep=lambda s: None)
    assert "HTTP 400" in community.status()["last_error"]


def test_nothing_is_sent_without_opt_in(env, monkeypatch):
    config.update({"community": {"share": False}})
    monkeypatch.setattr(community.requests, "post", lambda *a, **k: pytest.fail("darf nicht senden"))
    with pytest.raises(community.Failed):
        community.push()


def test_delete_rotates_id_and_stops_sharing(env, monkeypatch):
    calls = []
    monkeypatch.setattr(community.requests, "delete", lambda url, timeout=None: calls.append(url) or Reply(200))
    old = env["installation_id"]
    community.delete_remote()
    assert calls == [f"{community.API_BASE}/v1/installations/{old}"]
    now = config.load()
    assert now["installation_id"] != old and now["community"]["share"] is False


def test_pow_challenge_is_retried_with_higher_bits_but_capped(env, monkeypatch):
    seen = []
    monkeypatch.setattr(community, "solve_pow", lambda body, bits: seen.append(bits) or "0")
    answers = iter([Reply(428, {"bits": 22}), Reply(200, {"ok": True, "candidates": ["all"]})])
    monkeypatch.setattr(community.requests, "post", lambda *a, **k: next(answers))
    monkeypatch.setattr(community, "refresh_stats", lambda *a, **k: {"stale": False, "peer": None})
    import ha
    monkeypatch.setattr(ha, "config", lambda: INFO)
    monkeypatch.setattr(engine, "today", lambda zone: TODAY)
    community.push(sleep=lambda s: None)
    assert seen == [20, 22]
    seen.clear()
    monkeypatch.setattr(community.requests, "post", lambda *a, **k: Reply(428, {"bits": 40}))
    with pytest.raises(community.Failed):
        community.push(sleep=lambda s: None)


def test_solve_pow_matches_server_rule():
    import hashlib
    body = b'{"a":1}'
    nonce = community.solve_pow(body, 10)
    digest = hashlib.sha256(f"{hashlib.sha256(body).hexdigest()}:{nonce}".encode()).digest()
    assert int.from_bytes(digest, "big") >> 246 == 0


def test_rank_history_keeps_one_entry_per_day_and_reports_change():
    state = {}
    ranking = lambda p, rank: {"rank": rank, "n": 20, "percentile": p, "class": "all", "efficiency_7d": 60.0}
    community._remember_rank(state, ranking(40, 12), date(2026, 11, 29))
    community._remember_rank(state, ranking(55, 9), date(2026, 12, 6))
    community._remember_rank(state, ranking(60, 8), date(2026, 12, 6))          # derselbe Tag: ersetzt
    assert [h["date"] for h in state["rank_history"]] == ["2026-11-29", "2026-12-06"]
    trend = community.rank_trend(state["rank_history"])
    assert trend["latest"]["rank"] == 8 and trend["change"] == 20 and trend["since"] == "2026-11-29"
    community._remember_rank(state, None, date(2026, 12, 7))
    assert len(state["rank_history"]) == 2 and community.rank_trend([]) is None


def test_preview_route_returns_payload(env, monkeypatch):
    """Die Sendevorschau darf nicht mit einem Serverfehler enden (früher fehlte der ZoneInfo-Import)."""
    import main
    monkeypatch.setattr(main.ha, "config", lambda: INFO)
    monkeypatch.setattr(main.engine, "today", lambda zone: TODAY)
    reply = main.app.test_client().get("/api/community/preview")
    assert reply.status_code == 200
    jsonschema.validate(reply.get_json(), SCHEMA, format_checker=jsonschema.FormatChecker())
