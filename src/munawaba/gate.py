"""CI dispatch-equity gate (0.6.0): fail a pipeline when a dispatch-config
change starves the worst feeder or raises critical unmet need.

Before 0.6.0 Munawaba had no gate subcommand and no GitHub Action, so
switching the strategy to greedy_rich_first, dropping the fairness-debt
term or cutting the fuel budget passed any pipeline silently — simulate
exits 0 for every valid config. On the shipped fixture (first 720 h of
real NASA POWER Sanaa 2024), greedy_rich_first keeps total unmet exactly
equal while worst-feeder service falls 80.0% -> 68.1%: a total-only check
cannot see who sits in darkness. `munawaba gate` simulates a baseline and
a candidate scenario on the same twin and compares unmet kWh, critical
unmet kWh, worst-feeder service and diesel litres.

This is a policy gate over twin simulation, not realised field service:
thresholds are the operator's choice, and passing does not prove field
performance. Scenarios are parsed strictly; anything uninterpretable is
refused by name (CLI exit 3).
"""
from __future__ import annotations

import math

from .dispatch import (STRATEGIES, InputContractError, simulate,
                       MAX_HORIZON_HOURS)
from .domain import Assets, Tariff, default_groups


class GateRefusal(ValueError):
    """Scenario refused by name (CLI exit 3)."""


_KEYS = {"strategy", "fuel_litres", "start_hour", "ghi", "temp", "grid_kw"}


def _num(value, name, lo, hi):
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value) or not lo <= value <= hi:
        raise GateRefusal(f"{name} must be a number in [{lo}, {hi}], "
                          f"got {value!r}")
    return float(value)


def _series(body, key, label, lo, hi):
    raw = body.get(key)
    if not isinstance(raw, list) or not raw:
        raise GateRefusal(f"{label}.{key} must be a non-empty list")
    if len(raw) > MAX_HORIZON_HOURS:  # resource envelope (0.9.0)
        raise GateRefusal(
            f"{label}.{key} has {len(raw)} hours, above the "
            f"resource-envelope cap MAX_HORIZON_HOURS="
            f"{MAX_HORIZON_HOURS}; split the scenario into windows")
    return [_num(v, f"{label}.{key}[{i}]", lo, hi) for i, v in enumerate(raw)]


def parse_scenario(body, label="scenario"):
    if not isinstance(body, dict):
        raise GateRefusal(f"{label} must be a JSON object")
    unknown = set(body) - _KEYS
    if unknown:
        raise GateRefusal(f"{label}: unknown keys {sorted(unknown)}")
    strategy = body.get("strategy", "munawaba")
    if strategy not in STRATEGIES:
        raise GateRefusal(f"{label}.strategy {strategy!r} not in {STRATEGIES}")
    fuel = _num(body.get("fuel_litres", 2800), f"{label}.fuel_litres", 0, 1e9)
    start_hour = body.get("start_hour", 0)
    if isinstance(start_hour, bool) or not isinstance(start_hour, int) \
            or not 0 <= start_hour <= 23:
        raise GateRefusal(f"{label}.start_hour must be an int in [0, 23], "
                          f"got {start_hour!r}")
    ghi = _series(body, "ghi", label, 0, 2000)
    temp = _series(body, "temp", label, -60, 60)
    grid = _series(body, "grid_kw", label, 0, 1e6)
    if not (len(ghi) == len(temp) == len(grid)):
        raise GateRefusal(f"{label}: ghi/temp/grid_kw lengths differ "
                          f"({len(ghi)}/{len(temp)}/{len(grid)})")
    return strategy, fuel, start_hour, ghi, temp, grid


def scenario_metrics(body, label="scenario") -> dict:
    strategy, fuel, start_hour, ghi, temp, grid = parse_scenario(body, label)
    try:
        r = simulate(default_groups(), Assets(fuel_litres=fuel), Tariff(),
                     ghi, temp, grid, strategy,
                     fuel_refill_monthly=fuel or None, start_hour=start_hour)
    except InputContractError as e:
        raise GateRefusal(f"{label}: {e}") from e
    return {"strategy": strategy, "hours": r.hours,
            "unmet_kwh": round(r.unmet_kwh, 3),
            "critical_unmet_kwh": round(r.critical_unmet_kwh, 3),
            "worst_feeder_service": round(r.worst_group_service, 6),
            "jain_fairness": round(r.jain_fairness, 6),
            "diesel_litres": round(r.diesel_litres, 3)}


def _increase_pct(base, cand):
    if base == 0:
        return float("inf") if cand > 0 else 0.0
    return 100.0 * (cand - base) / base


def compare_scenarios(baseline, candidate, max_unmet_increase_pct=2.0,
                      max_critical_increase_pct=2.0,
                      max_worst_feeder_drop_pp=2.0,
                      max_fuel_increase_pct=5.0) -> dict:
    for name, v in (("max_unmet_increase_pct", max_unmet_increase_pct),
                    ("max_critical_increase_pct", max_critical_increase_pct),
                    ("max_worst_feeder_drop_pp", max_worst_feeder_drop_pp),
                    ("max_fuel_increase_pct", max_fuel_increase_pct)):
        _num(v, name, 0, 1e9)
    b = scenario_metrics(baseline, "baseline")
    c = scenario_metrics(candidate, "candidate")
    if b["hours"] != c["hours"]:
        raise GateRefusal(f"baseline/candidate hours differ "
                          f"({b['hours']} vs {c['hours']}); compare like with like")
    violations = []
    checks = [
        ("unmet_kwh", _increase_pct(b["unmet_kwh"], c["unmet_kwh"]),
         max_unmet_increase_pct, "%"),
        ("critical_unmet_kwh",
         _increase_pct(b["critical_unmet_kwh"], c["critical_unmet_kwh"]),
         max_critical_increase_pct, "%"),
        ("diesel_litres", _increase_pct(b["diesel_litres"], c["diesel_litres"]),
         max_fuel_increase_pct, "%"),
    ]
    for metric, delta, limit, unit in checks:
        if delta > limit:
            violations.append(
                f"{metric} increased {delta:.2f}{unit} "
                f"({b[metric]} -> {c[metric]}), limit {limit}{unit}")
    drop_pp = 100.0 * (b["worst_feeder_service"] - c["worst_feeder_service"])
    if drop_pp > max_worst_feeder_drop_pp:
        violations.append(
            f"worst_feeder_service dropped {drop_pp:.2f}pp "
            f"({b['worst_feeder_service']:.1%} -> "
            f"{c['worst_feeder_service']:.1%}), "
            f"limit {max_worst_feeder_drop_pp}pp")
    return {"passed": not violations, "violations": violations,
            "baseline": b, "candidate": c,
            "thresholds": {
                "max_unmet_increase_pct": max_unmet_increase_pct,
                "max_critical_increase_pct": max_critical_increase_pct,
                "max_worst_feeder_drop_pp": max_worst_feeder_drop_pp,
                "max_fuel_increase_pct": max_fuel_increase_pct}}
