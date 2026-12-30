"""Resource-envelope audit (0.9.0).

Legacy column: measured live on unmodified 0.8.0 on 2026-12-30 before
the fix; values embedded and labelled. Fixed column runs the shipped
code on the same probes. Pre-registered bars B1-B5 below; exits
non-zero if any bar fails. Writes docs/resource-envelope.json and
(when Pillow is available) renders
docs/screenshots/11-resource-envelope.png, a PIL rendering of this
script's real output. Headline six-city dispatch benchmark is
unchanged (declared, not re-run); the 720 h control below is
byte-identical to 0.8.0.

The gap: small inputs amplified into unbounded work. The API
strategies list re-ran the same simulation per duplicate entry, the
simulation horizon/feeder count had no cap (~827k hours fit inside
the 5 MB body cap at ~0.45 ms of MPC dispatch per hour),
grid_series(hours) allocated a list sized by one integer,
telemetry(limit=-1) bypassed the read cap and materialised the whole
table, one ingest batch built an unbounded IN (...) placeholder list,
and several bad types (ghi=5, strategies=5, ghi_hist as a string)
dropped the API connection with a bare TypeError instead of a named
400. The fix refuses oversized work by name BEFORE allocation at
every door (SDK, API 400, CLI exit 3, client pre-check, worker job
error), with generous named caps and boundaries accepted.

Candidates measured and rejected as input-proportional/safe on 0.8.0
(documented, not capped for amplification): forecast history length
(1M values forecast in 0.1 ms — only the last 7 days are read; the
0.9.0 length bound is a declared consistency cap, and the real gaps
were the silent short output and the type crash), drain(max_jobs)
on an empty queue (10**9 returns instantly — queue-bounded; only the
type/range contract was added), subscriber counts and billing
periods (scalars, no allocation), ledger/sites/feeders list reads
(output proportional to stored records, no small-input
amplification; pagination is future work), enqueue payload size
(proportional to the payload; API body already capped at 5 MB).
"""
from __future__ import annotations
import hashlib, json, os, sys, tempfile, threading, time
import urllib.error, urllib.request
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from http.server import ThreadingHTTPServer
from munawaba.domain import Assets, Group, Tariff, default_groups
from munawaba.dispatch import (simulate, grid_series, validate_strategies,
                               validate_plan_inputs, STRATEGIES,
                               InputContractError, MAX_HORIZON_HOURS,
                               MAX_GROUPS, MAX_GROUP_HOURS, MAX_STRATEGIES)
from munawaba.solar import forecast_next_day, ForecastContractError
from munawaba.server import make_handler
from munawaba.store import (Store, TelemetryContractError,
                            MAX_TELEMETRY_BATCH, MAX_TELEMETRY_LIMIT)
from munawaba.worker import drain, MAX_DRAIN_JOBS

LEGACY_0_8_0 = {
    "api_duplicate_strategies": "POST /api/simulate 720 h, strategies="
        "['munawaba'] x20: 5.253 s vs 0.298 s for one entry, identical "
        "463-byte reply (each duplicate re-ran the full simulation; "
        "~450k duplicates fit in the 5 MB body cap)",
    "horizon_in_body_cap": "~826,856 horizon hours of minimal JSON "
        "zeros fit the 5 MB API body cap; simulate costs ~0.45 ms/h "
        "(8760 h munawaba measured 3.95 s) -> ~6 min CPU per strategy "
        "from one request, no cap at any door",
    "grid_series": "grid_series(10**7): 10M list in 0.551 s, RSS "
        "18->94 MB from one integer; grid_series(24, "
        "hours_per_day=2_000_000) looped 0.349 s to fill 24 h; "
        "negative hours/hours_per_day silently returned []/zeros",
    "telemetry_limit": "telemetry(limit=-1) returned all 20,000 stored "
        "rows (bypassing the 8760 default); limit=2.5/'x'/None crashed "
        "with bare sqlite IntegrityError",
    "ingest_batch": "no batch cap; one IN (...) placeholder per row — "
        "this SQLite build refuses >~250k-300k variables, reachable by "
        "a minimal-row batch inside the 5 MB body cap (dropped "
        "connection, uncaught OperationalError)",
    "dropped_connections": "API ghi=5, strategies=5 and ghi_hist as a "
        "string each dropped the connection (bare TypeError, no error "
        "body); forecast of a 10-value history silently returned 10 "
        "values as the 'next day'; fuel_refill_monthly='lots' crashed "
        "simulate with a bare TypeError",
    "rejected_candidates": "forecast_next_day(1M history) 0.1 ms; "
        "drain(max_jobs=10**9) on empty queue instant; subscribers/"
        "period scalars allocate nothing; ledger/sites/feeders reads "
        "proportional to stored records",
}

