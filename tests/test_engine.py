import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hems_vergleich" / "app"))

import heatpump  # noqa: E402
import household  # noqa: E402
import measurements as m  # noqa: E402
import optimizer as o  # noqa: E402
import tariff  # noqa: E402

N, DT = 96, 0.25


def make(buy=None, sell=0.0, load=0.3, pv=None, **devices):
    day = {"dt": DT, "buy": buy or [0.40 if 68 <= t < 80 else 0.15 if t < 24 else 0.30 for t in range(N)],
           "sell": [sell] * N, "load": [load] * N, "pv": pv or [0.0] * N}
    day.update(devices)
    return day


def check_balance(day, r):
    for t in range(N):
        generated = r["import"][t] + r["battery_discharge"][t] + day["pv"][t]
        used = day["load"][t] + r["battery_charge"][t] + r["ev"][t] + r["hp"][t] + r["export"][t]
        assert generated >= used - 1e-6   # Differenz = abgeregelte PV


def test_battery_limits_and_benefit():
    day = make(battery={"kwh": 10, "start": 2.0, "end": 2.0})
    r = o.optimize(day)
    check_balance(day, r)
    assert max(r["battery_charge"] + r["battery_discharge"]) <= 5 + 1e-6
    assert min(r["battery_soc"]) >= -1e-6 and max(r["battery_soc"]) <= 10 + 1e-6
    assert r["battery_soc"][-1] >= 2 - 1e-6
    assert r["cost"] < o.cost(day, [0.3] * N, [0.0] * N)


def test_heat_pump_runs_at_full_power_in_cheapest_slots():
    day = make(hp={"max_kw": 3.0, "heat": [0.75] * N, "cop": [3.0] * N, "demand_kw": [1.0] * N})
    r = o.optimize(day)
    check_balance(day, r)
    assert sum(r["hp"]) * DT == pytest.approx(24.0)          # 72 kWh Wärme bei COP 3
    assert sum(r["hp"][:24]) * DT == pytest.approx(15.0)     # alles Verschiebbare (12 kWh) plus Grundlast in den günstigen 6 Stunden
    assert max(r["hp"][68:80]) == pytest.approx(0.5)         # teure Stunden: nur die Grundlast
    assert r["cost"] < o.reference(day)["cost"]


def ev(start, end, drive=None, external=None, away=None, kwh=60):
    return {"kwh": kwh, "start": start, "end": end, "drive": drive or [0.0] * N,
            "external": external or [0.0] * N, "away": away or [False] * N}


def test_ev_never_below_zero_and_not_charging_while_away():
    drive, away = [0.0] * N, [False] * N
    for t in range(32, 40):
        drive[t], away[t] = 2.5, True   # 20 kWh Fahrt ab 8 Uhr
    day = make(ev=ev(5.0, 5.0, drive=drive, away=away))
    r = o.optimize(day)
    check_balance(day, r)
    assert min(r["ev_soc"]) >= -1e-6
    assert max(r["ev"]) <= 11 + 1e-6
    assert all(r["ev"][t] == 0 for t in range(32, 40))
    assert sum(r["ev"]) * DT == pytest.approx(20 / o.EV_ETA, rel=1e-3)


def test_fast_charge_reduces_home_charging():
    # 20 % am Start, Fahrt 20 %, Schnellladen +20 %, Fahrt 20 %; am Ende 0 %
    drive, external, away = [0.0] * N, [0.0] * N, [False] * N
    drive[40], external[44], drive[48] = 12.0, 12.0, 12.0
    for t in range(40, 52):
        away[t] = True
    r = o.optimize(make(ev=ev(12.0, 0.0, drive=drive, external=external, away=away)))
    assert sum(r["ev"]) == pytest.approx(0, abs=1e-6)
    assert min(r["ev_soc"]) >= -1e-6


def test_negative_prices_no_arbitrage_between_import_and_export():
    buy = [-0.05 if 40 <= t < 56 else 0.30 for t in range(N)]
    pv = [4.0 if 36 <= t < 60 else 0.0 for t in range(N)]
    day = make(buy=buy, sell=0.08, pv=pv, battery={"kwh": 10, "start": 0.0, "end": 0.0})
    r = o.optimize(day)
    assert all(min(r["import"][t], r["export"][t]) < 1e-5 for t in range(N))
    assert all(min(r["battery_charge"][t], r["battery_discharge"][t]) < 1e-5 for t in range(40, 56))
    assert all(r["export"][t] <= pv[t] + 1e-6 for t in range(N))


def test_efficiency_scale():
    assert o.efficiency(10, 10, 6) == 0
    assert o.efficiency(10, 6, 6) == 100
    assert o.efficiency(10, 8, 6) == 50
    assert o.efficiency(10, 8, 9.99) is None


def test_heat_pump_calibration_reproduces_annual_consumption():
    year = [-2 + 12 * (1 + __import__("math").sin(h / 8760 * 6.283)) for h in range(8760)]
    model = heatpump.calibrate(4300, year)
    _, _, power = heatpump.day_profile(model, year, 1.0)
    assert sum(power) == pytest.approx(4300)
    assert heatpump.cop_heating(0) == pytest.approx(3.19)


