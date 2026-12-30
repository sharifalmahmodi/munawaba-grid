"""MUNAWABA dispatch + baselines + hourly digital-twin simulator.

MUNAWABA (Metered Unmet-need Neighborhood Allocation With Ampere Budgets
and Audit), designed by Sharif AL-MAHMODI for informal ampere-subscription
microgrids: scarce energy is allocated by contracted ampere entitlement,
corrected by a fairness-debt ledger that remembers which feeder was cut,
while diesel runs only in efficient blocks and critical loads are absolute.
"""
from __future__ import annotations
from dataclasses import dataclass, field
import math
from .domain import Assets, Group, Tariff, demand_kw, diesel_litres_per_hour
from .solar import pv_kw

STRATEGIES = ("munawaba", "load_following", "cycle_charging",
              "greedy_rich_first", "proportional_static",
              "munawaba_no_debt", "munawaba_no_mpc", "munawaba_no_lookahead")

class InputContractError(ValueError):
    """A plan input is impossible or ambiguous; refused by name (0.3.0)
    instead of silently distorting who gets darkness."""

# Resource envelope (0.9.0): named caps refused BEFORE allocation or
# simulation work. On 0.8.0 one small request could amplify without
# bound: 20 duplicate entries in the API strategies list re-ran the
# same 720 h simulation 20 times (5.25 s vs 0.30 s, identical reply),
# ~827k horizon hours fit inside the 5 MB API body cap (~0.45 ms of
# MPC dispatch per hour), and grid_series(10**7) allocated a 10M list
# from one integer. Caps are generous for a neighborhood twin — three
# years hourly, 256 feeders, a million feeder-hours of work — and
# anything beyond them is refused by name and must be split into
# windows/sites (declared loss, see CHANGELOG 0.9.0).
MAX_HORIZON_HOURS = 26_280      # 3 years hourly
MAX_GROUPS = 256                # feeders per simulated site
MAX_GROUP_HOURS = 1_000_000     # feeder-hours of dispatch work per plan
MAX_STRATEGIES = len(STRATEGIES)

def validate_strategies(strategies):
    """A strategies list for one request: 1..MAX_STRATEGIES distinct
    known strategies. Duplicates are refused by name (0.9.0) instead
    of silently re-running the same simulation per duplicate entry."""
    if not isinstance(strategies, (list, tuple)) or not strategies:
        raise InputContractError(
            f"strategies must be a non-empty list of strategy names, "
            f"got {strategies!r}")
    if len(strategies) > MAX_STRATEGIES:
        raise InputContractError(
            f"strategies has {len(strategies)} entries, above the "
            f"resource-envelope cap MAX_STRATEGIES={MAX_STRATEGIES}; "
            f"refusing before any simulation runs")
    unknown = [s for s in strategies if s not in STRATEGIES]
    if unknown:
        raise InputContractError(
            f"unknown strategies {unknown!r}; expected entries from {STRATEGIES}")
    if len(set(strategies)) != len(strategies):
        raise InputContractError(
            f"strategies contains duplicates {list(strategies)!r}; each "
            f"strategy runs once per request — remove the duplicates")
    return list(strategies)

def _finite(name, value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value):
        raise InputContractError(f"{name} must be a finite number, got {value!r}")
    return float(value)

def _validate_series(name, series, lo, hi=None):
    out = []
    for i, v in enumerate(series):
        v = _finite(f"{name}[{i}]", v)
        if v < lo or (hi is not None and v > hi):
            raise InputContractError(
                f"{name}[{i}]={v} outside physical range [{lo}, {hi}]")
        out.append(v)
    return out

