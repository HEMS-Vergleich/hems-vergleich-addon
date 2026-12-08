"""Potenzial einer Installation: eine feste, für alle gleiche Gewichtung der Ausstattung.

Einheit sind Punkte, 1 Punkt entspricht 1 kWh Heimspeicher. Die Webseite rechnet die Schieberegler mit
denselben Gewichten (sie stehen in points.json), deshalb gibt es die Formel nur hier.
"""
from datetime import date, timedelta

WEIGHTS = {
    "pv_kwp": 2.0,        # je effektivem kWp
    "battery_kwh": 1.0,   # je kWh nutzbarer Speicherkapazität
    "ev_kwh": 0.5,        # je kWh Autoakku, beide Autos zusammen, ohne Obergrenze
    "hp_kw": 8.0,         # je kW elektrischer Wärmepumpenleistung (5 kW = 40 kWh Speicher)
}
TARIFF_POINTS = {"fixed": 0.0, "tiered": 9.0, "dynamic": 27.0}
MODUL3_POINTS = 9.0

# Typischer PV-Ertrag in Deutschland je kWp und Monat (Summe etwa 990 kWh/kWp im Jahr). Aus dem gemessenen
# Ertrag im Fenster wird damit ein "effektives kWp": im Winter zählt dieselbe Anlage weniger.
MONTHLY_KWH_PER_KWP = [25, 45, 80, 115, 135, 140, 140, 120, 90, 55, 28, 18]


def _days_in_month(day):
    following = date(day.year + (day.month == 12), day.month % 12 + 1, 1)
    return (following - date(day.year, day.month, 1)).days


def reference_kwh_per_kwp(day):
    return MONTHLY_KWH_PER_KWP[day.month - 1] / _days_in_month(day)


def effective_kwp(record, today, window):
    """Gemessener PV-Ertrag der vollständigen Tage im Fenster geteilt durch den typischen Ertrag je kWp."""
    if not record["setup"]["devices"].get("pv"):
        return 0.0
    cutoff = (today - timedelta(days=window)).isoformat()
    measured = reference = 0.0
    for day, data in record.get("days", {}).items():
        if day < cutoff or not data.get("complete"):
            continue
        measured += data["kpi"].get("pv_kwh") or 0.0
        reference += reference_kwh_per_kwp(date.fromisoformat(data.get("source_date", day)))
    return measured / reference if reference > 0 else 0.0


def components(record, today, window):
    setup = record["setup"]
    devices = setup["devices"]
    ev = (setup.get("ev_kwh") or 0.0) if devices.get("ev") else 0.0
    if devices.get("ev") and devices.get("ev2"):
        ev += setup.get("ev2_kwh") or 0.0
    tariff = setup.get("tariff") or {}
    return {
        "pv_kwp": round(effective_kwp(record, today, window), 1),
        "battery_kwh": float(setup.get("battery_kwh") or 0.0) if devices.get("battery") else 0.0,
        "ev_kwh": float(ev),
        "hp_kw": float(setup.get("hp_max_kw") or 0.0) if devices.get("hp") else 0.0,
        "tariff": tariff.get("type", "fixed"),
        "modul3": bool(tariff.get("modul3")),
    }


def score(parts):
    value = sum(WEIGHTS[key] * parts[key] for key in WEIGHTS)
    value += TARIFF_POINTS.get(parts["tariff"], 0.0) + (MODUL3_POINTS if parts["modul3"] else 0.0)
    return round(value, 1)


def public_weights():
    return {"weights": WEIGHTS, "tariff": TARIFF_POINTS, "modul3": MODUL3_POINTS,
            "monthly_kwh_per_kwp": MONTHLY_KWH_PER_KWP}
