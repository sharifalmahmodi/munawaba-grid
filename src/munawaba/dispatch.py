"""MUNAWABA dispatch + baselines + hourly digital-twin simulator.

MUNAWABA (Metered Unmet-need Neighborhood Allocation With Ampere Budgets
and Audit), designed by Sharif AL-MAHMODI for informal ampere-subscription
microgrids: scarce energy is allocated by contracted ampere entitlement,
corrected by a fairness-debt ledger that remembers which feeder was cut,
while diesel runs only in efficient blocks and critical loads are absolute.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from .domain import Assets, Group, Tariff, demand_kw, diesel_litres_per_hour
from .solar import pv_kw

STRATEGIES = ("munawaba", "load_following", "cycle_charging",
              "greedy_rich_first", "proportional_static",
              "munawaba_no_debt", "munawaba_no_mpc", "munawaba_no_lookahead")

@dataclass
class HourResult:
    served: dict; unmet: dict; diesel_kw: float; litres: float
    soc: float; pv: float; grid: float; critical_unmet: float

@dataclass
class SimResult:
    strategy: str; hours: int; diesel_litres: float; diesel_starts: int
    cost_usd: float; demand_kwh: float; served_kwh: float; unmet_kwh: float
    critical_unmet_kwh: float; worst_group_service: float; jain_fairness: float
    battery_throughput_kwh: float; co2_kg: float; service_by_group: dict
    def as_dict(self): return self.__dict__.copy()

class Dispatcher:
    def __init__(self, groups, assets: Assets, tariff: Tariff, strategy="munawaba"):
        self.groups = groups; self.a = assets; self.t = tariff
        self.strategy = strategy
        self.soc = 0.6; self.fuel = assets.fuel_litres
        self.debt = {g.id: 0.0 for g in groups}       # fairness debt ledger
        self.diesel_on = False; self.diesel_run_h = 0; self.diesel_off_h = 99
        self.starts = 0; self.throughput = 0.0
        self.fuel_budget_period = None; self.hour_in_period = 0
        self.scarcity_cap = 1.0; self.pace = 1.0

    # ---------- allocation of scarce energy among feeders ----------
    def allocate(self, available_kw, demands: dict, critical: dict) -> dict:
        served = {g.id: min(critical[g.id], demands[g.id]) for g in self.groups}
        remaining = available_kw - sum(served.values())
        if remaining <= 0:
            # even critical cannot be fully served: share proportionally
            tot = sum(served.values()) or 1
            return {k: v * max(0.0, available_kw) / tot for k, v in served.items()}
        wants = {g.id: max(0.0, demands[g.id] - served[g.id]) for g in self.groups}
        if sum(wants.values()) <= remaining:
            return {g.id: demands[g.id] for g in self.groups}
        if self.strategy == "greedy_rich_first":
            order = sorted(self.groups, key=lambda g: -g.prepaid_balance)
            for g in order:
                give = min(wants[g.id], remaining); served[g.id] += give; remaining -= give
            return served
        # entitlement weights, corrected by fairness debt + vulnerability
        weights = {}
        for g in self.groups:
            w = g.entitlement_kw * g.vulnerability
            if self.strategy.startswith("munawaba") and self.strategy != "munawaba_no_debt":
                w *= (1.0 + 2.5 * max(0.0, self.debt[g.id]))
            weights[g.id] = w
        # Exact weighted water-filling: find lambda so that
        # sum(min(want_g, lambda * weight_g)) == remaining. Solving for
        # lambda (instead of handing out shares from a shrinking pool in
        # list order) makes allocation permutation-invariant: feeder order
        # in the config can never decide who sits in darkness.
        active = [g for g in self.groups if wants[g.id] > 0 and weights[g.id] > 0]
        if active and remaining > 0:
            lo, hi = 0.0, max(wants[g.id] / weights[g.id] for g in active)
            for _ in range(80):  # bisection: monotone in lambda
                mid = 0.5 * (lo + hi)
                total = sum(min(wants[g.id], mid * weights[g.id]) for g in active)
                if total < remaining:
                    lo = mid
                else:
                    hi = mid
            lam = 0.5 * (lo + hi)
            for g in active:
                served[g.id] += min(wants[g.id], lam * weights[g.id])
        return served

    def update_debt(self, demands, served):
        ratios = {g.id: (served[g.id] / demands[g.id] if demands[g.id] > 0 else 1.0)
                  for g in self.groups}
        mean = sum(ratios.values()) / len(ratios)
        for g in self.groups:
            self.debt[g.id] = 0.92 * self.debt[g.id] + (mean - ratios[g.id])


    def _mpc_choose(self, forecast, critical):
        """MUNAWABA energy layer: candidate diesel levels scored by 24h rollout
        in litre-equivalents (fuel + unmet penalty + critical penalty - stored
        energy value). Pacing raises the unmet penalty threshold for burning
        fuel early: when behind pace, only critical/lifeline deficits justify
        diesel unless the rollout shows later critical risk."""
        a = self.a
        crit_kw = sum(critical.values())
        candidates = [0.0, 0.4, 0.55, 0.7, 0.85, 1.0]
        if self.diesel_on and self.diesel_run_h < 2:
            candidates = [c for c in candidates if c >= 0.4]
        if not self.diesel_on and self.diesel_off_h < 1:
            candidates = [0.0]
        unmet_penalty = 0.62 if self.pace >= 0.8 else 0.34  # L-equivalent per kWh
        best, best_cost = 0.0, None
        for frac in candidates:
            soc, fuel, cost = self.soc, self.fuel, 0.0
            on = frac > 0
            if on and not self.diesel_on: cost += 2.5  # start wear, litre-equiv
            for t, (dem, pvf, gridf) in enumerate(forecast):
                dkw = a.diesel_kw * frac if t == 0 else None
                if t > 0:
                    # rollout policy: diesel covers deficit beyond battery at efficient point
                    batt = min(a.battery_kw, max(0.0, soc - a.soc_min) * a.battery_kwh * a.discharge_eff)
                    need = dem - pvf - gridf - batt
                    dkw = a.diesel_kw * a.diesel_efficient_frac if need > a.diesel_kw * 0.3 else 0.0
                litres = diesel_litres_per_hour(dkw, a.diesel_kw)
                if litres > fuel:
                    dkw *= fuel / litres if litres else 0; litres = fuel
                fuel -= litres; cost += litres
                supply = pvf + gridf + dkw
                if supply > dem:
                    charge = max(0.0, min(a.battery_kw, supply - dem,
                                          (a.soc_max - soc) * a.battery_kwh / a.charge_eff))
                    soc += charge * a.charge_eff / a.battery_kwh; supply -= charge
                elif supply < dem:
                    batt = min(a.battery_kw, max(0.0, soc - a.soc_min) * a.battery_kwh * a.discharge_eff)
                    dis = min(batt, dem - supply)
                    soc -= dis / a.discharge_eff / a.battery_kwh; supply += dis
                unmet = max(0.0, dem - supply)
                cost += unmet_penalty * unmet
                cost += 4.0 * max(0.0, crit_kw - supply)  # critical risk dominates
            cost -= soc * a.battery_kwh * 0.30  # stored energy terminal value
            if best_cost is None or cost < best_cost:
                best, best_cost = frac, cost
        return a.diesel_kw * best

    # ---------- one hour ----------
    def step(self, hour_idx, ghi, temp, grid_available_kw, forecast_deficit_24h, forecast=None):
        a = self.a
        if self.fuel_budget_period:
            time_frac = max(0.02, 1 - self.hour_in_period / 720)
            fuel_frac = self.fuel / self.fuel_budget_period
            self.pace = fuel_frac / time_frac
            # burn faster than calendar -> ration non-critical, protect critical+evening
            self.scarcity_cap = 1.0 if self.pace >= 0.95 else max(0.35, 0.35 + 0.65 * self.pace)
        self.hour_in_period += 1
        demands = {g.id: demand_kw(g, hour_idx, temp) + g.critical_kw for g in self.groups}
        critical = {g.id: g.critical_kw for g in self.groups}
        total_demand = sum(demands.values())
        pv = pv_kw(ghi, a.pv_kwp, a.pv_derate, temp)
        grid = min(grid_available_kw, a.grid_kw)
        batt_avail_kw = min(a.battery_kw,
                            max(0.0, (self.soc - a.soc_min)) * a.battery_kwh * a.discharge_eff)
        deficit = total_demand - pv - grid
        diesel_kw = 0.0
        strat = self.strategy
        if strat == "load_following":
            diesel_kw = max(0.0, deficit - batt_avail_kw)
        elif strat == "cycle_charging":
            want_charge = self.soc < 0.80
            diesel_kw = a.diesel_kw * 0.9 if (deficit > batt_avail_kw or
                        (want_charge and deficit > 0)) else 0.0
        else:
            look = forecast_deficit_24h if strat != "munawaba_no_lookahead" else max(0.0, deficit)
            need = deficit - batt_avail_kw
            if strat == "munawaba_no_mpc":
                diesel_kw = max(0.0, need)
            elif forecast:
                diesel_kw = self._mpc_choose(forecast, critical)
            else:
                efficient = a.diesel_kw * a.diesel_efficient_frac
                diesel_kw = efficient if need > efficient * 0.55 else 0.0
        diesel_kw = min(diesel_kw, a.diesel_kw)
        litres = diesel_litres_per_hour(diesel_kw, a.diesel_kw)
        if litres > self.fuel:  # fuel exhausted: scale down honestly
            diesel_kw *= self.fuel / litres if litres else 0; litres = self.fuel
        self.fuel -= litres
        if diesel_kw > 0 and not self.diesel_on: self.starts += 1
        self.diesel_on = diesel_kw > 0
        self.diesel_run_h = self.diesel_run_h + 1 if self.diesel_on else 0
        self.diesel_off_h = 0 if self.diesel_on else self.diesel_off_h + 1

        supply = pv + grid + diesel_kw
        # battery: charge from surplus, discharge into deficit
        batt_flow = 0.0
        if supply > total_demand:
            charge = min(a.battery_kw, supply - total_demand,
                         (a.soc_max - self.soc) * a.battery_kwh / a.charge_eff)
            charge = max(0.0, charge)
            self.soc += charge * a.charge_eff / a.battery_kwh
            batt_flow = -charge; supply -= charge
        elif supply < total_demand:
            discharge = min(batt_avail_kw, total_demand - supply)
            self.soc -= discharge / a.discharge_eff / a.battery_kwh
            batt_flow = discharge; supply += discharge
        self.soc = min(a.soc_max, max(a.soc_min - 0.05, self.soc))
        self.throughput += abs(batt_flow)
        served = self.allocate(min(supply, total_demand), demands, critical)
        if strat.startswith("munawaba"):
            self.update_debt(demands, served)
        crit_unmet = sum(max(0.0, critical[g.id] - served[g.id]) for g in self.groups)
        return HourResult(served, {g.id: demands[g.id]-served[g.id] for g in self.groups},
                          diesel_kw, litres, self.soc, pv, grid, crit_unmet), demands

def simulate(groups, assets, tariff, ghi, temp, grid_kw_series, strategy="munawaba",
             forecast_ghi=None, fuel_refill_monthly=None) -> SimResult:
    """Hourly digital twin over real irradiance/temperature series."""
    d = Dispatcher(groups, assets, tariff, strategy)
    if fuel_refill_monthly: d.fuel_budget_period = fuel_refill_monthly
    fg = forecast_ghi if forecast_ghi is not None else ghi
    tot = dict(litres=0.0, demand=0.0, served=0.0, crit_unmet=0.0, grid_kwh=0.0)
    served_g = {g.id: 0.0 for g in groups}; demand_g = {g.id: 0.0 for g in groups}
    dem_series = [sum(demand_kw(g, j, temp[j]) + g.critical_kw for g in groups)
                  for j in range(len(ghi))]
    pv_series = [pv_kw(fg[j], assets.pv_kwp, assets.pv_derate, temp[j]) for j in range(len(ghi))]
    for i in range(len(ghi)):
        if fuel_refill_monthly and i > 0 and i % 720 == 0:
            d.fuel = min(d.fuel + fuel_refill_monthly, fuel_refill_monthly * 1.5)
            d.hour_in_period = 0
        # 24h forecast net deficit (kWh) for block decisions
        look_def = sum(max(0.0, dem_series[j] - pv_series[j] - grid_kw_series[j])
                       for j in range(i, min(len(ghi), i + 24)))
        fc = [(dem_series[j], pv_series[j], grid_kw_series[j])
              for j in range(i, min(len(ghi), i + 24))]
        r, demands = d.step(i, ghi[i], temp[i], grid_kw_series[i], look_def,
                            forecast=fc[:1] if strategy=='munawaba_no_lookahead' else fc)
        tot["litres"] += r.litres; tot["crit_unmet"] += r.critical_unmet
        tot["grid_kwh"] += min(r.grid, sum(r.served.values()))
        for g in groups:
            demand_g[g.id] += demands[g.id]; served_g[g.id] += r.served[g.id]
            tot["demand"] += demands[g.id]; tot["served"] += r.served[g.id]
    ratios = [served_g[g.id]/demand_g[g.id] if demand_g[g.id] else 1 for g in groups]
    jain = (sum(ratios)**2) / (len(ratios) * sum(r*r for r in ratios)) if ratios else 1
    cost = tot["litres"]*tariff.diesel_price_per_litre + tot["grid_kwh"]*tariff.grid_price_per_kwh
    return SimResult(strategy, len(ghi), round(tot["litres"],1), d.starts, round(cost,2),
        round(tot["demand"],1), round(tot["served"],1),
        round(tot["demand"]-tot["served"],1), round(tot["crit_unmet"],2),
        round(min(ratios),4), round(jain,4), round(d.throughput,1),
        round(tot["litres"]*2.68,1),
        {g.id: round(served_g[g.id]/demand_g[g.id],4) for g in groups})

def grid_series(hours: int, hours_per_day: float = 4.0, seed: int = 7) -> list[float]:
    """State-grid windows: rotating blocks, some days none (documented model)."""
    import random
    rng = random.Random(seed); out = [0.0]*hours
    for day in range(hours // 24 + 1):
        if rng.random() < 0.18: continue
        start = rng.choice([0, 4, 8, 12, 16, 20])
        for h in range(int(hours_per_day)):
            idx = day*24 + (start + h) % 24
            if idx < hours: out[idx] = 80.0
    return out