def edges():
    return [t * 900.0 for t in range(N + 1)]


def charge_points(kw, start_hour, percent, capacity=60.0):
    points, soc, ts = [(-3600.0, 20)], 20, start_hour * 3600.0
    for _ in range(percent):
        ts += capacity / 100 / 0.93 / kw * 3600
        soc += 1
        points.append((ts, soc))
    return points


def test_ev_detection_home_fast_and_away():
    plenty = [3.0] * N
    home, external, _, _ = m.ev_flows(charge_points(11, 2, 20), 60, edges(), plenty)
    assert sum(home) == pytest.approx(12 / 0.93) and sum(external) == 0
    home, external, _, away = m.ev_flows(charge_points(120, 12, 20), 60, edges(), plenty)
    assert sum(external) == pytest.approx(12) and sum(home) == 0 and any(away)
    # 11 kW auswärts: am Haus kam diese Energie nie an
    home, external, _, _ = m.ev_flows(charge_points(11, 10, 20), 60, edges(), [0.05] * N)
    assert sum(external) == pytest.approx(12)


def test_ev_drive_marks_away_but_standby_does_not():
    _, _, drive, away = m.ev_flows([(0, 80), (30000, 75), (30600, 70)], 60, edges(), [1.0] * N)
    assert sum(drive) == pytest.approx(6.0) and any(away)
    _, _, drive, away = m.ev_flows([(0, 80), (40000, 79), (80000, 78)], 60, edges(), [1.0] * N)
    assert sum(drive) > 0 and not any(away)


def test_power_slots_time_weighted():
    values = m.power_slots([(0, 1000.0), (450, 3000.0)], 0.001, [0, 900, 1800])
    assert values == [pytest.approx(2.0), pytest.approx(3.0)]
    assert m.power_slots([(0, None)], 1, [0, 900]) == [None]


def test_tariffs():
    evening = datetime(2026, 12, 4, 18, 0)  # Freitag
    config = {"type": "dynamic", "modul3": True, "m3": {
        "quarters": [4], "ht_ct": 12, "st_ct": 8, "nt_ct": 2,
        "ht_windows": [{"from": "17:00", "to": "20:00", "days": "week"}],
        "nt_windows": [{"from": "22:00", "to": "06:00", "days": "all"}]}}
    assert tariff.buy_price(evening, 0.10, config) == pytest.approx(0.239)
    assert tariff.buy_price(evening.replace(hour=23), 0.10, config) == pytest.approx(0.139)
    assert tariff.buy_price(evening.replace(month=7), 0.10, config) == pytest.approx(0.199)
    assert tariff.sell_price(-0.02, {"type": "spot"}) == 0


def test_benchmark_has_fixed_times():
    day = make(hp={"max_kw": 3.0, "heat": [0.75] * N, "cop": [3.0] * N, "demand_kw": [0.5] * 48 + [1.5] * 48})
    day.update(load=[1.0] * 48 + [0.0] * 48, weights=[1.0] * N, ev={"home_kwh": 12.0})
    r = o.reference(day)
    assert r["ev"][:72] == [0.0] * 72 and r["ev"][72:] == [pytest.approx(2.0)] * 24   # 18 bis 24 Uhr
    assert r["hp"] == [pytest.approx(1.0)] * N                                        # gleichmäßig
    assert r["import"][0] == pytest.approx(0.5 + 1.0)                                 # Haushalt nach Profil


def test_benchmark_on_running_day_keeps_evening_charging():
    day = make()
    day.update(load=[0.0] * 56, pv=[0.0] * 56)
    day.update(done=56, ev={"home_kwh": 12.0})
    r = o.reference(day)
    assert sum(r["ev"]) * DT == pytest.approx(12.0) and sum(r["ev"][:72]) == 0
    assert r["cost"] == pytest.approx(sum(day["buy"][72:]) * 2.0 * DT)


def test_heat_pump_timing_counts_without_own_sensor():
    """Nur Wärmepumpe, kein eigener Messwert: günstiger Betrieb muss besser abschneiden als teurer."""
    n, dt = 96, 0.25
    times = [datetime(2026, 12, 2) + timedelta(minutes=15 * i) for i in range(n)]
    buy = [0.10 if i < 48 else 0.30 for i in range(n)]
    model = heatpump.calibrate(4300, [8.0] * 8760)
    heat, cop, demand = heatpump.day_profile(model, [2.0] * n, dt)
    energy = sum(demand) * dt

    def score(pump):
        grid = [0.4 + p for p in pump]
        load, share = household.split(grid, demand, 3.0, times, dt)
        day = {"dt": dt, "buy": buy, "sell": [0.0] * n, "load": load, "pv": [0.0] * n,
               "hp": {"max_kw": 3.0, "heat": [h * share for h in heat], "cop": cop,
                      "demand_kw": [d * share for d in demand]}}
        actual = sum(b * g * dt for b, g in zip(buy, grid))
        return o.efficiency(o.reference(day)["cost"], actual, o.optimize(day)["cost"])

    cheap = score([energy / 12 if i < 48 else 0.0 for i in range(n)])
    expensive = score([0.0 if i < 48 else energy / 12 for i in range(n)])
    assert cheap > 50
    assert expensive < 0


