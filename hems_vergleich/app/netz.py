"""§ 14a Modul 3: Netzentgelte je Netzbetreiber aus der Community-Datenbank Par14a-Database.

https://github.com/the78mole/Par14a-Database – je Jahr eine JSON-Datei mit Nettopreisen und
Zeitfenstern je Quartal. Abgerufen wird nur auf Wunsch (Auswahl des Netzbetreibers), nie im
Hintergrund: Die Werte soll man beim Übernehmen kontrollieren können.
"""
import json
import os
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

from sources import VAT

BASE_URL = os.environ.get("PAR14A_URL", "https://the78mole.github.io/Par14a-Database/daten")
DATA_DIR = os.environ.get("DATA_DIR", "/data")
CACHE_SECONDS = 3600
_cache = {}                 # Jahr -> (Abrufzeit, {vnb_id: Eintrag})


class Failed(Exception):
    """Meldung für die Oberfläche."""


def current_year():
    now = float(os.environ.get("FAKE_NOW") or time.time())
    return datetime.fromtimestamp(now, ZoneInfo("Europe/Berlin")).year


def outdated(settings):
    """Stammen die übernommenen Netzentgelte aus einem früheren Jahr?"""
    tariff, operator = settings["tariff"], settings["grid_operator"]
    return bool(tariff["type"] == "dynamic" and tariff["modul3"] and operator["id"]
                and operator["year"] and operator["year"] < current_year())


def _entries(year, fresh=False):
    cached = _cache.get(year)
    if cached and not fresh and time.time() - cached[0] < CACHE_SECONDS:
        return cached[1]
    try:
        response = requests.get(f"{BASE_URL}/{year}.json", timeout=30)
        if response.status_code == 404:
            raise Failed(f"Für {year} gibt es in der Datenbank noch keine Daten.")
        response.raise_for_status()
        entries = {str(e["vnb_id"]): e for e in response.json()}
    except (requests.RequestException, ValueError, KeyError, TypeError) as error:
        raise Failed(f"Netzentgelt-Datenbank nicht erreichbar: {error}") from error
    _cache[year] = (time.time(), entries)
    return entries


def _quarters(sheet):
    """Quartale mit Modul 3. Die Datenbank liefert sie als Text, z. B. "1,4"."""
    found = {int(q) for q in re.findall(r"[1-4]", str(sheet.get("m3_quartale_aktiv") or ""))}
    if not found:
        found = {int(q) for q, w in (sheet.get("zf") or {}).items() if w.get("ht") or w.get("nt")}
    return sorted(found)


def _windows(texts):
    result = []
    for text in texts or []:
        match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*[-–]\s*(\d{1,2}):(\d{2})\s*", str(text))
        if not match:
            raise ValueError(text)
        h1, m1, h2, m2 = (int(g) for g in match.groups())
        if h1 > 23 or h2 > 24 or m1 > 59 or m2 > 59:
            raise ValueError(text)
        # 24:00 gibt es im Eingabefeld nicht; als Ende bedeutet 00:00 dasselbe.
        result.append({"from": f"{h1:02d}:{m1:02d}", "to": f"{h2 % 24:02d}:{m2:02d}", "days": "all"})
    return result


def _usable(entry):
    sheet = entry.get("pb") or {}
    return isinstance(sheet.get("m3_st_ct_kwh"), (int, float)) and bool(sheet.get("zf"))


def operators():
    year = current_year()
    items = [{"id": key, "name": e.get("name") or key,
              "place": " ".join(str(e.get(k) or "") for k in ("plz", "ort")).strip()}
             for key, e in _entries(year).items() if _usable(e)]
    return {"year": year, "operators": sorted(items, key=lambda i: i["name"].lower())}


def tariff_for(operator_id):
    """Werte eines Netzbetreibers für das laufende Jahr, brutto und im Format der Einstellungen."""
    year = current_year()
    entry = _entries(year, fresh=True).get(str(operator_id))
    if not entry or not _usable(entry):
        raise Failed(f"Für diesen Netzbetreiber fehlen die Modul-3-Daten für {year}. Bitte von Hand eintragen.")
    sheet = entry["pb"]
    quarters = _quarters(sheet)
    per_quarter = {}
    try:
        for quarter in quarters:
            windows = (sheet["zf"].get(str(quarter)) or {})
            per_quarter[quarter] = {key: _windows(windows.get(key)) for key in ("ht", "nt")}
    except (ValueError, AttributeError) as error:
        raise Failed(f"Zeitfenster nicht lesbar ({error}). Bitte von Hand eintragen.") from error
    filled = [w for w in per_quarter.values() if w["ht"] or w["nt"]]
    if not filled:
        raise Failed("Im Datensatz stehen keine Zeitfenster. Bitte von Hand eintragen.")
    prices = {}
    for key in ("ht", "st", "nt"):
        net = sheet.get(f"m3_{key}_ct_kwh")
        prices[f"{key}_ct"] = round(net * VAT + 1e-9, 2) if isinstance(net, (int, float)) else None

    warnings = []
    if sheet.get("status") != "endgueltig":
        warnings.append("Das Preisblatt ist noch vorläufig, die Werte können sich ändern.")
    if any(w != filled[0] for w in per_quarter.values()):
        warnings.append("Die Zeitfenster unterscheiden sich je Quartal. Übernommen wurde das erste Quartal "
                        "mit Fenstern, bitte mit dem Preisblatt vergleichen.")
    notes = sheet.get("hinweise")
    if notes:
        warnings.append("Hinweis aus der Datenbank: " + (" ".join(map(str, notes)) if isinstance(notes, list) else str(notes)))
    url = str(sheet.get("preisblatt_url") or sheet.get("quelle_seite_url") or "")
    return {
        "operator": {"id": str(operator_id), "name": entry.get("name") or str(operator_id), "year": year,
                     "status": str(sheet.get("status") or "")},
        "m3": {"quarters": quarters, **prices,
               "ht_windows": filled[0]["ht"], "nt_windows": filled[0]["nt"]},
        "url": url if url.startswith(("https://", "http://")) else "",
        "warnings": warnings,
    }
