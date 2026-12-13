"""Berechnung eines Tages: Messwerte holen, Referenz und Optimum rechnen, Ergebnis speichern.

Ergebnisse liegen unter /data/days und bleiben erhalten, auch wenn Home Assistant die
Messwerte schon gelöscht hat (Standard: nach 10 Tagen).
"""
import hashlib
import json
import os
import threading
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import ha
import heatpump
import household
import measurements as m
import optimizer
import settings as config
import sources
import tariff

DATA_DIR = os.environ.get("DATA_DIR", "/data")
DAYS_DIR = os.path.join(DATA_DIR, "days")
STEP = 900
DT = STEP / 3600
MIN_COVERAGE = 0.8
REFRESH_TODAY = 15 * 60
RULES_VERSION = 6
LOCK = threading.Lock()


class NoData(Exception):
    pass


def now_ts():
    return float(os.environ.get("FAKE_NOW") or time.time())


def fingerprint(settings):
    relevant = {k: v for k, v in settings.items() if k not in ("installation_id", "hems", "community", "grid_operator")}
    return hashlib.sha1(json.dumps([RULES_VERSION, relevant], sort_keys=True).encode()).hexdigest()[:12]


def path(day):
    return os.path.join(DAYS_DIR, f"{day.isoformat()}.json")


