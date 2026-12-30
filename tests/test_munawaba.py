import json, os, sys, threading, time, urllib.request
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import pytest
from munawaba.domain import Assets, Group, Tariff, default_groups, diesel_litres_per_hour, demand_kw
from munawaba.dispatch import Dispatcher, simulate, grid_series, STRATEGIES
from munawaba.billing import monthly_bill, Ledger, lifeline_protected
from munawaba.solar import forecast_next_day, persistence_next_day, profile_next_day, clear_sky_ghi
from munawaba.store import Store
from munawaba.worker import drain
from munawaba.report import arabic_sheet

def series(days=30):
    ghi, temp = [], []
    for d in range(days):
        for h in range(24):
            ghi.append(max(0.0, 800 * max(0.0, 1 - abs(h - 12) / 6)) * (0.7 + 0.3 * ((d * 7 + h) % 5) / 4))
            temp.append(24 + 6 * max(0.0, 1 - abs(h - 15) / 8))
    return ghi, temp

def test_entitlement_and_demand():
    g = Group("x", 10, 5)
    assert abs(g.entitlement_kw - 11.5) < 1e-9
    assert demand_kw(g, 20, 30) > demand_kw(g, 3, 20)

def test_diesel_fuel_curve_part_load_penalty():
    full = diesel_litres_per_hour(50, 50) / 50
    quarter = diesel_litres_per_hour(12.5, 50) / 12.5
    assert quarter > full * 1.3 and diesel_litres_per_hour(0, 50) == 0

def test_critical_served_first():
    groups = [Group("clinic", 5, 5, critical_kw=4), Group("rich", 5, 15, prepaid_balance=9999)]
    d = Dispatcher(groups, Assets(), Tariff(), "munawaba")
    served = d.allocate(5.0, {"clinic": 6.0, "rich": 10.0}, {"clinic": 4.0, "rich": 0.0})
    assert served["clinic"] >= 4.0

def test_fairness_debt_rotates():
    groups = default_groups()
    d = Dispatcher(groups, Assets(), Tariff(), "munawaba")
    demands = {g.id: 10.0 for g in groups}
    d.debt["feeder-f"] = 2.0  # was cut repeatedly
    served = d.allocate(30.0, demands, {g.id: 0.0 for g in groups})
    assert served["feeder-f"] > served["feeder-a"]

def test_greedy_rich_first_is_unfair_by_design():
    groups = default_groups(); ghi, temp = series(60)
    grid = grid_series(len(ghi))
    m = simulate(groups, Assets(fuel_litres=2800), Tariff(), ghi, temp, grid, "munawaba", fuel_refill_monthly=2800)
    g = simulate(groups, Assets(fuel_litres=2800), Tariff(), ghi, temp, grid, "greedy_rich_first", fuel_refill_monthly=2800)
    assert m.worst_group_service >= g.worst_group_service
    assert m.jain_fairness >= g.jain_fairness

def test_simulate_all_strategies_conserve():
    ghi, temp = series(45); grid = grid_series(len(ghi))
    for s in STRATEGIES:
        r = simulate(default_groups(), Assets(fuel_litres=2800), Tariff(), ghi, temp, grid, s, fuel_refill_monthly=2800)
        assert abs(r.served_kwh + r.unmet_kwh - r.demand_kwh) < 1.0
        assert 0 <= r.worst_group_service <= 1 and r.diesel_litres >= 0

def test_fuel_never_negative_and_soc_bounded():
    ghi, temp = series(90); grid = [0.0] * len(ghi)
    r = simulate(default_groups(), Assets(fuel_litres=100), Tariff(), ghi, temp, grid,
                 "munawaba", fuel_refill_monthly=100)
    assert r.diesel_litres <= 100 * 4 + 1

def test_forecast_blend_shape_and_bounds():
    ghi, _ = series(30)
    f = forecast_next_day(ghi)
    assert len(f) == 24 and all(v >= 0 for v in f)
    assert clear_sky_ghi(15.37, 172, 12) > clear_sky_ghi(15.37, 172, 0)

def test_billing_formula_and_lifeline():
    b = monthly_bill(5, 150, Tariff())
    assert b["fixed"] == 4.3 and abs(b["total"] - (4.3 + 150 * 0.54)) < 0.01
    assert monthly_bill(15, 150, Tariff())["fixed"] == 12.9
    assert lifeline_protected(-50, 0.5, Tariff()) is True
    assert lifeline_protected(-50, 5.0, Tariff()) is False

def test_ledger_hash_chain_and_tamper():
    led = Ledger(); led.append("topup", "feeder-a", 100); led.append("bill", "feeder-a", -40)
    assert led.verify() and led.balance("feeder-a") == 60
    led.entries[0]["amount"] = 999
    assert led.verify() is False

