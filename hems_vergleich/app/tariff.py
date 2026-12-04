"""Strompreise je Zeitschritt: Börsenpreis plus MwSt, Modul 3, Stufentarif, Festpreis."""
from sources import VAT


def _minutes(text):
    hour, minute = str(text).split(":")[:2]
    return int(hour) * 60 + int(minute)


def in_windows(local, windows):
    minute = local.hour * 60 + local.minute
    weekend = local.weekday() >= 5
    for window in windows or []:
        try:
            start, end = _minutes(window["from"]), _minutes(window["to"])
        except (KeyError, ValueError):
            continue
        days = window.get("days", "all")
        if (days == "week" and weekend) or (days == "weekend" and not weekend):
            continue
        if end == 0:
            end = 24 * 60
        inside = start <= minute < end if end > start else minute >= start or minute < end
        if inside:
            return True
    return False


def level(local, config):
    """ht, nt oder st. Bei Überlappung gilt der Hochtarif."""
    if in_windows(local, config.get("ht_windows")):
        return "ht"
    if in_windows(local, config.get("nt_windows")):
        return "nt"
    return "st"


def number(value, default=0.0):
    return default if value is None else float(value)


def buy_price(local, spot, tariff):
    """EUR/kWh brutto. Ohne Grundpreis und sonstige fixe Bestandteile."""
    kind = tariff.get("type", "dynamic")
    if kind == "fixed":
        return number(tariff.get("fixed_ct")) / 100
    if kind == "tiered":
        tiers = tariff.get("tiers", {})
        return number(tiers.get(f"{level(local, tiers)}_ct")) / 100
    price = spot * VAT
    if tariff.get("modul3"):
        m3 = tariff.get("m3", {})
        quarter = (local.month - 1) // 3 + 1
        name = level(local, m3) if quarter in m3.get("quarters", [1, 2, 3, 4]) else "st"
        price += number(m3.get(f"{name}_ct")) / 100
    return price


def sell_price(spot, feed_in):
    """EUR/kWh Einspeisung. Nie negativ: bei negativen Preisen wird abgeregelt."""
    if feed_in.get("type") == "spot":
        return max(0.0, spot)
    return max(0.0, number(feed_in.get("ct")) / 100)