def read(day):
    try:
        with open(path(day), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def last_computed():
    """Zeitpunkt (Unix-Zeit) der letzten Berechnung: jüngste gespeicherte Tagesdatei, auch nach einem Neustart."""
    try:
        times = [os.path.getmtime(os.path.join(DAYS_DIR, name)) for name in os.listdir(DAYS_DIR) if name.endswith(".json")]
    except OSError:
        return None
    return max(times) if times else None


def stored_days():
    try:
        return sorted(name[:-5] for name in os.listdir(DAYS_DIR) if name.endswith(".json"))
    except OSError:
        return []


def local_midnight(day, zone):
    return datetime(day.year, day.month, day.day, tzinfo=zone).timestamp()


def today(zone):
    return datetime.fromtimestamp(now_ts(), zone).date()


def power_factor(entity_id):
    unit = (ha.unit_of(entity_id) or "").strip()
    factors = {"W": 0.001, "kW": 1.0, "MW": 1000.0}
    if unit not in factors:
        raise NoData(f"{entity_id} hat die Einheit „{unit}“. Erwartet wird W oder kW.")
    return factors[unit]


def average_profile(day, field, zone):
    """Mittlerer Verlauf der letzten sieben gespeicherten Tage je Uhrzeit."""
    sums = {}
    for offset in range(1, 8):
        data = read(day - timedelta(days=offset))
        if not data or field not in data.get("series", {}):
            continue
        for ts, value in zip(data["series"]["time"], data["series"][field]):
            if value is None:
                continue
            clock = datetime.fromtimestamp(ts, zone).strftime("%H:%M")
            total = sums.setdefault(clock, [0.0, 0])
            total[0] += value
            total[1] += 1
    return {clock: total / count for clock, (total, count) in sums.items()}


def pv_forecast_factor(day, measured_pv, measured_gti):
    """kW je W/m² Einstrahlung, aus den letzten Tagen gelernt."""
    power, light = 0.0, 0.0
    for value, gti in zip(measured_pv, measured_gti):
        if value is not None and gti is not None:
            power += value
            light += gti
    for offset in range(1, 8):
        data = read(day - timedelta(days=offset))
        if not data or "gti" not in data.get("series", {}):
            continue
        for value, gti in zip(data["series"]["pv"], data["series"]["gti"]):
            if value is not None and gti is not None:
                power += value
                light += gti
    return power / light if light > 0 else 0.0


def compute(day, settings=None):
    settings = settings or config.load()
    gaps = config.missing(settings)
    if gaps:
        raise NoData("Konfiguration unvollständig: " + ", ".join(gaps))
    info = ha.config()
    zone = ZoneInfo(info["time_zone"])
    start = local_midnight(day, zone)
    end = local_midnight(day + timedelta(days=1), zone)
    now = now_ts()
    if start >= now:
        raise NoData("Dieser Tag liegt in der Zukunft.")
    edges = [start + i * STEP for i in range(int(round((end - start) / STEP)) + 1)]
    n = len(edges) - 1
    complete = end <= now
    done = n if complete else int((now - start) // STEP)   # abgeschlossene Zeitschritte
    if done < 1:
        raise NoData("Für heute liegen noch keine Messwerte vor.")
    devices, ids = settings["devices"], settings["entities"]

    wanted = [ids["grid_import"], ids["grid_export"]]
    if devices["pv"]:
        wanted.append(ids["pv_power"])
    if devices["battery"]:
        wanted.append(ids["battery_soc"])
    if devices["ev"]:
        wanted.append(ids["ev_soc"])
    second_car = config.has_second_car(settings)
    if second_car:
        wanted.append(ids["ev2_soc"])
    wanted = sorted({w for w in wanted if w})
    history = ha.history(
        wanted,
        datetime.fromtimestamp(start - 24 * 3600, zone),
        datetime.fromtimestamp(min(end, now), zone),
    )
    measured = edges[: done + 1]

    def slots(role, transform=lambda v: v):
        entity_id = ids[role]
        return m.power_slots(history.get(entity_id, []), power_factor(entity_id), measured, transform)

    # Netz
    if ids["grid_export"]:
        imports = slots("grid_import", lambda v: max(0.0, v))
        exports = slots("grid_export", abs)
    else:
        sign = -1.0 if settings["grid_invert"] else 1.0
        imports = slots("grid_import", lambda v: max(0.0, sign * v))
        exports = slots("grid_import", lambda v: max(0.0, -sign * v))
    known = [i is not None and e is not None for i, e in zip(imports, exports)]
    coverage = sum(known) / done
    if coverage < MIN_COVERAGE:
        raise NoData(f"Netzsensor hat nur für {coverage:.0%} des Zeitraums Messwerte.")
    mean_net = sum(i - e for i, e, k in zip(imports, exports, known) if k) / sum(known)
    imports = [i if k else max(0.0, mean_net) for i, k in zip(imports, known)]
    exports = [e if k else max(0.0, -mean_net) for e, k in zip(exports, known)]

    # Preise und Wetter
    day_local = [datetime.fromtimestamp(ts, zone) for ts in edges[:-1]]
    dynamic = settings["tariff"]["type"] == "dynamic" or settings["feed_in"]["type"] == "spot"
    spot = [0.0] * n
    if dynamic:
        cache = sources.spot_prices(start, end, day, day)
        spot = [sources.price_at(cache, ts) for ts in edges[:-1]]
        if any(value is None for value in spot):
            raise NoData("Für diesen Tag liegen noch nicht alle Börsenpreise vor.")
    buy = [tariff.buy_price(local, price, settings["tariff"]) for local, price in zip(day_local, spot)]
    sell = [tariff.sell_price(price, settings["feed_in"]) if devices["pv"] else 0.0 for price in spot]

    weather = None
    if devices["hp"] or devices["pv"]:
        weather = sources.weather(info["latitude"], info["longitude"])

    pv = [0.0] * done
    if devices["pv"]:
        pv = [max(0.0, v) if v is not None else 0.0 for v in slots("pv_power")]

    # Speicher
    battery = None
    bat_charge, bat_discharge = [0.0] * done, [0.0] * done
    if devices["battery"]:
        points = history.get(ids["battery_soc"], [])
        cap = float(settings["battery_kwh"])
        first = m.soc_at(points, start, cap)
        if first is None:
            raise NoData("Der Ladestand-Sensor des Heimspeichers hat keine Werte.")
        delta = m.battery_flows(points, cap, measured)
        bat_charge = [max(0.0, d) / optimizer.BATTERY_ETA / DT for d in delta]
        bat_discharge = [max(0.0, -d) * optimizer.BATTERY_ETA / DT for d in delta]
        battery = {"kwh": cap, "start": first, "end": m.soc_at(points, min(end, now), cap)}

    # Wärmepumpe
    hp = None
    model_info = None
    if devices["hp"]:
        temps = [sources.at_hour(weather, "temperature", ts) for ts in edges[:-1]]
        if any(t is None for t in temps):
            raise NoData("Für diesen Tag fehlen Wetterdaten (verfügbar sind die letzten 31 Tage).")
        climate, origin = sources.annual_temperatures(info["latitude"], info["longitude"])
        model = heatpump.calibrate(float(settings["hp_annual_kwh"]), climate)
        heat, cop, demand_kw = heatpump.day_profile(model, temps, DT)
        hp = {"max_kw": float(settings["hp_max_kw"]), "heat": heat, "cop": cop, "demand_kw": demand_kw}
        model_info = {
            "mean_temperature": round(sum(temps) / n, 1),
            "climate_source": origin,
            "degree_days_year": round(sum(max(0.0, heatpump.HEATING_LIMIT_C - t) for t in climate) / 24
                                      * 8760 / len(climate)),
        }
    # E-Auto
    ev = ev2 = None
    ev_home = [0.0] * done
    ev2_home = [0.0] * done
    if devices["ev"]:
        points = history.get(ids["ev_soc"], [])
        cap = float(settings["ev_kwh"])
        first = m.soc_at(points, start, cap)
        if first is None:
            raise NoData("Der Ladestand-Sensor des E-Autos hat keine Werte.")
        available = [max(0.0, (i - e + p + d - c) * DT) for i, e, p, d, c in
                     zip(imports, exports, pv, bat_discharge, bat_charge)]
        home, external, drive, away = m.ev_flows(points, cap, measured, available)
        ev_home = [kwh / DT for kwh in home]
        ev = {"kwh": cap, "start": first, "end": m.soc_at(points, min(end, now), cap),
              "drive": drive, "external": external, "away": away}
        if second_car:
            # Das zweite Auto bekommt, was das Haus nach dem ersten übrig hatte (je Zeitschritt)
            points2 = history.get(ids["ev2_soc"], [])
            cap2 = float(settings["ev2_kwh"])
            first2 = m.soc_at(points2, start, cap2)
            if first2 is None:
                raise NoData("Der Ladestand-Sensor des zweiten E-Autos hat keine Werte.")
            left = [max(0.0, a - h) for a, h in zip(available, home)]
            home2, external2, drive2, away2 = m.ev_flows(points2, cap2, measured, left)
            ev2_home = [kwh / DT for kwh in home2]
            ev2 = {"kwh": cap2, "start": first2, "end": m.soc_at(points2, min(end, now), cap2),
                   "drive": drive2, "external": external2, "away": away2}

    # Haushaltslast = alles, was weder verschiebbar noch erzeugt ist
    load = [i - e + p + d - c - v - w for i, e, p, d, c, v, w in
            zip(imports, exports, pv, bat_discharge, bat_charge, ev_home, ev2_home)]
    if hp:
        # Ohne Messwert der Wärmepumpe: Rest nach Modellbedarf als Standardlastprofil verteilen
        load, share = household.split(load, hp["demand_kw"][:done], hp["max_kw"], day_local[:done], DT)
        for field in ("heat", "demand_kw"):
            hp[field] = [v * share for v in hp[field][:done]] + hp[field][done:]

    actual_cost = sum((b * i - s * e) * DT for b, s, i, e in zip(buy, sell, imports, exports))

    def window(count):
        data = {"dt": DT, "buy": buy[:count], "sell": sell[:count], "load": load[:count], "pv": pv[:count]}
        if battery:
            data["battery"] = dict(battery)
        if ev:
            data["ev"] = dict(ev, drive=ev["drive"][:count], external=ev["external"][:count],
                              away=ev["away"][:count])
        if ev2:
            data["ev2"] = dict(ev2, drive=ev2["drive"][:count], external=ev2["external"][:count],
                               away=ev2["away"][:count])
            data["wallboxes"] = 2 if settings["two_wallboxes"] else 1
        if hp:
            data["hp"] = {"max_kw": hp["max_kw"], "heat": hp["heat"][:count], "cop": hp["cop"][:count],
                          "demand_kw": hp["demand_kw"][:count]}
        return data

    # Kennzahlen nur über den gemessenen Zeitraum, mit den tatsächlichen Endständen
    past = window(done)
    best = optimizer.optimize(past)
    benchmark = {"dt": DT, "buy": buy, "sell": sell, "load": load, "pv": pv, "done": done,
                 "weights": [household.weight(t) for t in day_local[:done]],
                 "evening": [t.hour >= 18 for t in day_local]}
    if battery:
        benchmark["battery"] = dict(battery)
    if ev:
        # Gleichmäßig von 18 bis 24 Uhr: Mit zwei Autos zählt die Summe, egal ob eine oder zwei Wallboxen
        benchmark["ev"] = {"home_kwh": (sum(ev_home) + sum(ev2_home)) * DT}
    if hp:
        benchmark["hp"] = {"max_kw": hp["max_kw"], "demand_kw": hp["demand_kw"][:done]}
    base = optimizer.reference(benchmark)

    gti = [None] * n
    if devices["pv"]:
        gti = [sources.at_hour(weather, "gti", ts) for ts in edges[:-1]]

    plan = best
    forecast_pv = list(pv)
    forecast_load = list(load)
    if not complete:
        # Optimum für den ganzen Tag: Rest aus Wettervorhersage und mittlerem Verbrauch
        profile = average_profile(day, "load", zone)
        fallback = sum(load) / done
        factor = pv_forecast_factor(day, pv, gti[:done]) if devices["pv"] else 0.0
        for i in range(done, n):
            forecast_load.append(profile.get(day_local[i].strftime("%H:%M"), fallback))
            forecast_pv.append(max(0.0, factor * (gti[i] or 0.0)))
        # Bis jetzt zeigt der Chart genau das Optimum der Kennzahl, danach den Plan ab den echten Ladeständen
        ahead = {"dt": DT, "buy": buy[done:], "sell": sell[done:],
                 "load": forecast_load[done:], "pv": forecast_pv[done:]}
        rest = n - done
        if battery:
            ahead["battery"] = {"kwh": battery["kwh"], "start": battery["end"],
                                "end": min(battery["start"], battery["end"])}
        if ev:
            ahead["ev"] = {"kwh": ev["kwh"], "start": ev["end"], "end": ev["end"], "drive": [0.0] * rest,
                           "external": [0.0] * rest, "away": [False] * rest}
        if ev2:
            ahead["ev2"] = {"kwh": ev2["kwh"], "start": ev2["end"], "end": ev2["end"], "drive": [0.0] * rest,
                            "external": [0.0] * rest, "away": [False] * rest}
            ahead["wallboxes"] = 2 if settings["two_wallboxes"] else 1
        if hp:
            ahead["hp"] = {"max_kw": hp["max_kw"], "heat": hp["heat"][done:], "cop": hp["cop"][done:],
                           "demand_kw": hp["demand_kw"][done:]}
        later = optimizer.optimize(ahead)
        plan = {key: best[key] + later[key]
                for key in ("import", "export", "battery_charge", "battery_discharge", "ev", "ev2", "hp")}

    def energy(values):
        return sum(values) * DT

    def pad(values, digits=3):
        return [round(v, digits) if v is not None else None for v in values] + [None] * (n - len(values))

    efficiency = optimizer.efficiency(base["cost"], actual_cost, best["cost"])
    own_use = [i + p + d - e - c for i, p, d, e, c in zip(imports, pv, bat_discharge, exports, bat_charge)]
    result = {
        "date": day.isoformat(),
        "complete": complete,
        "computed": now,
        "fingerprint": fingerprint(settings),
        "time_zone": info["time_zone"],
        "measured_slots": done,
        "coverage": round(coverage, 3),
        "efficiency": None if efficiency is None else round(efficiency, 1),
        "kpi": {
            "cost_actual": round(actual_cost, 2),
            "cost_optimum": round(best["cost"], 2),
            "cost_reference": round(base["cost"], 2),
            "consumption_kwh": round(energy(own_use), 1),
            "import_kwh": round(energy(imports), 1),
            "export_kwh": round(energy(exports), 1),
            "pv_kwh": round(energy(pv), 1) if devices["pv"] else None,
            "import_optimum_kwh": round(energy(best["import"]), 1),
            "export_optimum_kwh": round(energy(best["export"]), 1),
            "hp_kwh": round(energy(best["hp"]), 1) if hp else None,
            "ev_home_kwh": round(energy(ev_home), 1) if ev else None,
            "ev_external_kwh": round(sum(ev["external"]), 1) if ev else None,
            "ev2_home_kwh": round(sum(ev2_home) * DT, 1) if ev2 else None,
            "ev2_external_kwh": round(sum(ev2["external"]), 1) if ev2 else None,
        },
        "hp_model": model_info,
        "series": {
            "time": [int(ts) for ts in edges[:-1]],
            "actual": pad([i - e for i, e in zip(imports, exports)]),
            "optimum": pad([i - e for i, e in zip(plan["import"], plan["export"])]),
            "price": pad(buy, 4),
            "load": pad(load),
            "pv": pad(pv),
            "gti": gti,
            "away": ev["away"] + [False] * (n - done) if ev else None,
            "opt_battery": pad([c - d for c, d in zip(plan["battery_charge"], plan["battery_discharge"])]) if battery else None,
            "opt_ev": pad(plan["ev"]) if ev else None,
            "opt_ev2": pad(plan["ev2"]) if ev2 else None,
            "opt_hp": pad(plan["hp"]) if hp else None,
        },
    }
    os.makedirs(DAYS_DIR, exist_ok=True)
    with open(path(day) + ".tmp", "w", encoding="utf-8") as f:
        json.dump(result, f)
    os.replace(path(day) + ".tmp", path(day))
    return result


def get(day, force=False):
    """Gespeichertes Ergebnis, bei Bedarf neu gerechnet. Rückgabe: (Ergebnis, Hinweis)."""
    with LOCK:
        settings = config.load()
        cached = read(day)
        if cached and not force and cached.get("fingerprint") == fingerprint(settings):
            if cached["complete"] or now_ts() - cached["computed"] < REFRESH_TODAY:
                return cached, None
        try:
            return compute(day, settings), None
        except Exception as error:
            expected = isinstance(error, (NoData, sources.Unavailable))
            note = str(error) if expected else f"Berechnung fehlgeschlagen: {error}"
            if not expected:
                print(f"Fehler bei {day}: {error!r}", flush=True)
            if cached:
                return cached, "Gespeicherter Stand, neu rechnen nicht möglich. " + note
            return None, note


BUSY = {"count": 0}   # >0, solange irgendein Lauf (Knopf, Einstellungsänderung, Nachtlauf) rechnet


def run_recent(days=7, force=False, progress=None):
    """Die letzten Tage inklusive heute. Rückgabe: Liste (Datum, ok, Hinweis)."""
    BUSY["count"] += 1
    try:
        return _run_recent(days, force, progress)
    finally:
        BUSY["count"] -= 1


def _run_recent(days, force, progress):
    zone = ZoneInfo(ha.config()["time_zone"])
    last = today(zone)
    report = []
    # älteste zuerst, damit die Vorhersage für heute auf den Vortagen aufbauen kann
    for offset in range(days, -1, -1):
        day = last - timedelta(days=offset)
        result, note = get(day, force=force)
        report.append({"date": day.isoformat(), "ok": result is not None, "note": note})
        if progress:
            progress(len(report), days + 1)
    return report


def summary(days=7):
    """Ausschöpfungsgrad über die letzten vollständigen Tage, nach Potenzial gewichtet."""
    achieved = potential = 0.0
    count = 0
    fp = fingerprint(config.load())
    for name in reversed(stored_days()):
        data = read(date.fromisoformat(name))
        if not data or not data["complete"] or data["fingerprint"] != fp:
            continue
        kpi = data["kpi"]
        achieved += kpi["cost_reference"] - kpi["cost_actual"]
        potential += kpi["cost_reference"] - kpi["cost_optimum"]
        count += 1
        if count == days:
            break
    if not count or potential < 0.05:
        return {"efficiency": None, "days": count}
    return {"efficiency": round(100 * achieved / potential, 1), "days": count,
            "achieved_eur": round(achieved, 2), "potential_eur": round(potential, 2)}


def scheduler():
    """Hält die letzten Tage aktuell, damit die 7-Tage-Zahl auch ohne Knopfdruck vollständig ist.
    Fertige Tage kommen aus dem Speicher, gerechnet wird nur, was fehlt oder veraltet ist."""
    wait = min(60.0, float(os.environ.get("SCHEDULER_SECONDS", "3600")))
    while True:
        time.sleep(wait)
        wait = float(os.environ.get("SCHEDULER_SECONDS", "3600"))
        try:
            if not config.missing(config.load()):
                run_recent(days=7)
        except Exception as error:
            print(f"Nachtlauf: {error!r}", flush=True)


def period_bounds(period, anchor):
    """Erster und letzter Tag des Zeitraums (Woche ab Montag, Monat, Jahr), der `anchor` enthält."""
    if period == "week":
        start = anchor - timedelta(days=anchor.weekday())
        return start, start + timedelta(days=6)
    if period == "month":
        start = anchor.replace(day=1)
        nxt = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        return start, nxt - timedelta(days=1)
    if period == "year":
        return anchor.replace(month=1, day=1), anchor.replace(month=12, day=31)
    raise ValueError(period)


def _combine(days):
    """Summiert Tageswerte zu Kennzahlen des Zeitraums; Effizienz nach Potenzial gewichtet."""
    kpi = {}
    for entry in days:
        for key, value in entry["kpi"].items():
            if value is not None:
                kpi[key] = kpi.get(key, 0.0) + value
    kpi = {key: round(value, 2 if key.startswith("cost") else 1) for key, value in kpi.items()}
    ref, act, opt = (kpi.get(k, 0.0) for k in ("cost_reference", "cost_actual", "cost_optimum"))
    prices = [e["price_avg"] for e in days if e["price_avg"] is not None]
    return {"kpi": kpi, "days": len(days),
            "efficiency": None if not days else optimizer.efficiency(ref, act, opt),
            "price_avg": round(sum(prices) / len(prices), 2) if prices else None}


def aggregate(period, anchor):
    """Auswertung über mehrere gespeicherte Tage: Woche, Monat oder Jahr.

    Es zählen nur vollständige Tage, die mit den aktuellen Einstellungen gerechnet wurden.
    Zurück kommen die Summe und eine Reihe je Tag (Woche, Monat) bzw. je Monat (Jahr).
    """
    first, last = period_bounds(period, anchor)
    fp = fingerprint(config.load())
    days = []
    for name in stored_days():
        day = date.fromisoformat(name)
        if not first <= day <= last:
            continue
        data = read(day)
        if not data or not data.get("complete") or data.get("fingerprint") != fp:
            continue
        prices = [v for v in data["series"]["price"] if v is not None]
        days.append({"date": name, "kpi": data["kpi"],
                     "price_avg": round(100 * sum(prices) / len(prices), 2) if prices else None})
    result = _combine(days)
    if period == "year":
        months = {}
        for entry in days:
            months.setdefault(entry["date"][:7], []).append(entry)
        buckets = [{"label": key, **_combine(group)} for key, group in sorted(months.items())]
    else:
        buckets = [{"label": entry["date"], **_combine([entry])} for entry in days]
    for bucket in buckets:
        bucket["efficiency"] = None if bucket["efficiency"] is None else round(bucket["efficiency"], 1)
    efficiency = result["efficiency"]
    return {"period": period, "from": first.isoformat(), "to": last.isoformat(),
            "length": (last - first).days + 1, **result,
            "efficiency": None if efficiency is None else round(efficiency, 1), "buckets": buckets}
