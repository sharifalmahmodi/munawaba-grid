"""Background worker: plan jobs (MUNAWABA dispatch over stored telemetry),
fuel-pacing alerts, monthly billing runs."""
from __future__ import annotations
import json, re
from .domain import Assets, Group, Tariff
from .dispatch import simulate, grid_series
from .billing import monthly_bill, Ledger, BillingContractError, validate_tariff
from .store import TelemetryContractError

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
            _require_consecutive_hourly(site_id, tele)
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
            out = _run_billing(store, payload)
        else:
            raise ValueError(f"unknown job kind {job['kind']}")
        store.finish_job(job["id"], out)
        return {"job": job["id"], "kind": job["kind"], "status": "done", "result": out}
    except Exception as e:  # worker never dies on one bad job
        store.finish_job(job["id"], {"error": str(e)}, status="failed")
        return {"job": job["id"], "kind": job["kind"], "status": "failed", "error": str(e)}

def _require_consecutive_hourly(site_id, tele):
    """Plan horizon = stored rows in ts order, one row per hour. A gap
    used to silently compress time (remaining rows planned as if
    consecutive, demand profile misaligned); refuse by name instead."""
    if not tele:
        raise TelemetryContractError(
            f"site_id {site_id} has no telemetry rows to plan over")
    for r in tele:
        if isinstance(r["ts"], bool) or not isinstance(r["ts"], int):
            raise TelemetryContractError(
                f"site_id {site_id} telemetry ts must be an integer hour, "
                f"got {r['ts']!r}")
    missing, first_gap = 0, None
    for prev, cur in zip(tele, tele[1:]):
        if cur["ts"] != prev["ts"] + 1:
            missing += cur["ts"] - prev["ts"] - 1
            if first_gap is None:
                first_gap = (prev["ts"] + 1, cur["ts"] - 1)
    if missing:
        raise TelemetryContractError(
            f"site_id {site_id} telemetry is not consecutive hourly: "
            f"{missing} missing hour(s), first gap ts {first_gap[0]}..{first_gap[1]}; "
            f"refusing to plan over compressed time — backfill the missing hours")

# Resource envelope (0.9.0): one drain call claims at most this many
# jobs. A huge max_jobs was already queue-bounded (measured: 10**9 on
# an empty queue returns instantly on 0.8.0), so this is a contract
# bound, not an amplification fix — but negative values silently
# returned [] and floats crashed with a bare TypeError.
MAX_DRAIN_JOBS = 10_000

def drain(store, max_jobs=100):
    if isinstance(max_jobs, bool) or not isinstance(max_jobs, int) \
            or not 0 <= max_jobs <= MAX_DRAIN_JOBS:
        raise ValueError(
            f"max_jobs must be an integer in "
            f"[0, MAX_DRAIN_JOBS={MAX_DRAIN_JOBS}], got {max_jobs!r}")
    done = []
    for _ in range(max_jobs):
        r = run_once(store)
        if r is None: break
        done.append(r)
    return done


_TARIFF_FIELDS = {"fixed_per_5a", "price_per_kwh", "diesel_price_per_litre",
                  "grid_price_per_kwh", "lifeline_kwh_day"}

def _run_billing(store, payload) -> dict:
    """Monthly billing, exactly once per (site, period, feeder).

    Full preflight before any ledger write: a bad payload bills nobody.
    Already-billed feeders are skipped and reported; corrections are
    explicit adjustment entries, never a silent rebill.
    """
    period = payload.get("period")
    if not isinstance(period, str) or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", period):
        raise BillingContractError(
            f"period must be 'YYYY-MM' (billing is idempotent per period), got {period!r}")
    site_id = payload.get("site_id")
    if isinstance(site_id, bool) or not isinstance(site_id, int):
        raise BillingContractError(f"site_id must be an integer, got {site_id!r}")
    tariff_in = payload.get("tariff", {})
    if not isinstance(tariff_in, dict) or set(tariff_in) - _TARIFF_FIELDS:
        raise BillingContractError(
            f"tariff keys must be within {sorted(_TARIFF_FIELDS)}, got {sorted(tariff_in) if isinstance(tariff_in, dict) else tariff_in!r}")
    tariff = validate_tariff(Tariff(**tariff_in))
    feeders = store.feeders(site_id)
    if not feeders:
        raise BillingContractError(f"site_id {site_id} has no feeders to bill")
    kwh_by = payload.get("kwh_by_feeder")
    if not isinstance(kwh_by, dict):
        raise BillingContractError(f"kwh_by_feeder must be an object, got {kwh_by!r}")
    keys = {f["feeder_key"] for f in feeders}
    if set(kwh_by) != keys:
        raise BillingContractError(
            f"kwh_by_feeder must cover exactly the site feeders; "
            f"missing={sorted(keys - set(kwh_by))} extra={sorted(set(kwh_by) - keys)}")
    # preflight: compute every bill before writing anything
    planned = []
    for f in feeders:
        subs = f["subscribers"]
        if isinstance(subs, bool) or not isinstance(subs, int) or subs <= 0:
            raise BillingContractError(
                f"feeder {f['feeder_key']} subscribers must be a positive integer, got {subs!r}")
        kwh = kwh_by[f["feeder_key"]]
        per_sub = monthly_bill(f["ampere_tier"], _per_sub_kwh(f, kwh, subs), tariff)
        planned.append((f, per_sub))
    ledger = Ledger(); ledger.entries = store.ledger_entries()
    bills, billed, skipped = {}, [], []
    for f, per_sub in planned:
        bills[f["feeder_key"]] = per_sub
        key = f"billing:{site_id}:{period}:{f['feeder_key']}"
        if store.ledger_has_key(key):
            skipped.append(f["feeder_key"]); continue
        entry = ledger.append("bill", f["feeder_key"],
                              -per_sub["total"] * f["subscribers"],
                              f"monthly bill {period} {f['subscribers']} subs")
        if store.ledger_append(entry, idempotency_key=key):
            billed.append(f["feeder_key"])
        else:  # lost a race with a concurrent billing run
            ledger.entries.pop(); skipped.append(f["feeder_key"])
    return {"period": period, "bills": bills, "billed": billed,
            "skipped_already_billed": skipped, "ledger_verified": ledger.verify()}

def _per_sub_kwh(feeder, kwh, subs):
    if isinstance(kwh, bool) or not isinstance(kwh, (int, float)):
        raise BillingContractError(
            f"kwh_by_feeder[{feeder['feeder_key']!r}] must be a number, got {kwh!r}")
    return kwh / subs  # finiteness/sign checked by monthly_bill on the per-sub value