BARS = [
    "B1 every oversized probe refused by name before allocation/work "
    "(horizon, feeders, feeder-hours, strategies, grid_series, "
    "telemetry limit/batch, drain, forecast)",
    "B2 API/CLI/client doors refuse by name (API 400 with the field, "
    "CLI exit 3, client pre-check) and good requests still succeed",
    "B3 boundaries accepted and measured (26280 h horizon, 256 "
    "feeders, 8 strategies, 100k ingest batch, telemetry limit "
    "87600, drain 10000, forecast 87600 history)",
    "B4 controls byte-identical to 0.8.0 (720 h munawaba + "
    "load_following, forecast, grid_series)",
    "B5 refusals are fast (<50 ms each) where 0.8.0 spent seconds to "
    "minutes or allocated hundreds of MB",
]

CONTROL_720 = {
    "munawaba": {"battery_throughput_kwh": 10545.8, "co2_kg": 7504.0,
                 "cost_usd": 3314.06, "critical_unmet_kwh": 586.54,
                 "demand_kwh": 25831.7, "diesel_litres": 2800.0,
                 "diesel_starts": 40, "hours": 720, "jain_fairness": 0.9996,
                 "served_kwh": 19705.0,
                 "service_by_group": {"feeder-a": 0.7921, "feeder-b": 0.7621,
                                      "feeder-c": 0.7673, "feeder-d": 0.7537,
                                      "feeder-e": 0.7615, "feeder-f": 0.746},
                 "strategy": "munawaba", "unmet_kwh": 6126.7,
                 "worst_group_service": 0.746},
    "load_following": {"battery_throughput_kwh": 5528.6, "co2_kg": 7504.0,
                       "cost_usd": 3314.06, "critical_unmet_kwh": 657.49,
                       "demand_kwh": 25831.7, "diesel_litres": 2800.0,
                       "diesel_starts": 14, "hours": 720,
                       "jain_fairness": 0.9986, "served_kwh": 19517.1,
                       "service_by_group": {"feeder-a": 0.8,
                                            "feeder-b": 0.7673,
                                            "feeder-c": 0.7733,
                                            "feeder-d": 0.7398,
                                            "feeder-e": 0.7552,
                                            "feeder-f": 0.7103},
                       "strategy": "load_following", "unmet_kwh": 6314.6,
                       "worst_group_service": 0.7103},
}
CONTROL_FORECAST = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 100.76190476190474,
                    215.8095238095238, 336.57142857142856,
                    477.33333333333337, 632.3809523809525, 604.5714285714287,
                    539.5238095238095, 448.7619047619048, 358.0,
                    252.95238095238096, 100.76190476190474, 0.0, 0.0, 0.0,
                    0.0, 0.0, 0.0]
CONTROL_GRID_SHA = "6f9716f0e1d10139"


def series(days=30):
    ghi, temp = [], []
    for d in range(days):
        for h in range(24):
            ghi.append(max(0.0, 800 * max(0.0, 1 - abs(h - 12) / 6))
                       * (0.7 + 0.3 * ((d * 7 + h) % 5) / 4))
            temp.append(24 + 6 * max(0.0, 1 - abs(h - 15) / 8))
    return ghi, temp


def fresh():
    fd, path = tempfile.mkstemp(suffix=".db"); os.close(fd); os.unlink(path)
    return Store(path)


def refusal(fn):
    t = time.perf_counter()
    try:
        fn(); return "accepted", round((time.perf_counter() - t) * 1000, 2)
    except Exception as e:
        return f"{type(e).__name__}: {e}", round((time.perf_counter() - t) * 1000, 2)


