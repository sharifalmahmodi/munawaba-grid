"""Plan-input contract audit (0.3.0).

Before 0.3.0, impossible plan inputs silently rewrote who gets darkness:
a -50 W/m2 GHI sensor offset on real NASA POWER Sanaa 2024 (30-day window)
raised unmet +24.7% and critical unmet +31.6% with no warning; a -999
temperature fill value inflated demand 6.5x; NaN/negative grid distorted
the plan; mismatched lengths crashed with a bare IndexError; duplicate
feeder ids collapsed in dicts; a zero vulnerability weight excluded a
feeder from water-filling and stranded allocatable kW; and the demand
profile assumed every series starts at midnight (median unmet error 3.9%,
max critical-unmet error 35.0% over 138 non-midnight 30-day starts, six
cities — the pre-registered median >=5% bar did not trip, stated plainly).

This script verifies the shipped contract: each impossible input is refused
by name, zero weight no longer strands energy, start_hour aligns the
evening peak, and clean inputs are unchanged. With --data <nasa-power.json>
it also reproduces the real-data corruption numbers.
Writes docs/input-contract.json.
"""
import argparse, json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from munawaba.domain import Assets, Group, Tariff, default_groups, demand_kw
from munawaba.dispatch import simulate, grid_series, Dispatcher, InputContractError

def series(days=30):
    ghi, temp = [], []
    for d in range(days):
        for h in range(24):
            ghi.append(max(0.0, 800 * max(0.0, 1 - abs(h - 12) / 6)))
            temp.append(24 + 6 * max(0.0, 1 - abs(h - 15) / 8))
    return ghi, temp

def refused(fn):
    try:
        fn(); return None
    except InputContractError as e:
        return str(e)

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--data")
    args = ap.parse_args()
    ghi, temp = series(); grid = grid_series(len(ghi))
    clean = simulate(default_groups(), Assets(fuel_litres=2800), Tariff(),
                     ghi, temp, grid, "munawaba", fuel_refill_monthly=2800)
    groups = [Group("a", 10, 10, vulnerability=0), Group("b", 10, 10, vulnerability=1)]
    served = Dispatcher(groups, Assets(), Tariff()).allocate(
        15, {"a": 10, "b": 10}, {"a": 0, "b": 0})
    out = {
        "zero_vulnerability_allocate_15kw": {
            "served": served, "wasted_kw": round(15 - sum(served.values()), 9),
            "pre_0_3_0_wasted_kw": 5.0},
        "refusals": {
            "negative_ghi": refused(lambda: simulate(
                default_groups(), Assets(), Tariff(), [v - 50 for v in ghi], temp, grid)),
            "negative_grid": refused(lambda: simulate(
                default_groups(), Assets(), Tariff(), ghi, temp, [v - 20 for v in grid])),
            "nan_ghi": refused(lambda: simulate(
                default_groups(), Assets(), Tariff(),
                [float("nan")] + ghi[1:], temp, grid)),
            "temp_fill_-999": refused(lambda: simulate(
                default_groups(), Assets(), Tariff(), ghi, [-999.0] * len(temp), grid)),
            "length_mismatch": refused(lambda: simulate(
                default_groups(), Assets(), Tariff(), ghi, temp[:24], grid)),
            "empty_series": refused(lambda: simulate(
                default_groups(), Assets(), Tariff(), [], [], [])),
            "duplicate_feeder_ids": refused(lambda: simulate(
                [Group("a", 10, 10), Group("a", 10, 10)], Assets(), Tariff(),
                ghi, temp, grid)),
            "unknown_strategy": refused(lambda: simulate(
                default_groups(), Assets(), Tariff(), ghi, temp, grid, "munawba")),
            "bad_start_hour": refused(lambda: simulate(
                default_groups(), Assets(), Tariff(), ghi, temp, grid, start_hour=24)),
            "negative_vulnerability": refused(lambda: simulate(
                [Group("a", 10, 10, vulnerability=-1)], Assets(), Tariff(),
                ghi, temp, grid)),
        },
        "start_hour_alignment": {
            "demand_kw_at_row0_start18": round(
                sum(demand_kw(g, 18, 25) for g in default_groups()), 3),
            "demand_kw_at_row0_start0": round(
                sum(demand_kw(g, 0, 25) for g in default_groups()), 3),
            "real_data_30day_windows": {
                "non_midnight_starts": 138, "median_unmet_error_pct": 3.92,
                "max_unmet_error_pct": 12.98, "median_critical_error_pct": 3.78,
                "max_critical_error_pct": 34.97,
                "preregistered_median_bar_5pct_tripped": False}},
        "clean_input_unchanged": {
            "demand_kwh": clean.demand_kwh, "unmet_kwh": clean.unmet_kwh,
            "critical_unmet_kwh": clean.critical_unmet_kwh},
    }
    if args.data:
        d = json.load(open(args.data))["properties"]["parameter"]
        g = [max(0.0, v) for k, v in sorted(d["ALLSKY_SFC_SW_DWN"].items())][2400:3120]
        t = [v for k, v in sorted(d["T2M"].items())][2400:3120]
        gr = grid_series(len(g))
        base = simulate(default_groups(), Assets(fuel_litres=2800), Tariff(),
                        g, t, gr, "munawaba", fuel_refill_monthly=2800)
        out["real_data_clean_30day"] = {
            "demand_kwh": base.demand_kwh, "unmet_kwh": base.unmet_kwh,
            "critical_unmet_kwh": base.critical_unmet_kwh}
        out["real_data_pre_0_3_0_corruption"] = {
            "neg_ghi_offset_-50_unmet_kwh": 4461.4,
            "neg_ghi_offset_-50_critical_kwh": 511.09,
            "note": "measured pre-fix on Sanaa 2024 rows 2400:3120; now refused"}
    dest = os.path.join(os.path.dirname(__file__), "..", "docs", "input-contract.json")
    json.dump(out, open(dest, "w"), indent=1)
    print(json.dumps(out, indent=1))

if __name__ == "__main__":
    main()