def test_store_auth_roles_and_idempotent_telemetry(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    tok = st.create_operator("op", "secret-pw", "operator")
    assert st.auth_token(tok)["role"] == "operator"
    assert st.check_password("op", "secret-pw") and not st.check_password("op", "wrong")
    assert st.auth_token("bogus") is None
    sid = st.create_site("حي", "sanaa", 15.37, 44.19, {})
    rows = [{"ts": i, "ghi": 100, "temp": 25, "grid_kw": 0} for i in range(48)]
    assert st.ingest_telemetry(sid, rows) == 48
    assert st.ingest_telemetry(sid, rows) == 0  # idempotent re-ingest

def test_worker_plan_and_billing_jobs(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    sid = st.create_site("حي", "sanaa", 15.37, 44.19, {})
    for g in default_groups():
        st.add_feeder(sid, g.id, g.subscribers, g.ampere_tier, g.critical_kw, g.vulnerability)
    ghi, temp = series(30); grid = grid_series(len(ghi))
    st.ingest_telemetry(sid, [{"ts": i, "ghi": ghi[i], "temp": temp[i], "grid_kw": grid[i]}
                              for i in range(len(ghi))])
    st.enqueue("plan", {"site_id": sid, "fuel_monthly": 2800,
                        "assets": {"fuel_litres": 2800}})
    st.enqueue("billing", {"site_id": sid, "period": "2026-12",
                           "kwh_by_feeder": {g.id: 3000 for g in default_groups()}})
    done = drain(st)
    assert [d["status"] for d in done] == ["done", "done"]
    assert done[1]["result"]["ledger_verified"] is True
    assert st.stats()["ledger"] == 6

def test_worker_bad_job_fails_cleanly(tmp_path):
    st = Store(str(tmp_path / "t.db")); st.enqueue("nope", {})
    assert drain(st)[0]["status"] == "failed"

def test_api_end_to_end(tmp_path):
    from munawaba.server import make_handler
    from http.server import ThreadingHTTPServer
    from munawaba.client import MunawabaClient
    st = Store(str(tmp_path / "t.db"))
    tok = st.create_operator("admin", "pw", "admin")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(st))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    c = MunawabaClient(f"http://127.0.0.1:{srv.server_address[1]}", tok)
    assert c.health()["status"] == "ok"
    sid = c.create_site("حي النور", "sanaa", 15.37, 44.19)["site_id"]
    c.add_feeder(sid, "feeder-a", 24, 5, critical_kw=1.5)
    assert c.bill(5, 150)["total"] > 0
    assert c.stats()["sites"] == 1
    srv.shutdown()

def test_arabic_sheet_mentions_fairness():
    ghi, temp = series(30)
    r = simulate(default_groups(), Assets(fuel_litres=2800), Tariff(), ghi, temp,
                 grid_series(len(ghi)), "munawaba", fuel_refill_monthly=2800)
    sheet = arabic_sheet(r, default_groups(), Tariff())
    assert "عدالة" in sheet and "feeder-a" in sheet

def test_backup_and_migration(tmp_path):
    st = Store(str(tmp_path / "t.db")); st.create_site("x", "aden", 0, 0, {})
    dest = st.backup(str(tmp_path / "b.db"))
    assert Store(dest).stats()["sites"] == 1

def test_allocation_permutation_invariant():
    # Regression (0.2.0): shares used to be handed out from a shrinking
    # pool in list order, so equal feeders got 7.52 vs 3.02 kW purely by
    # config order. Exact water-filling must be order-blind.
    import itertools
    groups = [Group(f"g{i}", 10, 10) for i in range(6)]
    dem = {g.id: 10.0 for g in groups}; crit = {g.id: 0.0 for g in groups}
    base = Dispatcher(groups, Assets(), Tariff()).allocate(30, dem, crit)
    assert all(abs(v - 5.0) < 1e-9 for v in base.values())
    for perm in itertools.permutations(groups):
        r = Dispatcher(list(perm), Assets(), Tariff()).allocate(30, dem, crit)
        assert all(abs(r[k] - base[k]) < 1e-9 for k in base)

def test_allocation_exact_weighted_waterfilling():
    g = [Group("small", 10, 5, vulnerability=1.4),
         Group("big", 10, 15, vulnerability=0.8)]
    r = Dispatcher(g, Assets(), Tariff()).allocate(
        10, {"small": 10, "big": 10}, {"small": 0, "big": 0})
    assert abs(r["small"] - 3.684210526315789) < 1e-9
    assert abs(sum(r.values()) - 10) < 1e-9
    # capped group gets exactly its want, remainder re-splits evenly
    g4 = [Group(x, 10, 10) for x in "abc"]
    r4 = Dispatcher(g4, Assets(), Tariff()).allocate(
        25, {"a": 2, "b": 20, "c": 20}, {"a": 0, "b": 0, "c": 0})
    assert r4 == {"a": 2, "b": 11.5, "c": 11.5}

def test_input_contract_refuses_impossible_series():
    # Regression (0.3.0): impossible inputs silently rewrote the plan
    # (negative GHI/grid, NaN, -999 fill), crashed bare (length mismatch,
    # empty), or collapsed (duplicate feeder ids, unknown strategy).
    from munawaba.dispatch import InputContractError
    ghi, temp = series(30); grid = grid_series(len(ghi))
    bad = [
        ([v - 50 for v in ghi], temp, grid, {}),
        (ghi, temp, [v - 20 for v in grid], {}),
        ([float("nan")] + ghi[1:], temp, grid, {}),
        (ghi, [-999.0] * len(temp), grid, {}),
        (ghi, temp[:24], grid, {}),
        ([], [], [], {}),
        (ghi, temp, grid, {"strategy": "munawba"}),
        (ghi, temp, grid, {"start_hour": 24}),
        (ghi, temp, grid, {"start_hour": 18.5}),
    ]
    for g, t, gr, kw in bad:
        with pytest.raises(InputContractError):
            simulate(default_groups(), Assets(), Tariff(), g, t, gr, **kw)
    with pytest.raises(InputContractError):
        simulate([Group("a", 10, 10), Group("a", 10, 10)], Assets(), Tariff(),
                 ghi, temp, grid)
    with pytest.raises(InputContractError):
        simulate([Group("a", 10, 10, vulnerability=-1)], Assets(), Tariff(),
                 ghi, temp, grid)

def test_zero_vulnerability_never_strands_energy():
    # Regression (0.3.0): weight 0 excluded the feeder and wasted 5/15 kW.
    groups = [Group("a", 10, 10, vulnerability=0), Group("b", 10, 10, vulnerability=1)]
    served = Dispatcher(groups, Assets(), Tariff()).allocate(
        15, {"a": 10, "b": 10}, {"a": 0, "b": 0})
    assert abs(sum(served.values()) - 15) < 1e-9 and served["a"] > 0

def test_start_hour_aligns_evening_peak():
    # A plan starting 18:00 must see evening demand in row 0, not the
    # midnight trough; start_hour=0 is the pre-0.3.0 behaviour.
    ghi, temp = series(2); grid = [0.0] * len(ghi)
    evening = simulate(default_groups(), Assets(fuel_litres=2800), Tariff(),
                       ghi[18:42], temp[18:42], grid[:24], "munawaba",
                       fuel_refill_monthly=2800, start_hour=18)
    midnight = simulate(default_groups(), Assets(fuel_litres=2800), Tariff(),
                        ghi[18:42], temp[18:42], grid[:24], "munawaba",
                        fuel_refill_monthly=2800, start_hour=0)
    assert evening.unmet_kwh != midnight.unmet_kwh  # same full-day demand, different coincidence with sun
    one_e = simulate(default_groups(), Assets(), Tariff(), [0.0], [25.0], [0.0], start_hour=18)
    one_m = simulate(default_groups(), Assets(), Tariff(), [0.0], [25.0], [0.0], start_hour=0)
    assert one_e.demand_kwh > 2.5 * one_m.demand_kwh  # evening peak vs midnight trough


def test_billing_idempotent_per_period(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    sid = st.create_site("حي", "sanaa", 0, 0, {})
    for g in default_groups():
        st.add_feeder(sid, g.id, g.subscribers, g.ampere_tier, g.critical_kw, g.vulnerability)
    payload = {"site_id": sid, "period": "2026-12",
               "kwh_by_feeder": {g.id: 3000 for g in default_groups()}}
    st.enqueue("billing", payload); first = drain(st)[0]
    st.enqueue("billing", payload); retry = drain(st)[0]
    assert first["result"]["billed"] == [g.id for g in default_groups()] or len(first["result"]["billed"]) == 6
    assert retry["result"]["billed"] == []
    assert len(retry["result"]["skipped_already_billed"]) == 6
    assert st.stats()["ledger"] == 6  # charged once, not twice
    # a different period bills again
    st.enqueue("billing", {**payload, "period": "2027-01"})
    assert len(drain(st)[0]["result"]["billed"]) == 6
    assert st.stats()["ledger"] == 12

def test_billing_preflight_bills_nobody_on_bad_payload(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    sid = st.create_site("حي", "sanaa", 0, 0, {})
    for g in default_groups():
        st.add_feeder(sid, g.id, g.subscribers, g.ampere_tier, g.critical_kw, g.vulnerability)
    kwh = {g.id: 3000 for g in default_groups()}; del kwh["feeder-f"]
    st.enqueue("billing", {"site_id": sid, "period": "2026-12", "kwh_by_feeder": kwh})
    r = drain(st)[0]
    assert r["status"] == "failed" and "feeder-f" in r["error"]
    assert st.stats()["ledger"] == 0  # no partial billing to double-charge on retry

def test_billing_contract_refusals():
    import pytest
    from munawaba.billing import BillingContractError
    for tier, kwh in [(-5, 150), (5, -150), (5, float("nan")), (5, True), (0, 150)]:
        with pytest.raises(BillingContractError):
            monthly_bill(tier, kwh, Tariff())
    led = Ledger()
    with pytest.raises(BillingContractError):
        led.append("bill", "feeder-a", float("inf"))

def test_concurrent_claims_are_unique(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    for _ in range(30):
        st.enqueue("billing", {})
    claimed, errors = [], []
    def claim():
        try:
            while True:
                job = st.next_job()
                if not job: break
                claimed.append(job["id"])
                st.finish_job(job["id"], {"ok": True})
        except Exception as e:
            errors.append(e)
    threads = [threading.Thread(target=claim) for _ in range(10)]
    for t in threads: t.start()
    for t in threads: t.join()
    assert errors == [] and len(claimed) == len(set(claimed)) == 30

def test_terminal_job_state_cannot_be_overwritten(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    jid = st.enqueue("billing", {})
    assert st.finish_job(jid, {"ok": True}) is False  # still queued, not running
    st.next_job()
    assert st.finish_job(jid, {"error": "x"}, status="failed") is True
    assert st.finish_job(jid, {"ok": True}, status="done") is False
    assert st.job(jid)["status"] == "failed"
    with pytest.raises(ValueError):
        st.finish_job(jid, {}, status="queued")

def test_http_integrity_contract(tmp_path):
    import urllib.error
    from http.server import ThreadingHTTPServer
    from munawaba.server import make_handler
    st = Store(str(tmp_path / "t.db"))
    token = st.create_operator("op", "pw123456", "admin")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(st))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    def req(method, path, data=None, tok=None, raw=None):
        r = urllib.request.Request(base + path, method=method,
            data=raw if raw is not None else (json.dumps(data).encode() if data is not None else None),
            headers={"Content-Type": "application/json",
                     **({"Authorization": "Bearer " + tok} if tok else {})})
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()
    try:
        assert req("GET", "/metrics")[0] == 401
        assert req("GET", "/metrics", tok=token)[0] == 200
        big = b'{"kind":"billing","payload":{"pad":"' + b"x" * 6_000_000 + b'"}}'
        assert req("POST", "/api/jobs", tok=token, raw=big)[0] == 413
        code, _, body = req("POST", "/api/jobs", tok=token, raw=b"{nope")
        assert code == 400 and b"JSON" in body
        code, _, body = req("POST", "/api/jobs", tok=token, data={})
        assert code == 400 and b"kind" in body and b"payload" in body
        assert req("GET", "/api/jobs/abc", tok=token)[0] == 400
        assert req("GET", "/health")[1].get("X-Content-Type-Options") == "nosniff"
        console = urllib.request.urlopen(base + "/", timeout=10).read().decode()
        assert "esc(x.name)" in console and "esc(x.message)" in console
    finally:
        srv.shutdown()


def test_ci_gate_equity_regression():
    import pathlib
    from munawaba.gate import GateRefusal, compare_scenarios
    fx = pathlib.Path(__file__).resolve().parent.parent / "examples" / "ci-gate"
    baseline = json.load(open(fx / "baseline.json"))
    passing = json.load(open(fx / "candidate-pass.json"))
    regressed = json.load(open(fx / "candidate-regressed.json"))
    ok = compare_scenarios(baseline, passing)
    assert ok["passed"] and ok["violations"] == []
    bad = compare_scenarios(baseline, regressed)
    assert not bad["passed"]
    assert any("worst_feeder_service" in v for v in bad["violations"])
    # the equity point: total unmet is (near-)identical, worst feeder is not
    assert abs(bad["candidate"]["unmet_kwh"] - bad["baseline"]["unmet_kwh"]) < 1.0
    assert bad["candidate"]["worst_feeder_service"] < \
        bad["baseline"]["worst_feeder_service"] - 0.05
    for broken in (dict(baseline, bogus=1), dict(baseline, strategy="nope"),
                   dict(baseline, temp=baseline["temp"][:-1])):
        with pytest.raises(GateRefusal):
            compare_scenarios(baseline, broken)

def test_ci_gate_cli_exit_codes(tmp_path):
    import pathlib, subprocess, sys, os
    fx = pathlib.Path(__file__).resolve().parent.parent / "examples" / "ci-gate"
    env = dict(os.environ, PYTHONPATH=str(fx.parent.parent / "src"))
    def run(candidate):
        return subprocess.run([sys.executable, "-m", "munawaba", "gate",
                               "--baseline", str(fx / "baseline.json"),
                               "--candidate", str(fx / candidate)],
                              capture_output=True, text=True, env=env)
    assert run("candidate-pass.json").returncode == 0
    r = run("candidate-regressed.json")
    assert r.returncode == 1 and "worst_feeder_service" in r.stdout
    bad = tmp_path / "bad.json"; bad.write_text("{nope")
    r = subprocess.run([sys.executable, "-m", "munawaba", "gate",
                        "--baseline", str(fx / "baseline.json"),
                        "--candidate", str(bad)],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 3

def test_telemetry_contract_refuses_impossible_rows_atomically(tmp_path):
    # Regression (0.7.0): 14 of 16 impossible rows used to be silently
    # stored (ghi=-50/99999, temp=-999, NaN->NULL, ghi='sunny', bool ts,
    # soc=7, ...), a nonexistent site accepted rows, and a batch failing
    # mid-loop left its prefix uncommitted-but-dangling, silently
    # committed by the next successful ingest.
    from munawaba.store import TelemetryContractError
    st = Store(str(tmp_path / "t.db"))
    sid = st.create_site("حي", "sanaa", 15.37, 44.19, {})
    bad_rows = [{"ts": 0, "ghi": -50}, {"ts": 0, "ghi": 99999},
                {"ts": 0, "temp": -999}, {"ts": 0, "ghi": float("nan")},
                {"ts": 0, "ghi": float("inf")}, {"ts": 0, "ghi": "sunny"},
                {"ts": True, "ghi": 100}, {"ghi": 100}, {"ts": 1.5, "ghi": 100},
                {"ts": -5, "ghi": 100}, {"ts": 0, "ghi": 100, "voltage": 220},
                {"ts": 0, "soc": 7}, {"ts": 0, "grid_kw": -30},
                {"ts": 0, "diesel_kw": -3}, {"ts": 0, "ghi": True}, "hello"]
    for row in bad_rows:
        with pytest.raises(TelemetryContractError):
            st.ingest_telemetry(sid, [row])
    with pytest.raises(TelemetryContractError):
        st.ingest_telemetry(9999, [{"ts": 0, "ghi": 100}])  # no such site
    for rows in ({"ts": 0}, None, "abc"):
        with pytest.raises(TelemetryContractError):
            st.ingest_telemetry(sid, rows)
    assert st.stats()["telemetry"] == 0
    # atomic: good rows around a bad one ingest nothing, and a later
    # good ingest does not resurrect the failed batch's prefix
    with pytest.raises(TelemetryContractError):
        st.ingest_telemetry(sid, [{"ts": 0, "ghi": 100}, {"ts": 1, "ghi": -1},
                                  {"ts": 2, "ghi": 100}])
    assert st.ingest_telemetry(sid, [{"ts": 99, "ghi": 100}]) == 1
    assert [r["ts"] for r in st.telemetry(sid)] == [99]

def test_telemetry_conflicting_duplicate_refused_identical_idempotent(tmp_path):
    # Regression (0.7.0): a corrected re-ingest returned 0 exactly like
    # an identical one and the correction was silently lost.
    from munawaba.store import TelemetryContractError
    st = Store(str(tmp_path / "t.db"))
    sid = st.create_site("حي", "sanaa", 15.37, 44.19, {})
    assert st.ingest_telemetry(sid, [{"ts": 0, "ghi": 100, "temp": 25}]) == 1
    assert st.ingest_telemetry(sid, [{"ts": 0, "ghi": 100, "temp": 25}]) == 0
    with pytest.raises(TelemetryContractError, match="conflicts"):
        st.ingest_telemetry(sid, [{"ts": 0, "ghi": 500, "temp": 25}])
    assert st.telemetry(sid)[0]["ghi"] == 100.0  # stored value untouched
    # stored NULL vs a provided value is a conflict too (documented)
    assert st.ingest_telemetry(sid, [{"ts": 1, "ghi": 100}]) == 1
    with pytest.raises(TelemetryContractError, match="conflicts"):
        st.ingest_telemetry(sid, [{"ts": 1, "ghi": 100, "temp": 25}])
    # within one batch: identical duplicate dedupes, conflicting refuses all
    assert st.ingest_telemetry(sid, [{"ts": 2, "ghi": 100},
                                     {"ts": 2, "ghi": 100}]) == 1
    with pytest.raises(TelemetryContractError, match="conflicts"):
        st.ingest_telemetry(sid, [{"ts": 3, "ghi": 100}, {"ts": 3, "ghi": 900}])
    assert [r["ts"] for r in st.telemetry(sid)] == [0, 1, 2]

def test_worker_plan_refuses_gappy_or_empty_telemetry(tmp_path):
    # Regression (0.7.0): deleting ts 24..47 from a 72h series still
    # planned "done" over the remaining 48 rows as if consecutive
    # (demand 1,722 vs 2,583 kWh — time silently compressed).
    def plan(rows_ts):
        st = Store(str(tmp_path / f"t{len(rows_ts)}-{rows_ts[:1]}.db"))
        sid = st.create_site("حي", "sanaa", 15.37, 44.19, {})
        for g in default_groups():
            st.add_feeder(sid, g.id, g.subscribers, g.ampere_tier,
                          g.critical_kw, g.vulnerability)
        ghi, temp = series(3); grid = grid_series(72)
        if rows_ts:
            st.ingest_telemetry(sid, [{"ts": i, "ghi": ghi[i], "temp": temp[i],
                                       "grid_kw": grid[i]} for i in rows_ts])
        st.enqueue("plan", {"site_id": sid, "fuel_monthly": 2800,
                            "assets": {"fuel_litres": 2800}})
        return drain(st)[0]
    gappy = plan([i for i in range(72) if not (24 <= i < 48)])
    assert gappy["status"] == "failed"
    assert "24 missing" in gappy["error"] and "ts 24..47" in gappy["error"]
    empty = plan([])
    assert empty["status"] == "failed" and "no telemetry" in empty["error"]
    full = plan(list(range(72)))  # consecutive control unchanged
    assert full["status"] == "done" and full["result"]["unmet_kwh"] == 27.2

def test_api_telemetry_bad_rows_named_400(tmp_path):
    # Regression (0.7.0): missing ts / non-list rows dropped the
    # connection; negative ghi and a nonexistent site returned 200.
    import urllib.error
    from http.server import ThreadingHTTPServer
    from munawaba.server import make_handler
    st = Store(str(tmp_path / "t.db"))
    token = st.create_operator("admin", "pw", "admin")
    sid = st.create_site("حي", "sanaa", 15.37, 44.19, {})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(st))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    def post(payload):
        r = urllib.request.Request(base + "/api/telemetry", method="POST",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + token})
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    try:
        code, body = post({"site_id": sid, "rows": [{"ts": 0, "ghi": -50}]})
        assert code == 400 and "row 0" in body["error"] and "ghi" in body["error"]
        code, body = post({"site_id": sid, "rows": [{"ghi": 100}]})
        assert code == 400 and "ts is required" in body["error"]
        code, _ = post({"site_id": sid, "rows": "abc"})
        assert code == 400
        code, body = post({"site_id": 9999, "rows": [{"ts": 0, "ghi": 100}]})
        assert code == 400 and "does not exist" in body["error"]
        code, body = post({"site_id": sid, "rows": [{"ts": 0, "ghi": 100}]})
        assert code == 200 and body["ingested"] == 1
        code, body = post({"site_id": sid, "rows": [{"ts": 0, "ghi": 500}]})
        assert code == 400 and "conflicts" in body["error"]
        assert st.stats()["telemetry"] == 1
    finally:
        srv.shutdown()

def test_master_data_contract_refuses_impossible_feeders_and_sites(tmp_path):
    # Regression (0.8.0): on 0.7.0 all 23 impossible feeders and 12
    # impossible sites probed were silently stored (orphan site_id,
    # subscribers -3/2.5/'many', tier NaN, lat 999, config list...).
    from munawaba.store import MasterDataContractError
    st = Store(str(tmp_path / "t.db"))
    sid = st.create_site("حي", "sanaa", 15.37, 44.19, {})
    bad_feeders = [(9999, "f", 10, 5), ("1", "f", 10, 5), (True, "f", 10, 5),
                   (sid, "", 10, 5), (sid, 123, 10, 5), (sid, " f ", 10, 5),
                   (sid, "f", 0, 5), (sid, "f", -3, 5), (sid, "f", 2.5, 5),
                   (sid, "f", True, 5), (sid, "f", "many", 5),
                   (sid, "f", 10 ** 9, 5), (sid, "f", 10, 0),
                   (sid, "f", 10, -5), (sid, "f", 10, float("nan")),
                   (sid, "f", 10, float("inf")), (sid, "f", 10, True),
                   (sid, "f", 10, "5A")]
    for args in bad_feeders:
        with pytest.raises(MasterDataContractError):
            st.add_feeder(*args)
    for crit, vuln in [(-1, 1.0), (float("nan"), 1.0), (0, -1),
                       (0, 1000), (0, float("nan"))]:
        with pytest.raises(MasterDataContractError):
            st.add_feeder(sid, "f", 10, 5, critical_kw=crit, vulnerability=vuln)
    assert st.stats()["feeders"] == 0
    bad_sites = [("", "sanaa", 15, 44, {}), (123, "sanaa", 15, 44, {}),
                 (None, "sanaa", 15, 44, {}), ("x", 42, 15, 44, {}),
                 ("x", "sanaa", 999, 44, {}), ("x", "sanaa", 15, -999, {}),
                 ("x", "sanaa", float("nan"), 44, {}),
                 ("x", "sanaa", "north", 44, {}), ("x", "sanaa", True, 44, {}),
                 ("x", "sanaa", 15, 44, [1]), ("x", "sanaa", 15, 44, "cfg"),
                 ("x", "sanaa", 15, 44, None)]
    for args in bad_sites:
        with pytest.raises(MasterDataContractError):
            st.create_site(*args)
    assert st.stats()["sites"] == 1
    # valid edge controls still accepted
    edge = st.create_site("edge", "", -90, 180, {"nested": {"a": [1, 2]}})
    assert st.add_feeder(edge, "only", 1, 63, critical_kw=0,
                         vulnerability=0) is True

def test_feeder_readd_conflict_refused_billing_unchanged(tmp_path):
    # Regression (0.8.0): INSERT OR REPLACE silently overwrote feeder-a
    # 24x5A -> 240x15A and the next bill rose 10,700.48 -> 13,693.28.
    from munawaba.store import MasterDataContractError
    st = Store(str(tmp_path / "t.db"))
    sid = st.create_site("حي", "sanaa", 15.37, 44.19, {})
    for g in default_groups():
        assert st.add_feeder(sid, g.id, g.subscribers, g.ampere_tier,
                             g.critical_kw, g.vulnerability) is True
    kwh = {g.id: 3000 for g in default_groups()}
    def bill(period):
        before = len(st.ledger_entries())
        st.enqueue("billing", {"site_id": sid, "period": period,
                               "kwh_by_feeder": kwh})
        assert drain(st)[0]["status"] == "done"
        return -sum(e["amount"] for e in st.ledger_entries()[before:])
    assert round(bill("2026-12"), 2) == 10700.48
    with pytest.raises(MasterDataContractError, match="update_feeder"):
        st.add_feeder(sid, "feeder-a", 240, 15, critical_kw=1.5,
                      vulnerability=1.4)
    feeder_a = [f for f in st.feeders(sid) if f["feeder_key"] == "feeder-a"][0]
    assert feeder_a["subscribers"] == 24 and feeder_a["ampere_tier"] == 5.0
    assert st.add_feeder(sid, "feeder-b", 22, 5, critical_kw=0.0,
                         vulnerability=1.3) is False  # identical: idempotent
    assert st.stats()["feeders"] == 6
    assert round(bill("2027-01"), 2) == 10700.48

def test_update_feeder_explicit_correction_audited_and_validated(tmp_path):
    from munawaba.store import MasterDataContractError
    st = Store(str(tmp_path / "t.db"))
    sid = st.create_site("حي", "sanaa", 15.37, 44.19, {})
    st.add_feeder(sid, "feeder-a", 24, 5, critical_kw=1.5, vulnerability=1.4)
    assert st.update_feeder(sid, "feeder-a", 25, 5, critical_kw=1.5,
                            vulnerability=1.4) is True
    assert st.feeders(sid)[0]["subscribers"] == 25
    audits = st.db.execute(
        "SELECT action, detail FROM audit WHERE action='update_feeder'"
    ).fetchall()
    assert len(audits) == 1 and '"subscribers": 24' in audits[0]["detail"]
    assert st.update_feeder(sid, "feeder-a", 25, 5, critical_kw=1.5,
                            vulnerability=1.4) is False  # identical: no-op
    for args in [(sid, "feeder-a", 25, -5), (sid, "feeder-z", 10, 5),
                 (9999, "feeder-a", 10, 5)]:
        with pytest.raises(MasterDataContractError):
            st.update_feeder(*args)
    assert st.feeders(sid)[0]["subscribers"] == 25

def test_api_master_data_named_400_and_update_route(tmp_path):
    # Regression (0.8.0): bad site/feeder returned 201 on 0.7.0.
    import urllib.error
    from http.server import ThreadingHTTPServer
    from munawaba.server import make_handler
    st = Store(str(tmp_path / "t.db"))
    token = st.create_operator("admin", "pw", "admin")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(st))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    def post(path, payload):
        r = urllib.request.Request(base + path, method="POST",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + token})
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    try:
        code, body = post("/api/sites", {"name": "x", "lat": 999, "lon": 44})
        assert code == 400 and "lat" in body["error"]
        code, body = post("/api/sites", {"name": "حي", "city": "sanaa",
                                         "lat": 15.37, "lon": 44.19})
        assert code == 201; sid = body["site_id"]
        feeder = {"site_id": sid, "feeder_key": "feeder-a", "subscribers": 24,
                  "ampere_tier": 5, "critical_kw": 1.5, "vulnerability": 1.4}
        code, body = post("/api/feeders", {**feeder, "site_id": 9999})
        assert code == 400 and "does not exist" in body["error"]
        code, _ = post("/api/feeders", {**feeder, "subscribers": -3})
        assert code == 400
        code, body = post("/api/feeders", feeder)
        assert code == 201 and body["created"] is True
        code, body = post("/api/feeders", feeder)
        assert code == 200 and body["created"] is False
        code, body = post("/api/feeders", {**feeder, "subscribers": 240,
                                           "ampere_tier": 15})
        assert code == 400 and "update_feeder" in body["error"]
        code, body = post("/api/feeders/update", {**feeder, "subscribers": 25})
        assert code == 200 and body["updated"] is True
        code, _ = post("/api/feeders/update", {**feeder, "ampere_tier": -5})
        assert code == 400
        assert st.feeders(sid)[0]["subscribers"] == 25
    finally:
        srv.shutdown()

def test_resource_envelope_caps_refused_by_name():
    # Regression (0.9.0): on 0.8.0 duplicate API strategies each
    # re-ran the full simulation, ~827k horizon hours fit the 5 MB
    # body cap, and grid_series(10**7) allocated a 10M list from one
    # integer. Oversized work is now refused by name before allocation.
    from munawaba.dispatch import (InputContractError, validate_strategies,
                                   validate_plan_inputs, MAX_HORIZON_HOURS,
                                   MAX_GROUPS, MAX_GROUP_HOURS)
    with pytest.raises(InputContractError, match="MAX_HORIZON_HOURS"):
        simulate(default_groups(), Assets(), Tariff(),
                 [0.0] * (MAX_HORIZON_HOURS + 1),
                 [25.0] * (MAX_HORIZON_HOURS + 1),
                 [0.0] * (MAX_HORIZON_HOURS + 1))
    with pytest.raises(InputContractError, match="MAX_GROUPS"):
        simulate([Group(f"g{i}", 1, 5) for i in range(MAX_GROUPS + 1)],
                 Assets(), Tariff(), [0.0] * 24, [25.0] * 24, [0.0] * 24)
    with pytest.raises(InputContractError, match="MAX_GROUP_HOURS"):
        simulate([Group(f"g{i}", 1, 5) for i in range(100)], Assets(),
                 Tariff(), [0.0] * 20000, [25.0] * 20000, [0.0] * 20000)
    with pytest.raises(InputContractError, match="duplicates"):
        validate_strategies(["munawaba", "munawaba"])
    with pytest.raises(InputContractError, match="MAX_STRATEGIES"):
        validate_strategies(["munawaba"] * 20)
    with pytest.raises(InputContractError, match="unknown strategies"):
        validate_strategies(["nope"])
    with pytest.raises(InputContractError, match="grid_series hours"):
        grid_series(10 ** 9)
    with pytest.raises(InputContractError, match="hours_per_day"):
        grid_series(24, hours_per_day=2_000_000)
    with pytest.raises(InputContractError, match="grid_series hours"):
        grid_series(-5)
    with pytest.raises(InputContractError, match="fuel_refill_monthly"):
        simulate(default_groups(), Assets(), Tariff(), [0.0] * 24,
                 [25.0] * 24, [0.0] * 24, fuel_refill_monthly="lots")
    # Boundaries accepted: caps themselves validate / run.
    assert validate_strategies(list(STRATEGIES)) == list(STRATEGIES)
    assert len(grid_series(MAX_HORIZON_HOURS, 24)) == MAX_HORIZON_HOURS
    validate_plan_inputs([Group(f"g{i}", 1, 5) for i in range(MAX_GROUPS)],
                         Assets(), [0.0] * 24, [25.0] * 24, [0.0] * 24,
                         "munawaba", None, 0)
    r = simulate(default_groups(), Assets(), Tariff(), [500.0] * 48,
                 [30.0] * 48, [0.0] * 48, "load_following")
    assert r.hours == 48

def test_telemetry_limit_and_batch_envelope(tmp_path):
    # Regression (0.9.0): limit=-1 read the whole table on 0.8.0 and
    # limit=2.5 crashed with a bare sqlite error; one ingest batch
    # built an unbounded IN (...) placeholder list.
    from munawaba.store import (TelemetryContractError, MAX_TELEMETRY_BATCH,
                                MAX_TELEMETRY_LIMIT)
    st = Store(str(tmp_path / "t.db"))
    sid = st.create_site("hood", "sanaa", 15.37, 44.19, {})
    assert st.ingest_telemetry(sid, [{"ts": i, "ghi": 100.0}
                                     for i in range(600)]) == 600
    for bad in (-1, 0, 2.5, "x", None, MAX_TELEMETRY_LIMIT + 1):
        with pytest.raises(TelemetryContractError, match="limit"):
            st.telemetry(sid, limit=bad)
    assert len(st.telemetry(sid, limit=MAX_TELEMETRY_LIMIT)) == 600
    with pytest.raises(TelemetryContractError, match="MAX_TELEMETRY_BATCH"):
        st.ingest_telemetry(sid, [{"ts": 1000 + i}
                                  for i in range(MAX_TELEMETRY_BATCH + 1)])
    assert st.stats()["telemetry"] == 600  # refused batch stored nothing
    # Chunked stored-row lookup: a conflict beyond the first chunk is
    # still refused atomically.
    with pytest.raises(TelemetryContractError, match="conflicts"):
        st.ingest_telemetry(sid, [{"ts": 5000 + i, "ghi": 1.0}
                                  for i in range(550)]
                            + [{"ts": 599, "ghi": 999.0}])
    assert st.stats()["telemetry"] == 600

def test_forecast_and_drain_envelope(tmp_path):
    # Regression (0.9.0): a 10-value history silently returned a
    # 10-value 'next day' and a string history crashed the API door;
    # drain(max_jobs=-1) silently returned [].
    from munawaba.solar import ForecastContractError
    from munawaba.worker import MAX_DRAIN_JOBS
    with pytest.raises(ForecastContractError, match="MIN_FORECAST_HISTORY"):
        forecast_next_day([500.0] * 10)
    with pytest.raises(ForecastContractError, match="ghi_hist"):
        forecast_next_day("x" * 100)
    with pytest.raises(ForecastContractError, match="MAX_FORECAST_HISTORY"):
        forecast_next_day([500.0] * 87601)
    with pytest.raises(ForecastContractError, match="ghi_hist"):
        forecast_next_day([500.0] * 23 + [float("nan")])
    assert len(forecast_next_day([500.0] * 87600)) == 24  # boundary
    assert len(forecast_next_day([500.0] * 24)) == 24     # boundary
    st = Store(str(tmp_path / "t.db"))
    for bad in (-1, 2.5, "x", MAX_DRAIN_JOBS + 1):
        with pytest.raises(ValueError, match="max_jobs"):
            drain(st, max_jobs=bad)
    assert drain(st, max_jobs=0) == []
    assert drain(st, max_jobs=MAX_DRAIN_JOBS) == []  # boundary, empty queue

def test_api_resource_envelope_named_400(tmp_path):
    # Regression (0.9.0): duplicate strategies re-ran the simulation
    # per entry on 0.8.0 (20 dups: 5.25 s vs 0.30 s, same reply) and
    # ghi=5/strategies=5/string ghi_hist dropped the connection.
    import urllib.error
    from http.server import ThreadingHTTPServer
    from munawaba.server import make_handler
    st = Store(str(tmp_path / "t.db"))
    token = st.create_operator("admin", "pw", "admin")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(st))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    def post(path, payload):
        r = urllib.request.Request(base + path, method="POST",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + token})
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    ghi, temp = series(30)
    try:
        code, body = post("/api/simulate", {"ghi": ghi, "temp": temp,
                          "strategies": ["munawaba"] * 20})
        assert code == 400 and "strategies" in body["error"]
        code, body = post("/api/simulate", {"ghi": ghi, "temp": temp,
                          "strategies": ["munawaba", "munawaba"]})
        assert code == 400 and "duplicates" in body["error"]
        code, _ = post("/api/simulate", {"ghi": 5, "temp": temp})
        assert code == 400
        code, _ = post("/api/simulate", {"ghi": ghi, "temp": temp,
                                         "strategies": 5})
        assert code == 400
        code, body = post("/api/simulate", {"ghi": ghi, "temp": temp,
                                            "strategies": ["munawaba"]})
        assert code == 200 and body["munawaba"]["unmet_kwh"] == 6126.7
        code, body = post("/api/forecast", {"ghi_hist": "x" * 100})
        assert code == 400 and "ghi_hist" in body["error"]
        code, _ = post("/api/forecast", {"ghi_hist": [500.0] * 10})
        assert code == 400
        code, body = post("/api/forecast", {"ghi_hist": [500.0] * 168})
        assert code == 200 and len(body["ghi_next_day"]) == 24
    finally:
        srv.shutdown()