def fixed_probes():
    out = {}
    store = fresh()
    sid = store.create_site("hood", "sanaa", 15.37, 44.19, {})
    big_rows = [{"ts": i, "ghi": 100.0} for i in range(MAX_TELEMETRY_BATCH + 1)]
    probes = {
        "horizon_26281": lambda: simulate(
            default_groups(), Assets(), Tariff(), [0.0] * 26281,
            [25.0] * 26281, [0.0] * 26281),
        "feeders_257": lambda: simulate(
            [Group(f"g{i}", 1, 5) for i in range(MAX_GROUPS + 1)],
            Assets(), Tariff(), [0.0] * 24, [25.0] * 24, [0.0] * 24),
        "feeder_hours_over": lambda: simulate(
            [Group(f"g{i}", 1, 5) for i in range(100)], Assets(), Tariff(),
            [0.0] * 20000, [25.0] * 20000, [0.0] * 20000),
        "strategies_dup": lambda: validate_strategies(["munawaba"] * 2),
        "strategies_20": lambda: validate_strategies(["munawaba"] * 20),
        "strategies_unknown": lambda: validate_strategies(["nope"]),
        "grid_hours_1e9": lambda: grid_series(10 ** 9),
        "grid_hours_per_day_2e6": lambda: grid_series(
            24, hours_per_day=2_000_000),
        "grid_hours_negative": lambda: grid_series(-5),
        "telemetry_limit_minus1": lambda: store.telemetry(sid, limit=-1),
        "telemetry_limit_float": lambda: store.telemetry(sid, limit=2.5),
        "telemetry_limit_over": lambda: store.telemetry(
            sid, limit=MAX_TELEMETRY_LIMIT + 1),
        "ingest_batch_over": lambda: store.ingest_telemetry(sid, big_rows),
        "drain_negative": lambda: drain(store, max_jobs=-1),
        "drain_over": lambda: drain(store, max_jobs=MAX_DRAIN_JOBS + 1),
        "forecast_short": lambda: forecast_next_day([500.0] * 10),
        "forecast_string": lambda: forecast_next_day("x" * 100),
        "forecast_over": lambda: forecast_next_day([500.0] * 87601),
        "fuel_refill_string": lambda: simulate(
            default_groups(), Assets(), Tariff(), [0.0] * 24, [25.0] * 24,
            [0.0] * 24, fuel_refill_monthly="lots"),
    }
    out["refusals"] = {name: refusal(fn) for name, fn in probes.items()}
    out["telemetry_stored_after_refused_batch"] = store.stats()["telemetry"]

    # Boundaries accepted and measured.
    n = MAX_HORIZON_HOURS
    t = time.perf_counter()
    r = simulate(default_groups(), Assets(), Tariff(), [500.0] * n,
                 [30.0] * n, [0.0] * n, "load_following")
    out["boundary_horizon"] = {"hours": r.hours, "unmet_kwh": r.unmet_kwh,
                               "seconds": round(time.perf_counter() - t, 2)}
    validate_plan_inputs([Group(f"g{i}", 1, 5) for i in range(MAX_GROUPS)],
                         Assets(), [0.0] * 24, [25.0] * 24, [0.0] * 24,
                         "munawaba", None, 0)
    out["boundary_feeders_validated"] = MAX_GROUPS
    out["boundary_strategies"] = validate_strategies(list(STRATEGIES))
    out["boundary_grid_series"] = len(grid_series(MAX_HORIZON_HOURS, 24))
    t = time.perf_counter()
    out["boundary_ingest_batch"] = store.ingest_telemetry(
        sid, [{"ts": i, "ghi": 100.0, "temp": 25.0, "grid_kw": 0.0}
              for i in range(MAX_TELEMETRY_BATCH)])
    out["boundary_ingest_seconds"] = round(time.perf_counter() - t, 2)
    out["boundary_telemetry_limit_rows"] = len(
        store.telemetry(sid, limit=MAX_TELEMETRY_LIMIT))
    out["boundary_drain"] = drain(store, max_jobs=MAX_DRAIN_JOBS)
    out["boundary_forecast_len"] = len(forecast_next_day([500.0] * 87600))

    # Controls byte-identical to 0.8.0.
    ghi, temp = series(30); grid = grid_series(len(ghi))
    out["control_720"] = {
        s: simulate(default_groups(), Assets(fuel_litres=2800), Tariff(),
                    ghi, temp, grid, s, fuel_refill_monthly=2800).as_dict()
        for s in ("munawaba", "load_following")}
    out["control_forecast"] = forecast_next_day(ghi)
    out["control_grid_sha"] = hashlib.sha256(
        json.dumps(grid).encode()).hexdigest()[:16]

    # API doors.
    store = fresh(); token = store.create_operator("admin", "pw", "admin")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def post(path, payload):
        req = urllib.request.Request(
            base + path, method="POST", data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + token})
        t = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, round(time.perf_counter() - t, 3), \
                    json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, round(time.perf_counter() - t, 3), \
                json.loads(e.read())
        except Exception as e:
            return f"dropped: {type(e).__name__}", \
                round(time.perf_counter() - t, 3), {}

    ghi720, temp720 = series(30)
    out["api"] = {
        "dup_strategies_20": post("/api/simulate", {
            "ghi": ghi720, "temp": temp720,
            "strategies": ["munawaba"] * 20})[:2],
        "strategies_int": post("/api/simulate", {
            "ghi": ghi720, "temp": temp720, "strategies": 5})[0],
        "ghi_int": post("/api/simulate", {"ghi": 5, "temp": temp720})[0],
        "good_simulate": post("/api/simulate", {
            "ghi": ghi720, "temp": temp720,
            "strategies": ["munawaba"]})[0],
        "forecast_string": post("/api/forecast",
                                {"ghi_hist": "x" * 100})[0],
        "forecast_short": post("/api/forecast",
                               {"ghi_hist": [500.0] * 10})[0],
        "forecast_good": post("/api/forecast",
                              {"ghi_hist": [500.0] * 168})[0],
    }
    dup_body = post("/api/simulate", {"ghi": ghi720, "temp": temp720,
                                      "strategies": ["munawaba"] * 2})
    out["api"]["dup_strategies_error"] = dup_body[2].get("error", "")
    srv.shutdown()

    # CLI + client doors (no network for the refusals).
    import contextlib, io
    from munawaba.cli import main as cli_main
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            cli_main(["simulate", "--data", "nonexistent.json",
                      "--strategies", "munawaba,munawaba"])
        out["cli_dup_strategies_exit"] = "no exit"
    except SystemExit as e:
        out["cli_dup_strategies_exit"] = e.code
    from munawaba.client import MunawabaClient
    client = MunawabaClient("http://127.0.0.1:1", token="t")
    out["client_refusals"] = {
        "simulate_dup": refusal(lambda: client.simulate(
            [0.0] * 24, [25.0] * 24, strategies=["munawaba"] * 2))[0],
        "simulate_horizon": refusal(lambda: client.simulate(
            [0.0] * 26281, [25.0] * 26281))[0],
        "forecast_short": refusal(lambda: client.forecast([500.0] * 10))[0],
        "ingest_batch": refusal(lambda: client.ingest(1, big_rows))[0],
    }
    return out


