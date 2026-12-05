"""Kostenminimaler Tagesfahrplan als lineares Programm (gemischt-ganzzahlig, HiGHS über SciPy),
dazu der Referenzbetrieb ohne Optimierung.

Alle Reihen sind Listen je Zeitschritt, Leistungen in kW, Energien in kWh.
"""
import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import csc_matrix

BATTERY_ETA = 0.92      # je Richtung, wie im Shyft-Optimierer
BATTERY_C_RATE = 0.5    # Laden und Entladen mit 50 % der Kapazität
EV_ETA = 0.93
EV_MAX_KW = 11.0
HP_MUST_RUN = 0.3       # Anteil des Wärmepumpenstroms, der gleichmäßig durchläuft
PENALTY = 100.0         # EUR je kWh verletzter Randbedingung (nur bei widersprüchlichen Messwerten)


class Problem:
    def __init__(self):
        self.lower, self.upper, self.cost, self.integer = [], [], [], []
        self.rows, self.cols, self.vals, self.low, self.high = [], [], [], [], []

    def var(self, lower=0.0, upper=np.inf, cost=0.0, integer=False):
        self.lower.append(lower)
        self.upper.append(upper)
        self.cost.append(cost)
        self.integer.append(1 if integer else 0)
        return len(self.cost) - 1

    def add(self, terms, low=-np.inf, high=np.inf):
        row = len(self.low)
        for index, value in terms:
            self.rows.append(row)
            self.cols.append(index)
            self.vals.append(value)
        self.low.append(low)
        self.high.append(high)

    def solve(self):
        matrix = csc_matrix((self.vals, (self.rows, self.cols)), shape=(len(self.low), len(self.cost)))
        result = milp(
            c=np.array(self.cost), integrality=np.array(self.integer),
            bounds=Bounds(np.array(self.lower), np.array(self.upper)),
            constraints=LinearConstraint(matrix, np.array(self.low), np.array(self.high)),
            options={"time_limit": 30, "mip_rel_gap": 1e-4},
        )
        if result.x is None:
            raise RuntimeError(f"Optimierung fehlgeschlagen: {result.message}")
        return result.x


def optimize(day):
    """day: dt, buy, sell, load, pv und optional battery, ev, hp (siehe engine.py)."""
    dt, n = day["dt"], len(day["buy"])
    battery, ev, hp = day.get("battery"), day.get("ev"), day.get("hp")
    p = Problem()
    imp, exp, pv, ch, dis, soc, evp, ev_soc, ext, low, hpp = ([] for _ in range(11))
    if battery:
        cap, power = battery["kwh"], battery["kwh"] * BATTERY_C_RATE
        soc.append(p.var(battery["start"], battery["start"]))
    if ev:
        ev_soc.append(p.var(ev["start"], ev["start"]))
    if hp:
        possible = sum(hp["cop"]) * hp["max_kw"] * dt
        demand = min(sum(hp["heat"]), possible)
        # 30 % des Tagesbedarfs sind nicht verschiebbar und laufen als Grundlast durch
        mean_kw = sum(min(hp["max_kw"], x) for x in hp["demand_kw"]) / n
        base = min(HP_MUST_RUN * mean_kw, hp["max_kw"], demand / (sum(hp["cop"]) * dt))
    # Obergrenze für den Netzanschluss (nur für die Entweder-oder-Bedingung)
    big = 100.0 + max(day["load"] + [0.0]) + max(day["pv"] + [0.0]) + (power if battery else 0.0)
    for t in range(n):
        load = day["load"][t]
        imp.append(p.var(0, big, day["buy"][t] * dt))
        exp.append(p.var(0, big, -day["sell"][t] * dt))
        pv.append(p.var(0, max(0.0, day["pv"][t])))
        balance = [(imp[t], 1), (pv[t], 1), (exp[t], -1)]
        # Eingespeist werden darf nur Erzeugung, nicht aus dem Netz oder der Batterie.
        p.add([(exp[t], 1), (pv[t], -1)], high=max(0.0, -load))
        if day["sell"][t] > day["buy"][t] - 1e-9:
            # sonst würde gleichzeitiges Beziehen und Einspeisen Geld verdienen
            z = p.var(0, 1, integer=True)
            p.add([(imp[t], 1), (z, -big)], high=0)
            p.add([(exp[t], 1), (z, big)], high=big)
        if battery:
            ch.append(p.var(0, power, 1e-5))
            dis.append(p.var(0, power, 1e-5))
            soc.append(p.var(0, max(cap, battery["start"])))
            p.add([(soc[t + 1], 1), (soc[t], -1), (ch[t], -BATTERY_ETA * dt), (dis[t], dt / BATTERY_ETA)], 0, 0)
            balance += [(dis[t], 1), (ch[t], -1)]
            if day["buy"][t] < 0:
                z = p.var(0, 1, integer=True)
                p.add([(ch[t], 1), (z, -power)], high=0)
                p.add([(dis[t], 1), (z, power)], high=power)
        if ev:
            evp.append(p.var(0, 0 if ev["away"][t] else EV_MAX_KW, 1e-6 * t / n))
            ev_soc.append(p.var(0, max(ev["kwh"], ev["start"])))
            ext.append(p.var(0, max(0.0, ev["external"][t])))   # Ladung unterwegs, extern bezahlt
            low.append(p.var(0, np.inf, PENALTY))               # Notventil, falls Fahrt sonst unmöglich
            p.add([(ev_soc[t + 1], 1), (ev_soc[t], -1), (evp[t], -EV_ETA * dt), (ext[t], -1), (low[t], -1)],
                  -ev["drive"][t], -ev["drive"][t])
            balance.append((evp[t], -1))
        if hp:
            hpp.append(p.var(base, hp["max_kw"], 1e-6 * t / n))
            balance.append((hpp[t], -1))
        p.add(balance, load, load)
    if battery:
        short = p.var(0, np.inf, PENALTY)
        p.add([(soc[n], 1), (short, 1)], low=battery["end"])
    if ev:
        short = p.var(0, np.inf, PENALTY)
        p.add([(ev_soc[n], 1), (short, 1)], low=ev["end"])
    if hp:
        # gleiche Wärmemenge wie im Referenzbetrieb, verteilt auf die günstigsten Zeitschritte
        p.add([(hpp[t], hp["cop"][t] * dt) for t in range(n)], demand, demand)
    x = p.solve()

    def take(index):
        return [float(max(0.0, x[i])) for i in index] if index else [0.0] * n

    result = {
        "import": take(imp), "export": take(exp), "battery_charge": take(ch), "battery_discharge": take(dis),
        "ev": take(evp), "hp": take(hpp),
        "battery_soc": [float(x[i]) for i in soc], "ev_soc": [float(x[i]) for i in ev_soc],
    }
    result["cost"] = cost(day, result["import"], result["export"])
    return result


