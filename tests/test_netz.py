import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hems_vergleich" / "app"))

import engine  # noqa: E402
import main  # noqa: E402
import netz  # noqa: E402
import settings as config  # noqa: E402

WINDOWS = {"ht": ["16:30-20:15"], "nt": ["00:00-06:00", "22:45-24:00"]}
ENTRY = {"vnb_id": "3", "name": "Netz A", "plz": "52070", "ort": "Aachen",
         "pb": {"status": "vorlaeufig", "preisblatt_url": "https://example.org/pb.pdf", "m3_quartale_aktiv": "1,4",
                "m3_ht_ct_kwh": 15.0, "m3_st_ct_kwh": 9.7, "m3_nt_ct_kwh": 0.97,
                "zf": {"1": WINDOWS, "4": WINDOWS}}}


class Response:
    status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return [ENTRY, {"vnb_id": "84", "name": "Ohne Preisblatt"}]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setattr(netz.requests, "get", lambda url, timeout: Response())
    monkeypatch.setattr(main, "schedule_recompute", lambda: None)
    monkeypatch.setenv("FAKE_NOW", str(datetime(2026, 12, 31, 12, tzinfo=timezone.utc).timestamp()))
    netz._cache.clear()
    return monkeypatch


def test_list_only_has_operators_with_data(env):
    assert netz.operators() == {"year": 2026, "operators": [{"id": "3", "name": "Netz A", "place": "52070 Aachen"}]}


def test_values_are_gross_and_windows_converted(env):
    result = netz.tariff_for("3")
    m3 = result["m3"]
    assert (m3["ht_ct"], m3["st_ct"], m3["nt_ct"]) == (17.85, 11.54, 1.15)
    assert m3["quarters"] == [1, 4]
    assert m3["nt_windows"][1] == {"from": "22:45", "to": "00:00", "days": "all"}
    assert any("vorläufig" in w for w in result["warnings"])
    assert not any("Quartal." in w for w in result["warnings"])


def test_differing_quarters_are_flagged(env):
    env.setitem(ENTRY["pb"]["zf"], "4", {"ht": ["17:00-19:00"], "nt": []})
    assert any("je Quartal" in w for w in netz.tariff_for("3")["warnings"])


def test_apply_and_reminder_after_new_year(env):
    client = main.app.test_client()
    config.update({"tariff": {"modul3": True}})
    assert client.post("/api/netz/apply", json={"id": "3"}).status_code == 200
    assert config.load()["tariff"]["m3"]["st_ct"] == 11.54
    assert not netz.outdated(config.load())
    assert "year-banner" not in client.get("/config").get_data(as_text=True).split("<script")[0]
    env.setenv("FAKE_NOW", str(datetime(2026, 12, 31, 23, 30, tzinfo=timezone.utc).timestamp()))  # 00:30 in Berlin
    assert netz.outdated(config.load())
    assert 'id="year-banner"' in client.get("/").get_data(as_text=True)


def test_operator_info_does_not_invalidate_stored_days(env):
    before = engine.fingerprint(config.load())
    config.update({"grid_operator": {"id": "3", "name": "Netz A", "year": 2026}})
    assert engine.fingerprint(config.load()) == before


def test_unknown_operator_changes_nothing(env):
    assert main.app.test_client().post("/api/netz/apply", json={"id": "84"}).status_code == 502
    assert config.load()["tariff"]["m3"]["st_ct"] is None