def validate_plan_inputs(groups, assets, ghi, temp, grid_kw_series,
                         strategy, forecast_ghi, start_hour,
                         fuel_refill_monthly=None):
    """0.3.0 plan-input contract. Before it, a -50 W/m2 sensor offset on
    real Sanaa data raised unmet +24.7% and critical unmet +31.6% with no
    warning, a -999 temperature fill value inflated demand 6.5x, NaN and
    negative grid silently rewrote the plan, mismatched lengths crashed
    with a bare IndexError, and duplicate feeder ids collapsed in dicts.
    0.9.0 adds the resource envelope: horizon/feeder/work caps are
    checked from lengths alone, before any series is copied or any
    hour is simulated."""
    if strategy not in STRATEGIES:
        raise InputContractError(f"unknown strategy {strategy!r}; expected one of {STRATEGIES}")
    if isinstance(start_hour, bool) or not isinstance(start_hour, int) \
            or not 0 <= start_hour <= 23:
        raise InputContractError(
            f"start_hour must be an integer in [0, 23], got {start_hour!r}")
    if fuel_refill_monthly is not None \
            and _finite("fuel_refill_monthly", fuel_refill_monthly) < 0:
        raise InputContractError(
            f"fuel_refill_monthly must be >= 0, got {fuel_refill_monthly!r}")
    for name, series in (("ghi", ghi), ("temp", temp),
                         ("grid_kw_series", grid_kw_series)):
        if not isinstance(series, (list, tuple)):
            raise InputContractError(
                f"{name} must be a list of hourly numbers, "
                f"got {type(series).__name__}")
    if forecast_ghi is not None \
            and not isinstance(forecast_ghi, (list, tuple)):
        raise InputContractError(
            f"forecast_ghi must be a list of hourly numbers, "
            f"got {type(forecast_ghi).__name__}")
    n = len(ghi)
    if n == 0:
        raise InputContractError("ghi/temp/grid series must not be empty")
    if n > MAX_HORIZON_HOURS:
        raise InputContractError(
            f"horizon {n} hours exceeds the resource-envelope cap "
            f"MAX_HORIZON_HOURS={MAX_HORIZON_HOURS} (3 years hourly); "
            f"split the plan into windows")
    if not isinstance(groups, (list, tuple)) or not groups:
        raise InputContractError(
            f"groups must be a non-empty list of feeders, "
            f"got {type(groups).__name__}")
    if len(groups) > MAX_GROUPS:
        raise InputContractError(
            f"groups has {len(groups)} feeders, above the "
            f"resource-envelope cap MAX_GROUPS={MAX_GROUPS}; "
            f"split the site or aggregate feeders")
    if n * len(groups) > MAX_GROUP_HOURS:
        raise InputContractError(
            f"plan work {n} hours x {len(groups)} feeders = "
            f"{n * len(groups)} feeder-hours exceeds the "
            f"resource-envelope cap MAX_GROUP_HOURS={MAX_GROUP_HOURS}; "
            f"shorten the horizon or split the site")
    ids = [g.id for g in groups]
    if len(set(ids)) != len(ids):
        raise InputContractError(f"duplicate feeder ids: {sorted(ids)}")
    for g in groups:
        for name in ("subscribers", "ampere_tier", "critical_kw", "vulnerability"):
            v = _finite(f"group {g.id}.{name}", getattr(g, name))
            if v < 0:
                raise InputContractError(f"group {g.id}.{name} must be >= 0, got {v}")
    for name in ("pv_kwp", "battery_kw", "diesel_kw", "fuel_litres", "grid_kw"):
        if _finite(f"assets.{name}", getattr(assets, name)) < 0:
            raise InputContractError(f"assets.{name} must be >= 0")
    if _finite("assets.battery_kwh", assets.battery_kwh) <= 0:
        raise InputContractError("assets.battery_kwh must be > 0")
    for name in ("charge_eff", "discharge_eff"):
        if not 0 < _finite(f"assets.{name}", getattr(assets, name)) <= 1:
            raise InputContractError(f"assets.{name} must be in (0, 1]")
    if not 0 <= assets.soc_min < assets.soc_max <= 1:
        raise InputContractError("assets soc_min/soc_max must satisfy 0 <= min < max <= 1")
    for name, series in (("temp", temp), ("grid_kw_series", grid_kw_series)):
        if len(series) != n:
            raise InputContractError(
                f"series length mismatch: ghi has {n} hours, {name} has {len(series)}")
    ghi = _validate_series("ghi", ghi, 0.0, 2000.0)
    temp = _validate_series("temp", temp, -60.0, 60.0)
    grid_kw_series = _validate_series("grid_kw_series", grid_kw_series, 0.0)
    if forecast_ghi is not None:
        if len(forecast_ghi) != n:
            raise InputContractError(
                f"series length mismatch: ghi has {n} hours, forecast_ghi has {len(forecast_ghi)}")
        forecast_ghi = _validate_series("forecast_ghi", forecast_ghi, 0.0, 2000.0)
    return ghi, temp, grid_kw_series, forecast_ghi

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
            if g.vulnerability < 0:
                raise InputContractError(
                    f"group {g.id}.vulnerability must be >= 0, got {g.vulnerability}")
            # vulnerability 0 is a missing-value encoding, not "deserves
            # darkness": treat as neutral 1.0. Before 0.3.0 a zero weight
            # excluded the feeder from water-filling and left allocatable
            # kW unserved while it wanted energy (5 of 15 kW wasted in the
            # audit scenario). A zero-entitlement feeder that still wants
            # energy claims by its want, so energy is never stranded.
            w = g.entitlement_kw * (g.vulnerability or 1.0)
            if w == 0 and wants[g.id] > 0:
                w = wants[g.id]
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
             forecast_ghi=None, fuel_refill_monthly=None, start_hour=0) -> SimResult:
    """Hourly digital twin over real irradiance/temperature series.

    start_hour is the local hour of the first row (0.3.0). Before it the
    evening-peaking demand profile was indexed by row number, silently
    assuming every series starts at midnight: a plan starting at 18:00 put
    the demand peak at solar noon (30-day windows, six cities: median
    unmet error 3.9%, max critical-unmet error 35.0%). Default 0
    reproduces pre-0.3.0 results exactly."""
    ghi, temp, grid_kw_series, forecast_ghi = validate_plan_inputs(
        groups, assets, ghi, temp, grid_kw_series, strategy, forecast_ghi,
        start_hour, fuel_refill_monthly=fuel_refill_monthly)
    d = Dispatcher(groups, assets, tariff, strategy)
    if fuel_refill_monthly: d.fuel_budget_period = fuel_refill_monthly
    fg = forecast_ghi if forecast_ghi is not None else ghi
    tot = dict(litres=0.0, demand=0.0, served=0.0, crit_unmet=0.0, grid_kwh=0.0)
    served_g = {g.id: 0.0 for g in groups}; demand_g = {g.id: 0.0 for g in groups}
    dem_series = [sum(demand_kw(g, start_hour + j, temp[j]) + g.critical_kw for g in groups)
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
        r, demands = d.step(start_hour + i, ghi[i], temp[i], grid_kw_series[i], look_def,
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
    """State-grid windows: rotating blocks, some days none (documented model).

    Resource envelope (0.9.0): hours/hours_per_day are refused by name
    before the list is allocated or the day loop runs — on 0.8.0
    grid_series(10**7) built a 10M list (0.55 s, +76 MB RSS) from one
    integer, hours_per_day=2_000_000 looped 2M times to fill a 24 h
    series, and negative values silently returned empty/zero series."""
    if isinstance(hours, bool) or not isinstance(hours, int) \
            or not 0 <= hours <= MAX_HORIZON_HOURS:
        raise InputContractError(
            f"grid_series hours must be an integer in "
            f"[0, MAX_HORIZON_HOURS={MAX_HORIZON_HOURS}], got {hours!r}")
    if isinstance(hours_per_day, bool) \
            or not isinstance(hours_per_day, (int, float)) \
            or not math.isfinite(hours_per_day) \
            or not 0 <= hours_per_day <= 24:
        raise InputContractError(
            f"grid_series hours_per_day must be a number in [0, 24], "
            f"got {hours_per_day!r}")
    import random
    rng = random.Random(seed); out = [0.0]*hours
    for day in range(hours // 24 + 1):
        if rng.random() < 0.18: continue
        start = rng.choice([0, 4, 8, 12, 16, 20])
        for h in range(int(hours_per_day)):
            idx = day*24 + (start + h) % 24
            if idx < hours: out[idx] = 80.0
    return out
