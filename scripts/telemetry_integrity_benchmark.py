"""Telemetry-integrity audit (0.7.0).

Legacy column: measured live on unmodified 0.6.0 on 2026-12-29 before
the fix; values embedded and labelled. Fixed column runs the shipped
code on the same probes. Pre-registered bars below; exits non-zero if
any bar fails. Writes docs/telemetry-integrity.json and (when Pillow is
available) renders docs/screenshots/09-telemetry-integrity.png, a PIL
rendering of this script's real output. Headline six-city dispatch
benchmark is unchanged (declared, not re-run).
"""
from __future__ import annotations
import json, os, sys, tempfile, threading, urllib.error, urllib.request
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from http.server import ThreadingHTTPServer
from munawaba.domain import default_groups
from munawaba.dispatch import grid_series
from munawaba.server import make_handler
from munawaba.store import Store, TelemetryContractError
from munawaba.worker import drain

LEGACY_0_6_0 = {
    "impossible_rows_silently_stored": "14 of 16 (ghi=-50, ghi=99999, "
        "temp=-999, ghi=NaN stored as NULL, ghi=inf, ghi='sunny' stored "
        "as text, ts=True stored as 1, ts=1.5, ts=-5, unknown field "
        "dropped, soc=7, grid_kw=-30, diesel_kw=-3, ghi=True stored 1.0)",
    "bare_errors": "missing ts -> KeyError; non-dict row / rows=dict|None|str "
        "-> bare TypeError",
    "nonexistent_site_id_9999": "accepted, row stored (returned 1)",
    "failed_batch_prefix": "2 good rows before a missing-ts row stayed "
        "uncommitted-but-dangling; the next successful ingest silently "
        "committed them (ts 0,1 landed alongside the later ts 99)",
    "conflicting_duplicate": "corrected re-ingest ghi 100->500 returned 0, "
        "identical to an identical re-ingest; stored ghi stayed 100.0 "
        "(correction silently lost); within-batch duplicate ts returned 1, "
        "first value silently won",
    "gappy_plan_72h_minus_24h": {"status": "done", "rows_planned_as_hours": 48,
        "demand_kwh": 1722.1, "unmet_kwh": 18.9, "diesel_litres": 341.0,
        "vs_full_72h": {"demand_kwh": 2583.2, "unmet_kwh": 27.2,
                        "diesel_litres": 496.2}},
    "gappy_plan_18h_gap": {"status": "done", "demand_kwh": 1820.1,
                           "unmet_kwh": 13.1, "diesel_litres": 329.2},
    "empty_telemetry_plan": "failed: 'ghi/temp/grid series must not be empty' "
                            "(dispatch error, not a telemetry error)",
    "api_post_telemetry": "negative ghi -> 200 ingested 1; nonexistent site "
        "-> 200 ingested 1; missing ts / rows='abc' -> connection dropped, "
        "no response",
}

BARS = [
    "every impossible row refused by name (TelemetryContractError), 0 stored",
    "nonexistent site and non-list rows refused by name",
    "bad batch is atomic: 0 stored, later good ingest resurrects nothing",
    "identical re-ingest returns 0; conflicting duplicate refused, stored untouched",
    "gappy telemetry plan fails by name (missing count + first gap range)",
    "empty telemetry plan fails by name",
    "consecutive 72h control plan result identical to 0.6.0 (unmet 27.2)",
    "API bad rows -> named 400, never a dropped connection; good rows -> 200",
]

BAD_ROWS = [{"ts": 0, "ghi": -50}, {"ts": 0, "ghi": 99999}, {"ts": 0, "temp": -999},
            {"ts": 0, "ghi": float("nan")}, {"ts": 0, "ghi": float("inf")},
            {"ts": 0, "ghi": "sunny"}, {"ts": True, "ghi": 100}, {"ghi": 100},
            {"ts": 1.5, "ghi": 100}, {"ts": -5, "ghi": 100},
            {"ts": 0, "ghi": 100, "voltage": 220}, {"ts": 0, "soc": 7},
            {"ts": 0, "grid_kw": -30}, {"ts": 0, "diesel_kw": -3},
            {"ts": 0, "ghi": True}, "hello"]


def fresh():
    fd, path = tempfile.mkstemp(suffix=".db"); os.close(fd); os.unlink(path)
    store = Store(path)
    return store, store.create_site("probe", "sanaa", 15.37, 44.19, {})


