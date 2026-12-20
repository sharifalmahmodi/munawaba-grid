"""Full benchmark: 6 cities x 2024 real NASA POWER hours, all strategies,
forecast comparison, fuel/grid robustness. Writes docs/evaluation.json."""
import json, os, random, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from munawaba.domain import Assets, Tariff, default_groups
from munawaba.dispatch import simulate, grid_series, STRATEGIES
from munawaba.solar import forecast_next_day, persistence_next_day, profile_next_day

DATA = sys.argv[1] if len(sys.argv) > 1 else "data"
CITIES = ["sanaa", "aden", "taiz", "beirut", "baghdad", "gaza"]

def load(city, year):
    d = json.load(open(os.path.join(DATA, f"{city}-{year}.json")))["properties"]["parameter"]
    return ([max(0.0, v) for k, v in sorted(d["ALLSKY_SFC_SW_DWN"].items())],
            [v for k, v in sorted(d["T2M"].items())])

def main():
    out = {"cities": {}, "forecast_mae_wm2": {}, "robustness": {}}
    totals = {}
    for city in CITIES:
        ghi, temp = load(city, 2024); grid = grid_series(len(ghi))
        out["cities"][city] = {}
        for s in STRATEGIES:
            r = simulate(default_groups(), Assets(fuel_litres=2800), Tariff(),
                         ghi, temp, grid, s, fuel_refill_monthly=2800)
            out["cities"][city][s] = r.as_dict()
            t = totals.setdefault(s, {"litres": 0, "unmet": 0, "critical": 0, "worst": []})
            t["litres"] += r.diesel_litres; t["unmet"] += r.unmet_kwh
            t["critical"] += r.critical_unmet_kwh; t["worst"].append(r.worst_group_service)
        print(city, "munawaba unmet", out["cities"][city]["munawaba"]["unmet_kwh"],
              "LF", out["cities"][city]["load_following"]["unmet_kwh"], flush=True)
    out["totals_6_cities"] = {s: {"litres": round(t["litres"]), "unmet_kwh": round(t["unmet"]),
        "critical_unmet_kwh": round(t["critical"]),
        "mean_worst_feeder": round(sum(t["worst"]) / len(t["worst"]), 4)}
        for s, t in totals.items()}
    # forecast: train-free methods, every day of 2024, history from 2023
    for city in CITIES:
        g23, _ = load(city, 2023); g24, _ = load(city, 2024)
        ghi = g23 + g24; errs = {"blend": [], "persistence": [], "profile7": []}
        for day in range(365, 365 + 363):
            hist, actual = ghi[:day * 24], ghi[day * 24:(day + 1) * 24]
            for k, f in [("blend", forecast_next_day(hist)),
                         ("persistence", persistence_next_day(hist)),
                         ("profile7", profile_next_day(hist))]:
                errs[k].append(sum(abs(a - b) for a, b in zip(f, actual)) / 24)
        out["forecast_mae_wm2"][city] = {k: round(sum(v) / len(v), 1) for k, v in errs.items()}
    # robustness on Sanaa: fuel regimes, grid hours, noisy forecast
    ghi, temp = load("sanaa", 2024)
    for fuel in (1800, 2800, 3800):
        r = simulate(default_groups(), Assets(fuel_litres=fuel), Tariff(), ghi, temp,
                     grid_series(len(ghi)), "munawaba", fuel_refill_monthly=fuel)
        out["robustness"][f"fuel_{fuel}"] = {"unmet": r.unmet_kwh, "critical": r.critical_unmet_kwh,
                                             "worst": r.worst_group_service}
    for gh in (0, 4, 8):
        r = simulate(default_groups(), Assets(fuel_litres=2800), Tariff(), ghi, temp,
                     grid_series(len(ghi), hours_per_day=gh), "munawaba", fuel_refill_monthly=2800)
        out["robustness"][f"grid_{gh}h"] = {"unmet": r.unmet_kwh, "critical": r.critical_unmet_kwh}
    rng = random.Random(3)
    noisy = [max(0.0, g * rng.uniform(0.55, 1.45)) for g in ghi]
    r = simulate(default_groups(), Assets(fuel_litres=2800), Tariff(), ghi, temp,
                 grid_series(len(ghi)), "munawaba", forecast_ghi=noisy, fuel_refill_monthly=2800)
    out["robustness"]["noisy_forecast_pm45pct"] = {"unmet": r.unmet_kwh, "critical": r.critical_unmet_kwh}
    dest = os.path.join(os.path.dirname(__file__), "..", "docs", "evaluation.json")
    json.dump(out, open(dest, "w"), indent=1)
    print(json.dumps(out["totals_6_cities"], indent=1))
    print(json.dumps(out["forecast_mae_wm2"], indent=1))
    print(json.dumps(out["robustness"], indent=1))

if __name__ == "__main__":
    main()