def cost(day, imports, exports):
    return sum((b * i - s * e) * day["dt"] for b, s, i, e in zip(day["buy"], day["sell"], imports, exports))


def reference_charging(ev, n, dt):
    """Lädt mit voller Leistung, sobald das Auto angesteckt ist (plugged_from), bis die Energie
    des Tages nachgeladen ist. Reicht der Startstand für eine frühere Fahrt nicht, wird vorher geladen.
    Rückgabe: (Leistung je Zeitschritt, nicht untergebrachte kWh)."""
    power = [0.0] * n
    remaining = max(0.0, ev["end"] - ev["start"] + sum(ev["drive"]) - sum(ev["external"])) / EV_ETA

    def charge(t, wanted):
        nonlocal remaining
        if ev["away"][t]:
            return 0.0
        added = max(0.0, min(EV_MAX_KW - power[t], wanted / dt, remaining / dt))
        power[t] += added
        remaining -= added * dt
        return added * dt

    # Pflichtladung vor Fahrten, die der Startstand allein nicht deckt
    level, plugged_from = ev["start"], ev.get("plugged_from", 0)
    for t in range(min(plugged_from, n)):
        level += ev["external"][t] - ev["drive"][t]
        if level < 0:
            for earlier in range(t):
                level += charge(earlier, -level / EV_ETA) * EV_ETA
                if level >= 0:
                    break
    for t in list(range(plugged_from, n)) + list(range(plugged_from)):
        charge(t, remaining)
    return power, remaining


def reference(day):
    """Ohne Optimierung: Auto lädt sofort, Batterie nur Eigenverbrauch, Wärmepumpe nach Bedarf."""
    dt, n = day["dt"], len(day["buy"])
    battery, ev, hp = day.get("battery"), day.get("ev"), day.get("hp")
    hp_power = [0.0] * n
    if hp:
        hp_power = [min(hp["max_kw"], p) for p in hp["demand_kw"]]
    ev_power, ev_missing = reference_charging(ev, n, dt) if ev else ([0.0] * n, 0.0)
    imports, exports = [], []
    soc = battery["start"] if battery else 0.0
    for t in range(n):
        net = day["load"][t] + ev_power[t] + hp_power[t] - day["pv"][t]
        if battery:
            limit = battery["kwh"] * BATTERY_C_RATE
            if net < 0:
                charge = min(-net, limit, max(0.0, battery["kwh"] - soc) / BATTERY_ETA / dt)
                soc += charge * dt * BATTERY_ETA
                net += charge
            else:
                discharge = min(net, limit, max(0.0, soc) * BATTERY_ETA / dt)
                soc -= discharge * dt / BATTERY_ETA
                net -= discharge
        imports.append(max(0.0, net))
        exports.append(max(0.0, -net))
    total = cost(day, imports, exports)
    # Unterschiedliche Endstände mit dem mittleren Preis ausgleichen, damit gleich viel Energie verglichen wird.
    mean_price = sum(day["buy"]) / n
    if battery:
        gap = battery["end"] - soc
        total += gap * mean_price / BATTERY_ETA if gap > 0 else gap * mean_price * BATTERY_ETA
    total += ev_missing * mean_price
    return {"import": imports, "export": exports, "ev": ev_power, "hp": hp_power, "cost": total}


def efficiency(cost_reference, cost_actual, cost_optimum):
    """Ausschöpfungsgrad in Prozent; None, wenn es an dem Tag praktisch nichts zu holen gab."""
    potential = cost_reference - cost_optimum
    if potential < 0.05:
        return None
    return 100.0 * (cost_reference - cost_actual) / potential