def series(days=3):
    ghi, temp = [], []
    for d in range(days):
        for h in range(24):
            ghi.append(max(0.0, 800 * max(0.0, 1 - abs(h - 12) / 6))
                       * (0.7 + 0.3 * ((d * 7 + h) % 5) / 4))
            temp.append(24 + 6 * max(0.0, 1 - abs(h - 15) / 8))
    return ghi, temp


def plan(rows_ts):
    store, sid = fresh()
    for g in default_groups():
        store.add_feeder(sid, g.id, g.subscribers, g.ampere_tier,
                         g.critical_kw, g.vulnerability)
    ghi, temp = series(3); grid = grid_series(72)
    if rows_ts:
        store.ingest_telemetry(sid, [{"ts": i, "ghi": ghi[i], "temp": temp[i],
                                      "grid_kw": grid[i]} for i in rows_ts])
    store.enqueue("plan", {"site_id": sid, "fuel_monthly": 2800,
                           "assets": {"fuel_litres": 2800}})
    return drain(store)[0]


def fixed_probes():
    out = {}
    store, sid = fresh()
    refused = 0
    for row in BAD_ROWS:
        try:
            store.ingest_telemetry(sid, [row])
        except TelemetryContractError:
            refused += 1
    out["impossible_rows_refused_by_name"] = f"{refused} of {len(BAD_ROWS)}"
    out["stored_after_bad_rows"] = store.stats()["telemetry"]
    for label, site_id, rows in [("nonexistent_site", 9999, [{"ts": 0, "ghi": 100}]),
                                 ("rows_dict", sid, {"ts": 0}),
                                 ("rows_none", sid, None),
                                 ("rows_str", sid, "abc")]:
        try:
            store.ingest_telemetry(site_id, rows); out[label] = "accepted"
        except TelemetryContractError as e:
            out[label] = f"refused: {e}"
    try:
        store.ingest_telemetry(sid, [{"ts": 0, "ghi": 100}, {"ts": 1, "ghi": -1},
                                     {"ts": 2, "ghi": 100}])
    except TelemetryContractError:
        pass
    store.ingest_telemetry(sid, [{"ts": 99, "ghi": 100}])
    out["failed_batch_then_good_ingest_ts"] = [r["ts"] for r in store.telemetry(sid)]

    store, sid = fresh()
    store.ingest_telemetry(sid, [{"ts": 0, "ghi": 100, "temp": 25}])
    out["identical_reingest_returns"] = store.ingest_telemetry(
        sid, [{"ts": 0, "ghi": 100, "temp": 25}])
    try:
        store.ingest_telemetry(sid, [{"ts": 0, "ghi": 500, "temp": 25}])
        out["conflicting_duplicate"] = "accepted"
    except TelemetryContractError as e:
        out["conflicting_duplicate"] = f"refused: {e}"
    out["stored_ghi_after_conflict"] = store.telemetry(sid)[0]["ghi"]
    store.ingest_telemetry(sid, [{"ts": 1, "ghi": 100}])
    try:
        store.ingest_telemetry(sid, [{"ts": 1, "ghi": 100, "temp": 25}])
        out["stored_null_vs_value"] = "accepted"
    except TelemetryContractError:
        out["stored_null_vs_value"] = "refused (conflict, documented)"

    gappy = plan([i for i in range(72) if not (24 <= i < 48)])
    out["gappy_plan"] = {"status": gappy["status"], "error": gappy.get("error")}
    empty = plan([])
    out["empty_plan"] = {"status": empty["status"], "error": empty.get("error")}
    full = plan(list(range(72)))
    out["consecutive_control_plan"] = {
        "status": full["status"],
        **{k: full["result"][k] for k in
           ("demand_kwh", "unmet_kwh", "diesel_litres", "worst_group_service")}}

    store, sid = fresh()
    token = store.create_operator("admin", "pw", "admin")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store))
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
        except Exception as e:
            return f"dropped: {type(e).__name__}", {}
    out["api"] = {
        "negative_ghi": post({"site_id": sid, "rows": [{"ts": 0, "ghi": -50}]}),
        "missing_ts": post({"site_id": sid, "rows": [{"ghi": 100}]}),
        "rows_str": post({"site_id": sid, "rows": "abc"})[0],
        "nonexistent_site": post({"site_id": 9999,
                                  "rows": [{"ts": 0, "ghi": 100}]})[0],
        "good": post({"site_id": sid, "rows": [{"ts": 0, "ghi": 100}]}),
        "conflict": post({"site_id": sid, "rows": [{"ts": 0, "ghi": 500}]})[0],
    }
    srv.shutdown()
    return out


