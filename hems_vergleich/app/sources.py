"""Externe Daten: Börsenstrompreis (Energy-Charts) und Wetter (open-meteo)."""
import json
import os
import time
from datetime import date, datetime, timedelta, timezone

import requests

DATA_DIR = os.environ.get("DATA_DIR", "/data")
PRICE_URL = os.environ.get("PRICE_URL", "https://api.energy-charts.info/price")
FORECAST_URL = os.environ.get("FORECAST_URL", "https://api.open-meteo.com/v1/forecast")
ARCHIVE_URL = os.environ.get("ARCHIVE_URL", "https://archive-api.open-meteo.com/v1/archive")
VAT = 1.19
PRICE_DAYS_BACK = 10        # so weit zurück holt eine Preisabfrage mindestens
MAX_INLINE_WAIT = 15        # Sekunden, die eine laufende Berechnung auf die API wartet
_blocked_until = 0.0

# Rückfall, falls das Wetterarchiv nicht erreichbar ist: grobe Monatsmittel Deutschland in Grad C.
MONTHLY_MEAN_C = [1.0, 2.0, 5.0, 9.5, 13.5, 17.0, 19.0, 18.5, 14.5, 10.0, 5.0, 2.0]


def _read(name):
    try:
        with open(os.path.join(DATA_DIR, name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write(name, value):
    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, name)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(value, f)
    os.replace(path + ".tmp", path)


class Unavailable(Exception):
    """Externe Daten sind gerade nicht abrufbar; die Meldung ist für die Oberfläche."""


def spot_prices(start_ts, end_ts, local_start, local_end):
    """{Unix-Sekunde: EUR/kWh netto} für den Zeitraum.

    Energy-Charts begrenzt die Zahl der Abfragen. Deshalb holt eine Abfrage gleich alle Tage,
    die das Add-on braucht, das Ergebnis bleibt auf der Platte, und nach einer Ablehnung (429)
    wird erst nach der Wartezeit wieder gefragt."""
    global _blocked_until
    cache = {int(k): v for k, v in (_read("prices.json") or {}).items()}
    if _complete(cache, start_ts, end_ts):
        return cache
    today = date.today()
    first = min(local_start, today - timedelta(days=PRICE_DAYS_BACK))
    last = max(local_end, today + timedelta(days=1))
    for attempt in (1, 2):
        wait = _blocked_until - time.time()
        if wait > 0:
            if attempt == 2 and wait <= MAX_INLINE_WAIT:
                time.sleep(wait)
            else:
                break
        try:
            response = requests.get(
                PRICE_URL,
                params={"bzn": "DE-LU", "start": first.isoformat(), "end": last.isoformat()},
                timeout=30,
            )
            if response.status_code == 429:
                _blocked_until = time.time() + _retry_after(response)
                continue
            response.raise_for_status()
            body = response.json()
        except (requests.RequestException, ValueError) as error:
            raise Unavailable(f"Börsenpreise konnten nicht geladen werden (energy-charts.info): {error}")
        for ts, value in zip(body.get("unix_seconds") or [], body.get("price") or []):
            if value is not None:
                cache[int(ts)] = float(value) / 1000.0
        limit = time.time() - 500 * 86400
        cache = {k: v for k, v in cache.items() if k > limit}
        _write("prices.json", cache)
        return cache
    minutes = max(1, int((_blocked_until - time.time()) / 60 + 0.99))
    raise Unavailable("energy-charts.info nimmt gerade keine weiteren Abfragen an. "
                      f"Bitte in etwa {minutes} Minute{'n' if minutes > 1 else ''} erneut versuchen.")


def _complete(cache, start_ts, end_ts):
    return all(any(ts + q in cache for q in (0, 900, 1800, 2700))
               for ts in range(int(start_ts), int(end_ts), 3600))


def _retry_after(response):
    try:
        return min(3600.0, max(1.0, float(response.headers.get("Retry-After"))))
    except (TypeError, ValueError):
        return 60.0


def price_at(cache, ts):
    """Preis, der zum Zeitpunkt gilt (Viertelstunden- oder Stundenraster)."""
    base = int(ts) - int(ts) % 900
    for offset in (0, 900, 1800, 2700):
        value = cache.get(base - offset)
        if value is not None and (base - offset) // 3600 == base // 3600:
            return value
    return None


def weather(latitude, longitude, max_age=3 * 3600):
    """Stundenwerte Außentemperatur und Einstrahlung: 31 Tage zurück, 2 Tage voraus."""
    key = [round(latitude, 2), round(longitude, 2)]
    cached = _read("weather.json")
    if cached and cached["location"] == key and time.time() - cached["fetched"] < max_age:
        return cached
    try:
        response = requests.get(FORECAST_URL, params={
            "latitude": key[0], "longitude": key[1],
            "hourly": "temperature_2m,global_tilted_irradiance",
            "tilt": 35, "azimuth": 0,
            "past_days": 31, "forecast_days": 2,
            "timeformat": "unixtime", "timezone": "UTC",
        }, timeout=30)
        response.raise_for_status()
        hourly = response.json()["hourly"]
    except (requests.RequestException, KeyError, ValueError):
        if cached and cached["location"] == key:
            return cached
        raise
    result = {
        "location": key, "fetched": time.time(), "time": hourly["time"],
        "temperature": hourly["temperature_2m"], "gti": hourly["global_tilted_irradiance"],
    }
    _write("weather.json", result)
    return result


def at_hour(weather_data, field, ts):
    """Wert der Stunde, zu der ts gehört. Einstrahlung ist bei open-meteo das Mittel der Vorstunde."""
    times = weather_data["time"]
    hour = int(ts) - int(ts) % 3600
    if field == "gti":
        hour += 3600
    index = (hour - times[0]) // 3600
    if 0 <= index < len(times):
        return weather_data[field][index]
    return None


def annual_temperatures(latitude, longitude):
    """Stündliche Außentemperaturen eines Jahres am Standort (zum Eichen des Wärmebedarfs).
    Rückgabe: (Liste, Herkunft)."""
    key = [round(latitude, 2), round(longitude, 2)]
    cached = _read("climate.json")
    if cached and cached["location"] == key and time.time() - cached["fetched"] < 30 * 86400:
        return cached["temperature"], "open-meteo"
    end = date.today() - timedelta(days=7)
    try:
        response = requests.get(ARCHIVE_URL, params={
            "latitude": key[0], "longitude": key[1], "hourly": "temperature_2m",
            "start_date": (end - timedelta(days=364)).isoformat(), "end_date": end.isoformat(),
            "timezone": "UTC",
        }, timeout=60)
        response.raise_for_status()
        values = [v for v in response.json()["hourly"]["temperature_2m"] if v is not None]
        if len(values) < 8000:
            raise ValueError("zu wenige Werte")
    except (requests.RequestException, KeyError, ValueError):
        if cached and cached["location"] == key:
            return cached["temperature"], "open-meteo"
        first = datetime(2025, 1, 1, tzinfo=timezone.utc)
        return [MONTHLY_MEAN_C[(first + timedelta(hours=h)).month - 1] for h in range(8760)], "Monatsmittel"
    _write("climate.json", {"location": key, "fetched": time.time(), "temperature": values})
    return values, "open-meteo"