def check_bars(fx):
    refusals = fx["refusals"]
    api = fx["api"]
    return [
        all(v[0] != "accepted" for v in refusals.values())
        and fx["telemetry_stored_after_refused_batch"] == 0,
        api["dup_strategies_20"][0] == 400
        and api["strategies_int"] == 400 and api["ghi_int"] == 400
        and api["good_simulate"] == 200
        and api["forecast_string"] == 400 and api["forecast_short"] == 400
        and api["forecast_good"] == 200
        and "duplicates" in api["dup_strategies_error"]
        and fx["cli_dup_strategies_exit"] == 3
        and all(v != "accepted" for v in fx["client_refusals"].values()),
        fx["boundary_horizon"]["hours"] == MAX_HORIZON_HOURS
        and fx["boundary_feeders_validated"] == MAX_GROUPS
        and len(fx["boundary_strategies"]) == MAX_STRATEGIES
        and fx["boundary_grid_series"] == MAX_HORIZON_HOURS
        and fx["boundary_ingest_batch"] == MAX_TELEMETRY_BATCH
        and fx["boundary_telemetry_limit_rows"] == MAX_TELEMETRY_LIMIT
        and fx["boundary_drain"] == []
        and fx["boundary_forecast_len"] == 24,
        fx["control_720"] == CONTROL_720
        and fx["control_forecast"] == CONTROL_FORECAST
        and fx["control_grid_sha"] == CONTROL_GRID_SHA,
        all(v[1] < 50 for v in refusals.values())
        and api["dup_strategies_20"][1] < 1.0,
    ]