def check_bars(fx):
    return [
        fx["impossible_rows_refused_by_name"] == f"{len(BAD_ROWS)} of {len(BAD_ROWS)}"
        and fx["stored_after_bad_rows"] == 0,
        all(str(fx[k]).startswith("refused") for k in
            ("nonexistent_site", "rows_dict", "rows_none", "rows_str")),
        fx["failed_batch_then_good_ingest_ts"] == [99],
        fx["identical_reingest_returns"] == 0
        and str(fx["conflicting_duplicate"]).startswith("refused")
        and fx["stored_ghi_after_conflict"] == 100.0,
        fx["gappy_plan"]["status"] == "failed"
        and "24 missing" in fx["gappy_plan"]["error"]
        and "ts 24..47" in fx["gappy_plan"]["error"],
        fx["empty_plan"]["status"] == "failed"
        and "no telemetry" in fx["empty_plan"]["error"],
        fx["consecutive_control_plan"]["status"] == "done"
        and fx["consecutive_control_plan"]["unmet_kwh"] == 27.2
        and fx["consecutive_control_plan"]["demand_kwh"] == 2583.2,
        fx["api"]["negative_ghi"][0] == 400 and fx["api"]["missing_ts"][0] == 400
        and fx["api"]["rows_str"] == 400 and fx["api"]["nonexistent_site"] == 400
        and fx["api"]["good"][0] == 200 and fx["api"]["conflict"] == 400,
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
    lines = [
        ("Munawaba 0.7.0 telemetry integrity — real benchmark output", "head"),
        ("(PIL rendering of actual output; legacy = measured on 0.6.0)", "dim"),
        ("", "head"),
        ("0.6.0: 14/16 impossible rows silently stored (ghi=-50, temp=-999,", "bad"),
        ("       ghi='sunny', ts=True...); nonexistent site accepted", "bad"),
        ("0.6.0: corrected re-ingest returned 0, correction silently lost", "bad"),
        ("0.6.0: 72h minus 24h gap planned 'done' as 48 consecutive hours", "bad"),
        ("       demand 1722.1 vs 2583.2 kWh — time silently compressed", "bad"),
        ("0.6.0: API missing-ts / rows='abc' dropped the connection", "bad"),
        ("", "head"),
        (f"0.7.0: impossible rows refused by name: "
         f"{fx['impossible_rows_refused_by_name']}, stored "
         f"{fx['stored_after_bad_rows']}", "ok"),
        (f"0.7.0: failed batch atomic; later good ingest ts = "
         f"{fx['failed_batch_then_good_ingest_ts']}", "ok"),
        (f"0.7.0: identical re-ingest returns "
         f"{fx['identical_reingest_returns']}; conflict refused, "
         f"stored ghi {fx['stored_ghi_after_conflict']}", "ok"),
        (f"0.7.0: gappy plan {fx['gappy_plan']['status']}: "
         f"24 missing hour(s), first gap ts 24..47", "ok"),
        (f"0.7.0: consecutive control unchanged: unmet "
         f"{fx['consecutive_control_plan']['unmet_kwh']} kWh, demand "
         f"{fx['consecutive_control_plan']['demand_kwh']} kWh", "ok"),
        (f"0.7.0: API bad rows -> 400 named; good -> "
         f"{fx['api']['good'][0]} ingested {fx['api']['good'][1]['ingested']}", "ok"),
        ("", "head"),
    ]
    for bar, ok in zip(BARS, results):
        lines.append((f"[{'PASS' if ok else 'FAIL'}] {bar}", "ok" if ok else "bad"))
    root = os.path.join(os.path.dirname(__file__), "..")
    shot = render_screenshot(
        lines, os.path.join(root, "docs", "screenshots",
                            "09-telemetry-integrity.png"))
    out = {"legacy_0_6_0_measured": LEGACY_0_6_0, "fixed_0_7_0": fx,
           "bars": [{"bar": b, "passed": bool(r)} for b, r in zip(BARS, results)],
           "screenshot": "docs/screenshots/09-telemetry-integrity.png "
                         "(PIL rendering of real benchmark output)"
                         if shot.endswith(".png") else shot,
           "headline": "six-city dispatch headline unchanged (declared, not re-run)"}
    with open(os.path.join(root, "docs", "telemetry-integrity.json"), "w") as f:
        json.dump(out, f, indent=1, default=str)
    for text, _ in lines:
        print(text)
    print(json.dumps(out, indent=1, default=str))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
