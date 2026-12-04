"""Aus der Home-Assistant-Historie Zeitschritt-Reihen machen."""
from bisect import bisect_right

from optimizer import EV_ETA, EV_MAX_KW

FAST_CHARGE_KW = 13.0     # schneller kann die Wallbox nicht laden


def power_slots(points, factor, edges, transform=lambda v: v):
    """Zeitgewichtetes Mittel je Zeitschritt in kW (None, wenn weniger als die Hälfte belegt ist)."""
    result = []
    times = [p[0] for p in points]
    for start, end in zip(edges, edges[1:]):
        index = max(0, bisect_right(times, start) - 1)
        total = covered = 0.0
        while index < len(points) and points[index][0] < end:
            t0 = max(start, points[index][0])
            t1 = min(end, points[index + 1][0] if index + 1 < len(points) else end)
            value = points[index][1]
            if value is not None and t1 > t0:
                total += transform(value * factor) * (t1 - t0)
                covered += t1 - t0
            index += 1
        result.append(total / covered if covered >= (end - start) / 2 else None)
    return result


def changes(points):
    """Nur echte Wertänderungen (nicht verfügbare Zustände werden übersprungen)."""
    result = []
    for ts, value in points:
        if value is not None and (not result or result[-1][1] != value):
            result.append((ts, value))
    return result


def spread(series, edges, start, end, amount):
    """Verteilt eine Energiemenge gleichmäßig auf [start, end] über die Zeitschritte."""
    duration = max(end - start, 1.0)
    for i, (a, b) in enumerate(zip(edges, edges[1:])):
        overlap = min(b, end) - max(a, start)
        if overlap > 0:
            series[i] += amount * overlap / duration


def mark(series, edges, start, end):
    for i, (a, b) in enumerate(zip(edges, edges[1:])):
        if min(b, end) - max(a, start) > 0:
            series[i] = True


def soc_at(points, ts, capacity):
    """Ladestand in kWh zum Zeitpunkt (zuletzt gemeldeter Wert)."""
    steps = changes(points)
    if not steps:
        return None
    index = bisect_right([p[0] for p in steps], ts) - 1
    return steps[max(0, index)][1] / 100.0 * capacity


def battery_flows(points, capacity, edges):
    """Energieänderung im Speicher je Zeitschritt in kWh (positiv = geladen)."""
    delta = [0.0] * (len(edges) - 1)
    steps = changes(points)
    for (t0, v0), (t1, v1) in zip(steps, steps[1:]):
        energy = (v1 - v0) / 100.0 * capacity
        # Ein Sprung nach langer Ruhe gehört in die Zeit kurz vor der Meldung.
        duration = min(t1 - t0, max(1800.0, abs(energy) / max(0.5 * capacity, 0.1) * 3600))
        spread(delta, edges, t1 - duration, t1, energy)
    return delta


def ev_flows(points, capacity, edges, available):
    """Zerlegt den Ladestand des Autos in Heimladen (AC, kWh), externes Laden (kWh im Akku),
    Fahrverbrauch (kWh) und Abwesenheit. available: je Zeitschritt kWh, die das Haus hergab."""
    n = len(edges) - 1
    home, external, drive = [0.0] * n, [0.0] * n, [0.0] * n
    away = [False] * n
    steps = changes(points)
    segment = []

    def close():
        if not segment:
            return
        energy = sum(s[2] for s in segment)
        ac = energy / EV_ETA
        first_t0, first_t1 = segment[0][0], segment[0][1]
        start = max(first_t0, first_t1 - max(1800.0, segment[0][2] / EV_ETA / EV_MAX_KW * 3600))
        end = segment[-1][1]
        fast = False
        if len(segment) > 1:
            span = end - first_t1
            fast = span > 0 and (energy - segment[0][2]) / EV_ETA / (span / 3600) > FAST_CHARGE_KW
        elif first_t1 > first_t0:
            # nur eine Meldung: die Ruhezeit davor ist die längstmögliche Ladedauer
            fast = ac / ((first_t1 - first_t0) / 3600) > FAST_CHARGE_KW
        fast = fast and energy >= 0.03 * capacity
        if not fast and energy >= 0.05 * capacity:
            # Auswärts an einer Säule: das Haus hat diese Energie gar nicht abgegeben.
            supplied = [0.0] * n
            spread(supplied, edges, start, end, 1.0)
            inside = supplied[:]
            house = sum(available[i] for i in range(n) if inside[i] > 0)
            fast = sum(inside) > 0.99 and house < 0.6 * ac
        for t0, t1, part in segment:
            begin = max(t0, t1 - max(1800.0, part / EV_ETA / EV_MAX_KW * 3600))
            if fast:
                spread(external, edges, begin, t1, part)
                mark(away, edges, begin, t1)
            else:
                spread(home, edges, begin, t1, part / EV_ETA)
        segment.clear()

    for (t0, v0), (t1, v1) in zip(steps, steps[1:]):
        energy = (v1 - v0) / 100.0 * capacity
        if energy > 0:
            if segment and t0 - segment[-1][1] > 1800:
                close()
            segment.append((t0, t1, energy))
            continue
        close()
        used = -energy
        big_step = v0 - v1 >= 3
        begin = max(t0, t1 - (3 * 3600 if big_step else 1800))
        spread(drive, edges, begin, t1, used)
        # deutlicher Abfall = unterwegs; langsames Absinken im Stand zählt nicht
        hours = max((t1 - t0) / 3600, 1 / 60)
        if big_step or used / hours > 0.8:
            mark(away, edges, begin, t1)
    close()
    return home, external, drive, away
