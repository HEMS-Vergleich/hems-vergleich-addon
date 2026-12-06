"""Gemeinsame Regeln für Peer-Gruppen und die Kennzahl je Installation."""
from datetime import date, timedelta

MIN_GROUP = 5          # kleinste Gruppe, die veröffentlicht wird (Konzept, Abschnitt 5)
MIN_DAYS = 7           # vollständige Tage, damit eine Installation zählt
WINDOW_DAYS = 30
PLAUSIBLE = (-200.0, 150.0)
KEEP_DAYS = 120


SOLAR_MIN_PV = 3 * MIN_GROUP   # Terzile gibt es erst ab 15 Installationen mit PV


def device_key(devices):
    car = "ev2" if devices.get("ev") and devices.get("ev2") else "ev" if devices.get("ev") else None
    labels = (("pv", devices.get("pv")), ("bat", devices.get("battery")), ("hp", devices.get("hp")),
              (car, car))
    return "-".join(label for label, on in labels if on) or "none"


def class_ids(setup, band=None):
    """Von speziell nach allgemein: Gerätekombination, Tarifart und Solarklasse (1 bis 3, nur mit PV),
    dann ohne Solarklasse, nur Gerätekombination, alle."""
    key = device_key(setup["devices"])
    ids = [f"{key}__{setup['tariff']['type']}", key, "all"]
    if band:
        ids.insert(0, f"{key}__{setup['tariff']['type']}__s{band}")
    return ids


def solar_ratio(record, today):
    """PV-Erzeugung im Verhältnis zum Verbrauch im selben Fenster wie die Effizienz. None ohne PV."""
    if not record["setup"]["devices"].get("pv"):
        return None
    cutoff = (today - timedelta(days=WINDOW_DAYS)).isoformat()
    pv = use = 0.0
    for day, data in record.get("days", {}).items():
        if day < cutoff or not data.get("complete"):
            continue
        pv += data["kpi"].get("pv_kwh") or 0.0
        use += data["kpi"].get("consumption_kwh") or 0.0
    return pv / use if use > 0 else None


def solar_band(ratio, cuts):
    if ratio is None or not cuts:
        return None
    return 1 + (ratio > cuts[0]) + (ratio > cuts[1])


def efficiency_30d(record, today):
    """Ausschöpfungsgrad der letzten 30 Tage, nach Potenzial gewichtet. None, wenn zu wenig Tage."""
    return efficiency_window(record, today, WINDOW_DAYS, MIN_DAYS)


def efficiency_7d(record, today):
    """Wie efficiency_30d für die Rangliste: letzte 7 Tage, mindestens 4 vollständige."""
    return efficiency_window(record, today, 7, 4)


def efficiency_window(record, today, window, min_days):
    cutoff = (today - timedelta(days=window)).isoformat()
    achieved = potential = 0.0
    count = 0
    for day, data in record.get("days", {}).items():
        if day < cutoff or not data.get("complete"):
            continue
        kpi = data["kpi"]
        achieved += kpi["cost_reference"] - kpi["cost_actual"]
        potential += kpi["cost_reference"] - kpi["cost_optimum"]
        count += 1
    if count < min_days or potential < 0.05:
        return None
    value = round(100 * achieved / potential, 1)
    if not PLAUSIBLE[0] <= value <= PLAUSIBLE[1]:
        return None
    return value


def quantile(sorted_values, q):
    if not sorted_values:
        return None
    position = q * (len(sorted_values) - 1)
    low = int(position)
    high = min(low + 1, len(sorted_values) - 1)
    return sorted_values[low] + (sorted_values[high] - sorted_values[low]) * (position - low)


def distribution(values):
    """19 Perzentile (5 bis 95) und n. Nur bei n >= MIN_GROUP."""
    if len(values) < MIN_GROUP:
        return None
    ordered = sorted(values)
    return {"n": len(ordered),
            "q": [round(quantile(ordered, step / 100), 1) for step in range(5, 100, 5)]}


def today_utc():
    return date.today()


def rank_in(value, sorted_values):
    """Rang (1 = beste Effizienz) und Perzentil (Anteil schlechterer Werte) von value in der Gruppenliste."""
    if value is None or not sorted_values:
        return None
    better = sum(1 for v in sorted_values if v > value)
    n = len(sorted_values)
    below = sum(1 for v in sorted_values if v < value)
    return {"rank": better + 1, "n": n, "percentile": round(100 * below / n)}
