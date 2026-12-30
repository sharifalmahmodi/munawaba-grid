"""munawaba CLI: init, seed, simulate, gate, bill, serve, worker, backup."""
from __future__ import annotations
import argparse, json, sys
from .domain import Assets, Tariff, default_groups
from .dispatch import (simulate, grid_series, STRATEGIES,
                       InputContractError, validate_strategies)
from .billing import monthly_bill, BillingContractError
from .report import arabic_sheet
from .store import Store, TelemetryContractError
from .worker import drain
from .server import serve
from .gate import GateRefusal, compare_scenarios

CITIES = {"sanaa": (15.37, 44.19), "aden": (12.78, 45.03), "taiz": (13.58, 44.02),
          "beirut": (33.89, 35.50), "baghdad": (33.31, 44.36), "gaza": (31.50, 34.47)}

def _load_series(path):
    d = json.load(open(path))["properties"]["parameter"]
    ghi = [max(0.0, v) for k, v in sorted(d["ALLSKY_SFC_SW_DWN"].items())]
    temp = [v for k, v in sorted(d["T2M"].items())]
    return ghi, temp

def main(argv=None):
    ap = argparse.ArgumentParser(prog="munawaba", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init"); p.add_argument("--db", default="munawaba.db")
    p.add_argument("--admin", default="admin"); p.add_argument("--password", required=True)
    p = sub.add_parser("seed"); p.add_argument("--db", default="munawaba.db")
    p.add_argument("--city", default="sanaa", choices=list(CITIES))
    p.add_argument("--data", help="NASA POWER hourly JSON to ingest as telemetry")
    p = sub.add_parser("simulate"); p.add_argument("--data", required=True)
    p.add_argument("--fuel-monthly", type=float, default=2800)
    p.add_argument("--strategies", default="munawaba,load_following,cycle_charging,greedy_rich_first")
    p.add_argument("--start-hour", type=int, default=0,
                   help="local hour of the first data row (default 0 = midnight)")
    p.add_argument("--sheet", action="store_true")
    p = sub.add_parser("gate", help="CI dispatch-equity gate: fail when a "
                       "candidate scenario starves the worst feeder or raises "
                       "critical unmet versus a baseline")
    p.add_argument("--baseline", required=True)
    p.add_argument("--candidate", required=True)
    p.add_argument("--max-unmet-increase-pct", type=float, default=2.0)
    p.add_argument("--max-critical-increase-pct", type=float, default=2.0)
    p.add_argument("--max-worst-feeder-drop-pp", type=float, default=2.0)
    p.add_argument("--max-fuel-increase-pct", type=float, default=5.0)
    p.add_argument("--format", choices=["text", "json"], default="text")
    p = sub.add_parser("bill"); p.add_argument("--amps", type=float, default=5)
    p.add_argument("--kwh", type=float, default=150)
    p = sub.add_parser("serve"); p.add_argument("--db", default="munawaba.db")
    p.add_argument("--host", default="127.0.0.1"); p.add_argument("--port", type=int, default=8765)
    p = sub.add_parser("worker"); p.add_argument("--db", default="munawaba.db")
    p = sub.add_parser("backup"); p.add_argument("--db", default="munawaba.db")
    p.add_argument("--dest", default="munawaba-backup.db")
    args = ap.parse_args(argv)

    if args.cmd == "init":
        store = Store(args.db)
        token = store.create_operator(args.admin, args.password, role="admin")
        print(json.dumps({"db": args.db, "admin": args.admin, "token": token,
                          "note": "store the token safely; it is shown once"}))
    elif args.cmd == "seed":
        store = Store(args.db); lat, lon = CITIES[args.city]
        sid = store.create_site(f"{args.city} neighborhood", args.city, lat, lon, {})
        for g in default_groups():
            store.add_feeder(sid, g.id, g.subscribers, g.ampere_tier, g.critical_kw, g.vulnerability)
        ingested = 0
        if args.data:
            ghi, temp = _load_series(args.data)
            try:
                grid = grid_series(len(ghi))
                ingested = store.ingest_telemetry(sid, [
                    {"ts": i, "ghi": ghi[i], "temp": temp[i], "grid_kw": grid[i]}
                    for i in range(len(ghi))])
            except (TelemetryContractError, InputContractError) as e:
                print(json.dumps({"error": str(e)})); sys.exit(3)
        print(json.dumps({"site_id": sid, "feeders": 6, "telemetry_rows": ingested}))
    elif args.cmd == "simulate":
        try:
            # Resource envelope (0.9.0): duplicate/unknown strategies
            # and over-cap horizons are refused by name (exit 3)
            # before any simulation runs.
            strategies = validate_strategies(
                [s.strip() for s in args.strategies.split(",") if s.strip()])
            ghi, temp = _load_series(args.data); grid = grid_series(len(ghi))
            groups = default_groups(); results = {}
            for s in strategies:
                r = simulate(groups, Assets(fuel_litres=args.fuel_monthly), Tariff(),
                             ghi, temp, grid, s, fuel_refill_monthly=args.fuel_monthly,
                             start_hour=args.start_hour)
                results[s] = r.as_dict()
                print(f"{s:22s} litres={r.diesel_litres:9.0f} unmet={r.unmet_kwh:9.0f} "
                      f"critical_unmet={r.critical_unmet_kwh:8.0f} worst_feeder={r.worst_group_service:.1%} "
                      f"jain={r.jain_fairness:.3f} starts={r.diesel_starts}")
            if args.sheet:
                r = simulate(groups, Assets(fuel_litres=args.fuel_monthly), Tariff(),
                             ghi, temp, grid, "munawaba", fuel_refill_monthly=args.fuel_monthly,
                             start_hour=args.start_hour)
                print("\n" + arabic_sheet(r, groups, Tariff()))
        except InputContractError as e:
            print(json.dumps({"error": str(e)})); sys.exit(3)
    elif args.cmd == "gate":
        try:
            baseline = json.load(open(args.baseline))
            candidate = json.load(open(args.candidate))
        except (OSError, ValueError) as e:
            print(json.dumps({"error": f"gate input refused: {e}"})); sys.exit(3)
        try:
            result = compare_scenarios(
                baseline, candidate,
                max_unmet_increase_pct=args.max_unmet_increase_pct,
                max_critical_increase_pct=args.max_critical_increase_pct,
                max_worst_feeder_drop_pp=args.max_worst_feeder_drop_pp,
                max_fuel_increase_pct=args.max_fuel_increase_pct)
        except GateRefusal as e:
            print(json.dumps({"error": f"gate refused: {e}"})); sys.exit(3)
        if args.format == "json":
            print(json.dumps(result, indent=1))
        else:
            b, c = result["baseline"], result["candidate"]
            print(f"baseline  {b['strategy']}: unmet={b['unmet_kwh']:.0f} "
                  f"critical={b['critical_unmet_kwh']:.0f} "
                  f"worst_feeder={b['worst_feeder_service']:.1%} "
                  f"litres={b['diesel_litres']:.0f}")
            print(f"candidate {c['strategy']}: unmet={c['unmet_kwh']:.0f} "
                  f"critical={c['critical_unmet_kwh']:.0f} "
                  f"worst_feeder={c['worst_feeder_service']:.1%} "
                  f"litres={c['diesel_litres']:.0f}")
            for v in result["violations"]:
                print(f"VIOLATION: {v}")
            print("GATE PASS" if result["passed"] else "GATE FAIL")
        sys.exit(0 if result["passed"] else 1)
    elif args.cmd == "bill":
        try:
            print(json.dumps(monthly_bill(args.amps, args.kwh, Tariff()), indent=1))
        except BillingContractError as e:
            print(json.dumps({"error": str(e)})); sys.exit(3)
    elif args.cmd == "serve":
        print(f"Munawaba console on http://{args.host}:{args.port} (Arabic RTL)")
        serve(Store(args.db), args.host, args.port)
    elif args.cmd == "worker":
        print(json.dumps({"processed": drain(Store(args.db))}, default=str)[:2000])
    elif args.cmd == "backup":
        print(json.dumps({"backup": Store(args.db).backup(args.dest)}))

if __name__ == "__main__":
    main()