def test_heat_pump_keeps_half_running():
    n, dt = 96, 0.25
    model = heatpump.calibrate(4300, [8.0] * 8760)
    heat, cop, demand = heatpump.day_profile(model, [2.0] * n, dt)
    day = {"dt": dt, "buy": [0.10] * 48 + [0.30] * 48, "sell": [0.0] * n, "load": [0.3] * n, "pv": [0.0] * n,
           "hp": {"max_kw": 3.0, "heat": heat, "cop": cop, "demand_kw": demand}}
    pump = o.optimize(day)["hp"]
    assert min(pump) == pytest.approx(0.5 * sum(demand) / n, rel=1e-3)
    assert sum(pump) == pytest.approx(sum(demand), rel=1e-3)


def two_cars(wallboxes):
    d1, d2 = [0.0] * N, [0.0] * N
    away1, away2 = [False] * N, [False] * N
    for t in range(32, 40):
        d1[t], away1[t] = 2.5, True       # Auto 1 braucht 20 kWh
        d2[t], away2[t] = 2.5, True       # Auto 2 braucht 20 kWh
    return make(ev=ev(5.0, 5.0, drive=d1, away=away1), ev2=ev(5.0, 5.0, drive=d2, away=away2),
                wallboxes=wallboxes)


def test_two_wallboxes_charge_both_cars_independently():
    r = o.optimize(two_cars(2))
    assert min(r["ev_soc"]) >= -1e-6 and min(r["ev2_soc"]) >= -1e-6
    for key in ("ev", "ev2"):
        assert sum(r[key]) * DT == pytest.approx(20 / o.EV_ETA, rel=1e-3)
        assert max(r[key]) <= 11 + 1e-6
    assert any(a > 0 and b > 0 for a, b in zip(r["ev"], r["ev2"]))      # gleichzeitig möglich


def test_single_wallbox_never_charges_two_cars_at_once_and_swaps_at_most_twice():
    r = o.optimize(two_cars(1))
    assert min(r["ev_soc"]) >= -1e-6 and min(r["ev2_soc"]) >= -1e-6
    assert all(not (a > 1e-6 and b > 1e-6) for a, b in zip(r["ev"], r["ev2"]))
    for key in ("ev", "ev2"):
        assert sum(r[key]) * DT == pytest.approx(20 / o.EV_ETA, rel=1e-3)


def test_aggregate_sums_days_and_weights_efficiency(tmp_path, monkeypatch):
    import json
    from datetime import date

    import engine

    monkeypatch.setattr(engine, "DAYS_DIR", str(tmp_path))
    monkeypatch.setattr(engine.config, "load", lambda: {})
    fp = engine.fingerprint({})

    def write(day, ref, act, opt, price, complete=True, fingerprint=fp):
        kpi = {"cost_reference": ref, "cost_actual": act, "cost_optimum": opt, "import_kwh": 10.0,
               "pv_kwh": None, "hp_kwh": 2.0}
        (tmp_path / f"{day}.json").write_text(json.dumps({"complete": complete, "fingerprint": fingerprint, "kpi": kpi,
                                                          "series": {"price": [price, price, None]}}))

    write("2026-12-01", 10.0, 8.0, 6.0, 0.30)     # Potenzial 4, erreicht 2
    write("2026-12-02", 5.0, 3.0, 4.0, 0.20)      # Potenzial 1, erreicht 2
    write("2026-12-03", 9.0, 9.0, 9.0, 0.25, complete=False)   # zählt nicht
    write("2026-12-04", 9.0, 9.0, 9.0, 0.25, fingerprint="alt")  # zählt nicht
    write("2027-01-01", 9.0, 8.0, 7.0, 0.25)      # anderer Monat

    month = engine.aggregate("month", date(2026, 12, 15))
    assert (month["from"], month["to"], month["days"]) == ("2026-12-01", "2026-12-31", 2)
    assert month["kpi"]["cost_reference"] == 15.0 and month["kpi"]["import_kwh"] == 20.0
    assert "pv_kwh" not in month["kpi"]
    assert month["efficiency"] == pytest.approx(80.0)          # (15-11)/(15-10)
    assert month["price_avg"] == 25.0
    assert [b["label"] for b in month["buckets"]] == ["2026-12-01", "2026-12-02"]
    week = engine.aggregate("week", date(2026, 12, 2))
    assert (week["from"], week["to"]) == ("2026-11-30", "2026-12-06") and week["days"] == 2
    year = engine.aggregate("year", date(2026, 6, 1))
    assert year["days"] == 2 and [b["label"] for b in year["buckets"]] == ["2026-12"]
    assert engine.aggregate("month", date(2025, 1, 1))["efficiency"] is None