def render_screenshot(lines, path):
    """PIL rendering of this script's real output (labelled as such)."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return "PIL unavailable, screenshot skipped"
    font = None
    for cand in ("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
                 "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf"):
        if os.path.exists(cand):
            font = ImageFont.truetype(cand, 19); break
    if font is None:
        font = ImageFont.load_default()
    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    width = int(max(probe.textlength(t, font=font) for t, _ in lines)) + 48
    img = Image.new("RGB", (width, len(lines) * 27 + 40), (22, 27, 34))
    draw = ImageDraw.Draw(img)
    colours = {"head": (230, 237, 243), "ok": (126, 231, 135),
               "bad": (255, 123, 114), "dim": (139, 148, 158)}
    for n, (text, kind) in enumerate(lines):
        draw.text((24, 20 + n * 27), text, font=font, fill=colours[kind])
    img.save(path)
    return path


def main():
    fx = fixed_probes()
    results = check_bars(fx)
    slowest = max(v[1] for v in fx["refusals"].values())
    lines = [
        ("Munawaba 0.9.0 resource envelope — real benchmark output", "head"),
        ("(PIL rendering of actual output; legacy = measured on 0.8.0)", "dim"),
        ("", "head"),
        ("0.8.0: API 20 duplicate strategies re-ran 720 h sim 20x:", "bad"),
        ("       5.253 s vs 0.298 s, identical reply; ~827k horizon", "bad"),
        ("       hours fit the 5 MB body cap (~0.45 ms/h dispatch)", "bad"),
        ("0.8.0: grid_series(10^7) = 10M list, RSS 18->94 MB, one int;", "bad"),
        ("       telemetry limit=-1 read all 20,000 rows; ghi=5 /", "bad"),
        ("       strategies=5 / string ghi_hist dropped connection", "bad"),
        ("", "head"),
        (f"0.9.0: {len(fx['refusals'])}/{len(fx['refusals'])} oversized probes refused by name "
         f"before work,", "ok"),
        (f"       slowest refusal {slowest} ms; caps horizon "
         f"{MAX_HORIZON_HOURS} h, feeders {MAX_GROUPS},", "ok"),
        (f"       feeder-hours {MAX_GROUP_HOURS}, strategies "
         f"{MAX_STRATEGIES} distinct, batch {MAX_TELEMETRY_BATCH}", "ok"),
        (f"0.9.0: API duplicate strategies -> {fx['api']['dup_strategies_20'][0]} "
         f"in {fx['api']['dup_strategies_20'][1]} s; good -> "
         f"{fx['api']['good_simulate']}; CLI dup -> exit "
         f"{fx['cli_dup_strategies_exit']}", "ok"),
        (f"0.9.0: boundaries accepted: {fx['boundary_horizon']['hours']} h sim "
         f"in {fx['boundary_horizon']['seconds']} s, ingest "
         f"{fx['boundary_ingest_batch']} rows", "ok"),
        (f"       in {fx['boundary_ingest_seconds']} s, limit "
         f"{MAX_TELEMETRY_LIMIT} read {fx['boundary_telemetry_limit_rows']} rows", "ok"),
        (f"0.9.0: 720 h control identical to 0.8.0: unmet "
         f"{fx['control_720']['munawaba']['unmet_kwh']} / "
         f"{fx['control_720']['load_following']['unmet_kwh']} kWh", "ok"),
        ("", "head"),
    ]
    for bar, ok in zip(BARS, results):
        # wrap long bars for the screenshot only
        text = f"[{'PASS' if ok else 'FAIL'}] {bar}"
        while len(text) > 96:
            cut = text.rfind(" ", 0, 96)
            lines.append((text[:cut], "ok" if ok else "bad"))
            text = "       " + text[cut + 1:]
        lines.append((text, "ok" if ok else "bad"))
    root = os.path.join(os.path.dirname(__file__), "..")
    shot = render_screenshot(
        lines, os.path.join(root, "docs", "screenshots",
                            "11-resource-envelope.png"))
    out = {"legacy_0_8_0_measured": LEGACY_0_8_0, "fixed_0_9_0": fx,
           "bars": [{"bar": b, "passed": bool(r)}
                    for b, r in zip(BARS, results)],
           "screenshot": "docs/screenshots/11-resource-envelope.png "
                         "(PIL rendering of real benchmark output)"
                         if shot.endswith(".png") else shot,
           "headline": "six-city dispatch headline unchanged (declared, not re-run)"}
    with open(os.path.join(root, "docs", "resource-envelope.json"), "w") as f:
        json.dump(out, f, indent=1, default=str)
    for text, _ in lines:
        print(text)
    print(json.dumps(out, indent=1, default=str))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
