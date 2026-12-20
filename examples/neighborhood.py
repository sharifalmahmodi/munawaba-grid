"""One neighborhood, one real year of Sanaa sun: who gets power, who is cut."""
import json, sys
sys.path.insert(0, "src")
from munawaba.domain import Assets, Tariff, default_groups
from munawaba.dispatch import simulate, grid_series
from munawaba.report import arabic_sheet

path = sys.argv[1] if len(sys.argv) > 1 else "data/sanaa-2024.json"
d = json.load(open(path))["properties"]["parameter"]
ghi = [max(0.0, v) for k, v in sorted(d["ALLSKY_SFC_SW_DWN"].items())]
temp = [v for k, v in sorted(d["T2M"].items())]
grid = grid_series(len(ghi)); groups = default_groups()
for s in ("munawaba", "load_following", "greedy_rich_first"):
    r = simulate(groups, Assets(fuel_litres=2800), Tariff(), ghi, temp, grid, s,
                 fuel_refill_monthly=2800)
    print(f"{s:18s} unmet={r.unmet_kwh:8.0f} kWh  critical_unmet={r.critical_unmet_kwh:7.0f}  "
          f"worst_feeder={r.worst_group_service:.1%}  litres={r.diesel_litres:.0f}")
r = simulate(groups, Assets(fuel_litres=2800), Tariff(), ghi, temp, grid,
             "munawaba", fuel_refill_monthly=2800)
print("\n" + arabic_sheet(r, groups, Tariff()))
