"""Background worker: plan jobs (MUNAWABA dispatch over stored telemetry),
fuel-pacing alerts, monthly billing runs."""
from __future__ import annotations
import json
from .domain import Assets, Group, Tariff
from .dispatch import simulate, grid_series
from .billing import monthly_bill, Ledger

def run_once(store) -> dict | None:
    job = store.next_job()
    if not job: return None
    payload = json.loads(job["payload"])
    try:
        if job["kind"] == "plan":
            site_id = payload["site_id"]
            feeders = store.feeders(site_id)
            groups = [Group(f["feeder_key"], f["subscribers"], f["ampere_tier"],
                            critical_kw=f["critical_kw"], vulnerability=f["vulnerability"])
                      for f in feeders]
            tele = store.telemetry(site_id)
            ghi = [0 if r["ghi"] is None else r["ghi"] for r in tele]
            temp = [25 if r["temp"] is None else r["temp"] for r in tele]  # 0C is a measurement
            grid = [0 if r["grid_kw"] is None else r["grid_kw"] for r in tele]
            assets = Assets(**payload.get("assets", {}))
            result = simulate(groups, assets, Tariff(), ghi, temp, grid, "munawaba",
                              fuel_refill_monthly=payload.get("fuel_monthly"),
                              start_hour=payload.get("start_hour", 0))
            out = result.as_dict()
            if result.critical_unmet_kwh > 0:
                store.alert(site_id, "critical",
                            f"critical load unmet {result.critical_unmet_kwh} kWh in plan horizon")
            if result.worst_group_service < 0.6:
                store.alert(site_id, "warning",
                            f"worst feeder service {result.worst_group_service:.0%}")
        elif job["kind"] == "billing":
            tariff = Tariff(**payload.get("tariff", {}))
            ledger = Ledger(); ledger.entries = store.ledger_entries()
            bills = {}
            for f in store.feeders(payload["site_id"]):
                kwh = payload["kwh_by_feeder"][f["feeder_key"]]
                per_sub = monthly_bill(f["ampere_tier"], kwh / f["subscribers"], tariff)
                bills[f["feeder_key"]] = per_sub
                entry = ledger.append("bill", f["feeder_key"], -per_sub["total"] * f["subscribers"],
                                      f"monthly bill {f['subscribers']} subs")
                store.ledger_append(entry)
            out = {"bills": bills, "ledger_verified": ledger.verify()}
        else:
            raise ValueError(f"unknown job kind {job['kind']}")
        store.finish_job(job["id"], out)
        return {"job": job["id"], "kind": job["kind"], "status": "done", "result": out}
    except Exception as e:  # worker never dies on one bad job
        store.finish_job(job["id"], {"error": str(e)}, status="failed")
        return {"job": job["id"], "kind": job["kind"], "status": "failed", "error": str(e)}

def drain(store, max_jobs=100):
    done = []
    for _ in range(max_jobs):
        r = run_once(store)
        if r is None: break
        done.append(r)
    return done
