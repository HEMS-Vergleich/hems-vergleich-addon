"""Haushaltsstrom und Wärmepumpe trennen, wenn es keinen eigenen Wärmepumpen-Messwert gibt.

Der Tagesbedarf der Wärmepumpe kommt aus dem Modell. Was vom gemessenen Verbrauch übrig bleibt,
ist Haushaltsstrom und wird nach dem Standardlastprofil H25 über den Tag verteilt. Wann der
Strom tatsächlich floss, steckt in den Netzkosten und zählt damit für das HEMS.
"""
import json
import os

with open(os.path.join(os.path.dirname(__file__), "h25.json"), encoding="utf-8") as f:
    H25 = json.load(f)["months"]


def weight(local):
    """Relative Höhe des Haushaltsprofils; Sonntage wie Feiertage, Feiertage werden nicht erkannt."""
    kind = {5: "SA", 6: "FT"}.get(local.weekday(), "WT")
    return H25[str(local.month)][kind][local.hour * 4 + local.minute // 15]


def split(residual_kw, hp_demand_kw, hp_max_kw, times, dt):
    """Gemessener Verbrauch (ohne Speicher und Auto) → (Haushaltsprofil in kW, Anteil des WP-Bedarfs).

    Der Anteil ist kleiner als 1, wenn weniger Strom gemessen wurde, als das Modell erwartet.
    """
    total = max(0.0, sum(residual_kw) * dt)
    need = sum(min(hp_max_kw, p) for p in hp_demand_kw) * dt
    share = min(1.0, total / need) if need > 0 else 0.0
    house = total - need * share
    weights = [weight(t) for t in times]
    return [house * w / sum(weights) / dt for w in weights], share
