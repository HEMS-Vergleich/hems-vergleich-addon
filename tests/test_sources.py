import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hems_vergleich" / "app"))

import sources  # noqa: E402


class Reply:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self.body, self.headers = status, body, headers or {}

    def raise_for_status(self):
        assert self.status_code == 200

    def json(self):
        return self.body


def window(day):
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()
    return start, start + 86400


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(sources, "_blocked_until", 0.0)


def test_one_request_serves_all_recent_days(monkeypatch):
    calls = []

    def get(url, params, timeout):
        calls.append(params)
        start = window(date.fromisoformat(params["start"]))[0]
        end = window(date.fromisoformat(params["end"]))[1]
        times = list(range(int(start), int(end), 900))
        return Reply(200, {"unix_seconds": times, "price": [100.0] * len(times)})

    monkeypatch.setattr(sources.requests, "get", get)
    for offset in range(7, -1, -1):
        day = date.today() - timedelta(days=offset)
        sources.spot_prices(*window(day), day, day)
    assert len(calls) == 1


def test_rate_limit_is_respected(monkeypatch):
    calls = []

    def get(url, params, timeout):
        calls.append(params)
        return Reply(429, headers={"Retry-After": "120"})

    monkeypatch.setattr(sources.requests, "get", get)
    day = date.today()
    for _ in range(3):
        with pytest.raises(sources.Unavailable, match="2 Minuten"):
            sources.spot_prices(*window(day), day, day)
    assert len(calls) == 1
