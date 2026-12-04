"""Wärmepumpe: Zusammenhang Außentemperatur, Wärmebedarf und Stromverbrauch.

COP wie im Shyft-Optimierer: 5,5 - (Zieltemperatur - Außentemperatur) / 20, mindestens 0,5.
Vorlauftemperatur aus der Heizkurve mit den Shyft-Standardwerten (Niveau 0, Steigung 1,2).
Der Heizbedarf wächst linear unterhalb der Heizgrenze; deren Höhe ergibt sich im Shyft-Modell
aus den inneren Wärmegewinnen (rund 4 K unter der Raumtemperatur).
"""
ROOM_C = 21.0
HEATING_LIMIT_C = 17.0
CURVE_LEVEL = 0.0
CURVE_SLOPE = 1.2
TANK_C = 50.0
COP_MIN = 0.5
HOT_WATER_SHARE = 0.18   # Anteil Warmwasser am Jahresstromverbrauch (Annahme)


def cop_heating(outside):
    flow = ROOM_C + CURVE_LEVEL + CURVE_SLOPE * max(0.0, ROOM_C - outside)
    return max(COP_MIN, 5.5 - (flow - outside) / 20.0)


def cop_hot_water(outside):
    return max(COP_MIN, 5.5 - (TANK_C - outside) / 20.0)


def calibrate(annual_kwh, temperatures):
    """Eicht das Modell so, dass ein Jahr am Standort den angegebenen Stromverbrauch ergibt.
    Rückgabe: (kWh Wärme je Kelvin und Stunde, kW Wärme für Warmwasser)."""
    scale = 8760.0 / len(temperatures)
    heating = scale * sum(max(0.0, HEATING_LIMIT_C - t) / cop_heating(t) for t in temperatures)
    water = scale * sum(1.0 / cop_hot_water(t) for t in temperatures)
    share = HOT_WATER_SHARE if heating > 0 else 1.0
    k = annual_kwh * (1 - share) / heating if heating > 0 else 0.0
    w = annual_kwh * share / water
    return k, w


def day_profile(model, outside, dt):
    """Je Zeitschritt: (Wärmebedarf in kWh, mittlerer COP, Strom bei bedarfsgeführtem Betrieb in kW)."""
    k, w = model
    heat, cop, power = [], [], []
    for t in outside:
        q_heat = k * max(0.0, HEATING_LIMIT_C - t)
        electric = q_heat / cop_heating(t) + w / cop_hot_water(t)
        heat.append((q_heat + w) * dt)
        cop.append((q_heat + w) / electric if electric > 0 else cop_heating(t))
        power.append(electric)
    return heat, cop, power