def test_cli_and_client_envelope_doors():
    # Regression (0.9.0): CLI duplicate strategies re-ran simulations;
    # now refused by name with exit 3 before the data file is read.
    from munawaba.cli import main as cli_main
    from munawaba.client import MunawabaClient
    with pytest.raises(SystemExit) as exc:
        cli_main(["simulate", "--data", "nonexistent.json",
                  "--strategies", "munawaba,munawaba"])
    assert exc.value.code == 3
    client = MunawabaClient("http://127.0.0.1:1", token="t")
    with pytest.raises(ValueError, match="duplicates"):
        client.simulate([0.0] * 24, [25.0] * 24,
                        strategies=["munawaba", "munawaba"])
    with pytest.raises(ValueError, match="MAX_HORIZON_HOURS"):
        client.simulate([0.0] * 26281, [25.0] * 26281)
    with pytest.raises(ValueError, match="ghi_hist"):
        client.forecast([500.0] * 10)
    with pytest.raises(ValueError, match="MAX_TELEMETRY_BATCH"):
        client.ingest(1, [{"ts": i} for i in range(100001)])

def test_control_720_identical_to_0_8_0():
    # 0.9.0 caps must not move any in-envelope number.
    ghi, temp = series(30); grid = grid_series(len(ghi))
    m = simulate(default_groups(), Assets(fuel_litres=2800), Tariff(),
                 ghi, temp, grid, "munawaba", fuel_refill_monthly=2800)
    lf = simulate(default_groups(), Assets(fuel_litres=2800), Tariff(),
                  ghi, temp, grid, "load_following", fuel_refill_monthly=2800)
    assert (m.unmet_kwh, m.critical_unmet_kwh, m.worst_group_service,
            m.jain_fairness, m.diesel_starts) == (6126.7, 586.54, 0.746,
                                                  0.9996, 40)
    assert (lf.unmet_kwh, lf.critical_unmet_kwh, lf.worst_group_service) \
        == (6314.6, 657.49, 0.7103)
    assert forecast_next_day(ghi)[11] == 632.3809523809525
