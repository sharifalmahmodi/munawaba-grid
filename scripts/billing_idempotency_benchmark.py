"""Billing idempotency benchmark: duplicate run, partial-failure retry, invalid grid.

Legacy column is a labelled in-script reproduction of the 0.3.0 worker loop
(no period, no preflight, append-as-you-go), verified against live 0.3.0
behaviour before the fix. Fixed column runs the shipped code.
"""
from __future__ import annotations
import json, math, os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from munawaba.domain import Tariff, default_groups
from munawaba.billing import monthly_bill
from munawaba.store import Store
from munawaba.worker import drain

KWH = {g.id: 3000.0 for g in default_groups()}

def fresh_store():
    fd, path = tempfile.mkstemp(suffix=".db"); os.close(fd); os.unlink(path)
    st = Store(path)
    sid = st.create_site("bench", "sanaa", 0, 0, {})
    for g in default_groups():
        st.add_feeder(sid, g.id, g.subscribers, g.ampere_tier, g.critical_kw, g.vulnerability)
    return st, sid

def total_charged(st):
    return round(-sum(e["amount"] for e in st.ledger_entries() if e["kind"] == "bill"), 2)

def legacy_run(st, sid, kwh):
    """0.3.0 loop reproduced: append per feeder, no preflight, no idempotency."""
    from munawaba.billing import Ledger
    ledger = Ledger(); ledger.entries = st.ledger_entries()
    for f in st.feeders(sid):
        per = monthly_bill(f["ampere_tier"], kwh[f["feeder_key"]] / f["subscribers"], Tariff())
        e = ledger.append("bill", f["feeder_key"], -per["total"] * f["subscribers"],
                          f"monthly bill {f['subscribers']} subs")
        st.ledger_append(e)

def scenario_duplicate():
    st, sid = fresh_store()
    legacy_run(st, sid, KWH); single = total_charged(st)
    legacy_run(st, sid, KWH); legacy_double = total_charged(st)
    st2, sid2 = fresh_store()
    payload = {"site_id": sid2, "period": "2026-12", "kwh_by_feeder": dict(KWH)}
    st2.enqueue("billing", payload); r1 = drain(st2)
    st2.enqueue("billing", payload); r2 = drain(st2)
    return {"single_run_total": single, "legacy_duplicate_total": legacy_double,
            "fixed_duplicate_total": total_charged(st2),
            "fixed_first_status": r1[0]["status"], "fixed_retry_status": r2[0]["status"],
            "fixed_retry_skipped": r2[0].get("result", {}).get("skipped_already_billed")}

def scenario_partial_retry():
    st, sid = fresh_store()
    partial = dict(KWH); del partial["feeder-f"]
    try:
        legacy_run(st, sid, partial)
    except KeyError:
        pass
    legacy_after_fail = len(st.ledger_entries())
    legacy_run(st, sid, KWH)
    legacy_total = total_charged(st)
    st2, sid2 = fresh_store()
    st2.enqueue("billing", {"site_id": sid2, "period": "2026-12", "kwh_by_feeder": partial})
    r1 = drain(st2)
    fixed_after_fail = len(st2.ledger_entries())
    st2.enqueue("billing", {"site_id": sid2, "period": "2026-12", "kwh_by_feeder": dict(KWH)})
    r2 = drain(st2)
    return {"legacy_entries_after_failure": legacy_after_fail,
            "legacy_total_after_retry": legacy_total,
            "fixed_status_on_partial": r1[0]["status"],
            "fixed_entries_after_failure": fixed_after_fail,
            "fixed_total_after_retry": total_charged(st2),
            "fixed_retry_status": r2[0]["status"]}

def scenario_invalid():
    cases = []
    def bill_case(name, tier, kwh):
        try:
            out = monthly_bill(tier, kwh, Tariff())
            cases.append({"case": name, "outcome": "accepted", "total": out["total"]})
        except Exception as e:
            cases.append({"case": name, "outcome": f"refused: {type(e).__name__}: {e}"})
    bill_case("negative kwh", 5, -150)
    bill_case("NaN kwh", 5, float("nan"))
    bill_case("negative tier", -5, 150)
    bill_case("bool kwh", 5, True)
    # worker payload grid: each on a fresh store, count ledger entries written
    payload_cases = {
        "missing period": {"kwh_by_feeder": dict(KWH)},
        "bad period format": {"period": "Dec 2026", "kwh_by_feeder": dict(KWH)},
        "extra feeder kwh": {"period": "2026-12", "kwh_by_feeder": {**KWH, "feeder-z": 10}},
        "negative kwh feeder": {"period": "2026-12", "kwh_by_feeder": {**KWH, "feeder-a": -5}},
        "unknown tariff key": {"period": "2026-12", "kwh_by_feeder": dict(KWH),
                               "tariff": {"price_per_kwh_typo": 0.5}},
    }
    for name, payload in payload_cases.items():
        st, sid = fresh_store()
        st.enqueue("billing", {"site_id": sid, **payload})
        r = drain(st)
        cases.append({"case": name, "outcome": r[0]["status"],
                      "error": r[0].get("error"), "ledger_entries": len(st.ledger_entries())})
    return cases

def main():
    out = {"duplicate": scenario_duplicate(), "partial_retry": scenario_partial_retry(),
           "invalid": scenario_invalid(),
           "clean_control_bill_5a_150kwh": monthly_bill(5, 150, Tariff())}
    print(json.dumps(out, indent=1, default=str))
    dest = os.path.join(os.path.dirname(__file__), "..", "docs", "billing-idempotency.json")
    with open(dest, "w") as fh:
        json.dump(out, fh, indent=1, default=str)
    print(f"wrote {dest}")

if __name__ == "__main__":
    main()
