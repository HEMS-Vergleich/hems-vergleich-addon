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
HP_MUST_RUN = 0.5       # Anteil des Wärmepumpenstroms, der gleichmäßig durchläuft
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
    """day: dt, buy, sell, load, pv und optional battery, ev, ev2, wallboxes, hp (siehe engine.py).

    Zwei Autos: Mit zwei Wallboxen laden beide unabhängig. Mit einer Wallbox hängt je Zeitschritt höchstens
    ein Auto am Kabel, und es gibt höchstens zwei Ladevorgänge am Tag (also einen Wechsel des Autos)."""
    dt, n = day["dt"], len(day["buy"])
    battery, hp = day.get("battery"), day.get("hp")
    cars = [c for c in (day.get("ev"), day.get("ev2")) if c]
    shared_box = len(cars) == 2 and day.get("wallboxes", 2) == 1
    p = Problem()
    imp, exp, pv, ch, dis, soc, low, hpp = ([] for _ in range(8))
    ev = [{"soc": [p.var(c["start"], c["start"])], "power": [], "ext": [], "low": [], "plug": [], "start": []}
          for c in cars]
    if battery:
        cap, power = battery["kwh"], battery["kwh"] * BATTERY_C_RATE
        soc.append(p.var(battery["start"], battery["start"]))
    if hp:
        possible = sum(hp["cop"]) * hp["max_kw"] * dt
        demand = min(sum(hp["heat"]), possible)
        # 50 % des Tagesbedarfs sind nicht verschiebbar und laufen als Grundlast durch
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
        for car, v in zip(cars, ev):
            v["power"].append(p.var(0, 0 if car["away"][t] else EV_MAX_KW, 1e-6 * t / n))
            v["soc"].append(p.var(0, max(car["kwh"], car["start"])))
            v["ext"].append(p.var(0, max(0.0, car["external"][t])))   # Ladung unterwegs, extern bezahlt
            v["low"].append(p.var(0, np.inf, PENALTY))                # Notventil, falls Fahrt sonst unmöglich
            p.add([(v["soc"][t + 1], 1), (v["soc"][t], -1), (v["power"][t], -EV_ETA * dt),
                   (v["ext"][t], -1), (v["low"][t], -1)], -car["drive"][t], -car["drive"][t])
            balance.append((v["power"][t], -1))
            if shared_box:
                plug = p.var(0, 1, integer=True)             # dieses Auto hängt an der einzigen Wallbox
                v["plug"].append(plug)
                p.add([(v["power"][t], 1), (plug, -EV_MAX_KW)], high=0)
                first = p.var(0, 1)                          # Beginn eines Ladevorgangs (0 -> 1)
                v["start"].append(first)
                before = [(v["plug"][t - 1], 1)] if t else []
                p.add([(first, 1), (plug, -1)] + before, low=0)
        if shared_box:
            p.add([(v["plug"][t], 1) for v in ev], high=1)
        if hp:
            hpp.append(p.var(base, hp["max_kw"], 1e-6 * t / n))
            balance.append((hpp[t], -1))
        p.add(balance, load, load)
    if shared_box:
        # höchstens zwei Ladevorgänge am Tag: ein Auto, dann (nach dem Umstecken) das andere
        p.add([(s, 1) for v in ev for s in v["start"]], high=2)
    if battery:
        short = p.var(0, np.inf, PENALTY)
        p.add([(soc[n], 1), (short, 1)], low=battery["end"])
    for car, v in zip(cars, ev):
        short = p.var(0, np.inf, PENALTY)
        p.add([(v["soc"][n], 1), (short, 1)], low=car["end"])
    if hp:
        # gleiche Wärmemenge wie im Referenzbetrieb, verteilt auf die günstigsten Zeitschritte
        p.add([(hpp[t], hp["cop"][t] * dt) for t in range(n)], demand, demand)
    x = p.solve()

    def take(index):
        return [float(max(0.0, x[i])) for i in index] if index else [0.0] * n

    result = {
        "import": take(imp), "export": take(exp), "battery_charge": take(ch), "battery_discharge": take(dis),
        "ev": take(ev[0]["power"] if ev else None), "ev2": take(ev[1]["power"] if len(ev) > 1 else None),
        "hp": take(hpp),
        "battery_soc": [float(x[i]) for i in soc], "ev_soc": [float(x[i]) for i in ev[0]["soc"]] if ev else [],
        "ev2_soc": [float(x[i]) for i in ev[1]["soc"]] if len(ev) > 1 else [],
    }
    result["cost"] = cost(day, result["import"], result["export"])
    return result


def cost(day, imports, exports):
    return sum((b * i - s * e) * day["dt"] for b, s, i, e in zip(day["buy"], day["sell"], imports, exports))


def reference(day):
    """Feste Benchmark für 0 %, für alle gleich. Nur die Energiemengen stammen vom Tag, die Uhrzeiten nicht:
    Haushalt nach Standardlastprofil (weights), Auto gleichmäßig von 18 bis 24 Uhr (evening),
    Wärmepumpe gleichmäßig, Speicher maximiert den Eigenverbrauch, PV wie gemessen.

    day: buy und sell für den ganzen Tag; load, pv und die Wärmepumpe bis zum gemessenen Zeitpunkt (done).
    ev["home_kwh"] ist die zuhause geladene Energie (AC)."""
    dt, n = day["dt"], len(day["buy"])
    done = day.get("done", n)
    rest = [0.0] * (n - done)
    battery, ev, hp = day.get("battery"), day.get("ev"), day.get("hp")
    load = day["load"][:done]
    if day.get("weights"):
        total = max(0.0, sum(load))
        weights = day["weights"][:done]
        load = [total * w / sum(weights) for w in weights]
    load = load + rest
    pv = day["pv"][:done] + rest
    hp_power = [0.0] * n
    if hp:
        mean_kw = sum(min(hp["max_kw"], p) for p in hp["demand_kw"][:done]) / done
        hp_power = [mean_kw] * done + rest
    ev_power = [0.0] * n
    if ev:
        evening = day.get("evening") or [t >= n * 3 // 4 for t in range(n)]
        power = ev["home_kwh"] / (sum(evening) * dt)
        ev_power = [power if on else 0.0 for on in evening]
    imports, exports = [], []
    soc = battery["start"] if battery else 0.0
    for t in range(n):
        net = load[t] + ev_power[t] + hp_power[t] - pv[t]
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
    if battery:
        mean_price = sum(day["buy"]) / n
        gap = battery["end"] - soc
        total += gap * mean_price / BATTERY_ETA if gap > 0 else gap * mean_price * BATTERY_ETA
    return {"import": imports, "export": exports, "ev": ev_power, "hp": hp_power, "cost": total}


def efficiency(cost_reference, cost_actual, cost_optimum):
    """Ausschöpfungsgrad in Prozent; None, wenn es an dem Tag praktisch nichts zu holen gab."""
    potential = cost_reference - cost_optimum
    if potential < 0.05:
        return None
    return 100.0 * (cost_reference - cost_actual) / potential
