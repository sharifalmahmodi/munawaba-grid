"""Master-data integrity audit (0.8.0).

Legacy column: measured live on unmodified 0.7.0 on 2026-12-30 before
the fix; values embedded and labelled. Fixed column runs the shipped
code on the same probes. Pre-registered bars below; exits non-zero if
any bar fails. Writes docs/master-data-integrity.json and (when Pillow
is available) renders docs/screenshots/10-master-data-integrity.png, a
PIL rendering of this script's real output. Headline six-city dispatch
benchmark is unchanged (declared, not re-run).

The gap: site/feeder master data — the config that decides who is
billed how much and who gets power first — had no contract at all,
while telemetry (0.7.0), billing payloads (0.4.0) and plan inputs
(0.3.0) were all refused by name when impossible. add_feeder used
INSERT OR REPLACE, so re-adding a feeder silently overwrote its
subscribers/tier; the next monthly bill simply charged the new
amounts. Orphan feeders for nonexistent sites were stored and never
billed or planned. The fix refuses impossible/conflicting master data
by name (MasterDataContractError; API 400), keeps identical re-adds
idempotent, and adds an explicit, audited update_feeder correction
path (POST /api/feeders/update) so legitimate growth is a deliberate
act, never a silent overwrite.
"""
from __future__ import annotations
import json, os, sys, tempfile, threading, urllib.error, urllib.request
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from http.server import ThreadingHTTPServer
from munawaba.domain import default_groups
from munawaba.server import make_handler
from munawaba.store import Store, MasterDataContractError
from munawaba.worker import drain

LEGACY_0_7_0 = {
    "impossible_feeders_silently_stored": "23 of 23 (orphan site_id 9999, "
        "site_id '1'/True, empty/int/padded feeder_key, subscribers "
        "0/-3/2.5/True/'many'/10^9, ampere_tier 0/-5/NaN/inf/True/'5A', "
        "critical_kw -1/NaN, vulnerability -1/1000/NaN)",
    "impossible_sites_silently_stored": "12 of 12 (name ''/123/None, city 42, "
        "lat 999/NaN/'north'/True, lon -999, config list/str/None)",
    "silent_overwrite_billing": {
        "before": "feeder-a 24 subscribers x 5A; 2026-12 bill total "
                  "charged 10700.48",
        "overwrite": "add_feeder('feeder-a', 240, 15) accepted silently "
                     "(INSERT OR REPLACE; row id changed)",
        "after": "2027-01 bill total charged 13693.28 (+2992.80, +28.0%) "
                 "with no warning anywhere"},
    "api": "POST /api/sites lat=999 -> 201; POST /api/feeders orphan "
           "site + subscribers -3 + tier -5 -> 201; tier NaN -> 201",
}

BARS = [
    "B1 every impossible feeder refused by name (MasterDataContractError), 0 stored",
    "B2 every impossible site refused by name, 0 stored",
    "B3 identical feeder re-add idempotent (created=False); conflicting "
    "re-add refused, stored feeder unchanged",
    "B4 explicit update_feeder applies a validated correction and audits it; "
    "invalid/nonexistent updates refused, stored feeder unchanged",
    "B5 billing control identical to 0.7.0 (10700.48) in both periods "
    "despite the refused overwrite attempt",
    "B6 valid edge controls still accepted (vulnerability 0, tier 63A, "
    "1 subscriber, lat/lon bounds, nested config)",
    "B7 API: bad site/feeder/update -> named 400; good -> 201, identical "
    "re-add -> 200, explicit update -> 200",
]

# (label, site_id_or_None_for_probe_site, key, subscribers, tier, critical, vuln)
BAD_FEEDERS = [
    ("orphan site 9999", 9999, "f-orphan", 10, 5, 0, 1.0),
    ("site_id str", "1", "f-sidstr", 10, 5, 0, 1.0),
    ("site_id bool", True, "f-sidbool", 10, 5, 0, 1.0),
    ("empty key", None, "", 10, 5, 0, 1.0),
    ("key int", None, 123, 10, 5, 0, 1.0),
    ("key padded", None, " feeder-x ", 10, 5, 0, 1.0),
    ("subs 0", None, "f-sub0", 0, 5, 0, 1.0),
    ("subs -3", None, "f-subneg", -3, 5, 0, 1.0),
    ("subs 2.5", None, "f-subfrac", 2.5, 5, 0, 1.0),
    ("subs True", None, "f-subbool", True, 5, 0, 1.0),
    ("subs 'many'", None, "f-substr", "many", 5, 0, 1.0),
    ("subs 10^9", None, "f-subhuge", 10 ** 9, 5, 0, 1.0),
    ("tier 0", None, "f-tier0", 10, 0, 0, 1.0),
    ("tier -5", None, "f-tierneg", 10, -5, 0, 1.0),
    ("tier NaN", None, "f-tiernan", 10, float("nan"), 0, 1.0),
    ("tier inf", None, "f-tierinf", 10, float("inf"), 0, 1.0),
    ("tier True", None, "f-tierbool", 10, True, 0, 1.0),
    ("tier '5A'", None, "f-tierstr", 10, "5A", 0, 1.0),
    ("critical -1", None, "f-critneg", 10, 5, -1, 1.0),
    ("critical NaN", None, "f-critnan", 10, 5, float("nan"), 1.0),
    ("vuln -1", None, "f-vulnneg", 10, 5, 0, -1),
    ("vuln 1000", None, "f-vulnhuge", 10, 5, 0, 1000),
    ("vuln NaN", None, "f-vulnnan", 10, 5, 0, float("nan")),
]

BAD_SITES = [
    ("name empty", ("", "sanaa", 15, 44, {})),
    ("name int", (123, "sanaa", 15, 44, {})),
    ("name None", (None, "sanaa", 15, 44, {})),
    ("city int", ("x", 42, 15, 44, {})),
    ("lat 999", ("x", "sanaa", 999, 44, {})),
    ("lon -999", ("x", "sanaa", 15, -999, {})),
    ("lat NaN", ("x", "sanaa", float("nan"), 44, {})),
    ("lat 'north'", ("x", "sanaa", "north", 44, {})),
    ("lat True", ("x", "sanaa", True, 44, {})),
    ("config list", ("x", "sanaa", 15, 44, [1, 2])),
    ("config str", ("x", "sanaa", 15, 44, "cfg")),
    ("config None", ("x", "sanaa", 15, 44, None)),
]


def fresh():
    fd, path = tempfile.mkstemp(suffix=".db"); os.close(fd); os.unlink(path)
    return Store(path)


def neighborhood(store):
    sid = store.create_site("hood", "sanaa", 15.37, 44.19, {})
    for g in default_groups():
        store.add_feeder(sid, g.id, g.subscribers, g.ampere_tier,
                         g.critical_kw, g.vulnerability)
    return sid


def bill_total(store, sid, period):
    before = len(store.ledger_entries())
    store.enqueue("billing", {"site_id": sid, "period": period,
                              "kwh_by_feeder": {g.id: 3000
                                                for g in default_groups()}})
    result = drain(store)[0]
    total = -sum(e["amount"] for e in store.ledger_entries()[before:])
    return result["status"], round(total, 2)


def fixed_probes():
    out = {}
    store = fresh()
    sid = store.create_site("probe", "sanaa", 15.37, 44.19, {})
    refused = 0
    for _label, site_id, key, subs, tier, crit, vuln in BAD_FEEDERS:
        try:
            store.add_feeder(sid if site_id is None else site_id,
                             key, subs, tier, crit, vuln)
        except MasterDataContractError:
            refused += 1
    out["impossible_feeders_refused_by_name"] = f"{refused} of {len(BAD_FEEDERS)}"
    out["feeders_stored_after_bad"] = store.stats()["feeders"]

    store = fresh()
    refused = 0
    for _label, args in BAD_SITES:
        try:
            store.create_site(*args)
        except MasterDataContractError:
            refused += 1
    out["impossible_sites_refused_by_name"] = f"{refused} of {len(BAD_SITES)}"
    out["sites_stored_after_bad"] = store.stats()["sites"]

    # Billing control + silent-overwrite attempt (same numbers as legacy).
    store = fresh(); sid = neighborhood(store)
    out["bill_2026_12"] = bill_total(store, sid, "2026-12")
    feeder_a_before = [f for f in store.feeders(sid)
                       if f["feeder_key"] == "feeder-a"][0]
    try:
        store.add_feeder(sid, "feeder-a", 240, 15, critical_kw=1.5,
                         vulnerability=1.4)
        out["conflicting_readd"] = "accepted"
    except MasterDataContractError as e:
        out["conflicting_readd"] = f"refused: {e}"
    feeder_a_after = [f for f in store.feeders(sid)
                      if f["feeder_key"] == "feeder-a"][0]
    out["feeder_a_unchanged"] = feeder_a_before == feeder_a_after
    out["identical_readd_created"] = store.add_feeder(
        sid, "feeder-b", 22, 5, critical_kw=0.0, vulnerability=1.3)
    out["feeder_count_after_readds"] = store.stats()["feeders"]
    out["bill_2027_01"] = bill_total(store, sid, "2027-01")

    # Explicit correction path.
    store = fresh(); sid = neighborhood(store)
    out["update_applied"] = store.update_feeder(
        sid, "feeder-a", 25, 5, critical_kw=1.5, vulnerability=1.4)
    updated = [f for f in store.feeders(sid)
               if f["feeder_key"] == "feeder-a"][0]
    out["feeder_a_subscribers_after_update"] = updated["subscribers"]
    audit_rows = store.db.execute(
        "SELECT actor, action, detail FROM audit").fetchall()
    out["update_audited"] = any(r["action"] == "update_feeder"
                                for r in audit_rows)
    for label, args in [("invalid_update", (sid, "feeder-a", 25, -5)),
                        ("nonexistent_feeder", (sid, "feeder-z", 10, 5)),
                        ("nonexistent_site", (9999, "feeder-a", 10, 5))]:
        try:
            store.update_feeder(*args); out[label] = "accepted"
        except MasterDataContractError as e:
            out[label] = f"refused: {e}"
    out["feeder_a_unchanged_after_bad_updates"] = (
        [f for f in store.feeders(sid) if f["feeder_key"] == "feeder-a"][0]
        == updated)
    out["identical_update_returns"] = store.update_feeder(
        sid, "feeder-a", 25, 5, critical_kw=1.5, vulnerability=1.4)

    # Valid edge controls must still be accepted.
    store = fresh()
    edge_sid = store.create_site("edge", "", -90, 180,
                                 {"nested": {"a": [1, 2]}})
    out["edge_feeder_created"] = store.add_feeder(
        edge_sid, "only", 1, 63, critical_kw=0, vulnerability=0)
    out["edge_site_id"] = edge_sid

    # API surface.
    store = fresh(); token = store.create_operator("admin", "pw", "admin")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def post(path, payload):
        r = urllib.request.Request(
            base + path, method="POST", data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + token})
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
        except Exception as e:
            return f"dropped: {type(e).__name__}", {}

    good_site = post("/api/sites", {"name": "hood", "city": "sanaa",
                                   "lat": 15.37, "lon": 44.19})
    api_sid = good_site[1].get("site_id")
    feeder = {"site_id": api_sid, "feeder_key": "feeder-a",
              "subscribers": 24, "ampere_tier": 5, "critical_kw": 1.5,
              "vulnerability": 1.4}
    out["api"] = {
        "bad_site_lat_999": post("/api/sites", {"name": "x", "lat": 999,
                                               "lon": 44})[0],
        "good_site": good_site[0],
        "orphan_feeder": post("/api/feeders",
                              {**feeder, "site_id": 9999})[0],
        "negative_subscribers": post("/api/feeders",
                                     {**feeder, "subscribers": -3})[0],
        "nan_tier": post("/api/feeders",
                         {**feeder, "ampere_tier": float("nan")})[0],
        "good_feeder": post("/api/feeders", feeder),
        "identical_readd": post("/api/feeders", feeder),
        "conflicting_readd": post("/api/feeders",
                                  {**feeder, "subscribers": 240,
                                   "ampere_tier": 15})[0],
        "explicit_update": post("/api/feeders/update",
                                {**feeder, "subscribers": 25}),
        "bad_update": post("/api/feeders/update",
                           {**feeder, "ampere_tier": -5})[0],
    }
    srv.shutdown()
    return out


def check_bars(fx):
    api = fx["api"]
    return [
        fx["impossible_feeders_refused_by_name"] == f"{len(BAD_FEEDERS)} of {len(BAD_FEEDERS)}"
        and fx["feeders_stored_after_bad"] == 0,
        fx["impossible_sites_refused_by_name"] == f"{len(BAD_SITES)} of {len(BAD_SITES)}"
        and fx["sites_stored_after_bad"] == 0,
        str(fx["conflicting_readd"]).startswith("refused")
        and fx["feeder_a_unchanged"] is True
        and fx["identical_readd_created"] is False
        and fx["feeder_count_after_readds"] == 6,
        fx["update_applied"] is True
        and fx["feeder_a_subscribers_after_update"] == 25
        and fx["update_audited"] is True
        and all(str(fx[k]).startswith("refused") for k in
                ("invalid_update", "nonexistent_feeder", "nonexistent_site"))
        and fx["feeder_a_unchanged_after_bad_updates"] is True
        and fx["identical_update_returns"] is False,
        fx["bill_2026_12"] == ("done", 10700.48)
        and fx["bill_2027_01"] == ("done", 10700.48),
        fx["edge_feeder_created"] is True and isinstance(fx["edge_site_id"], int),
        api["bad_site_lat_999"] == 400 and api["good_site"] == 201
        and api["orphan_feeder"] == 400
        and api["negative_subscribers"] == 400 and api["nan_tier"] == 400
        and api["good_feeder"][0] == 201
        and api["good_feeder"][1].get("created") is True
        and api["identical_readd"][0] == 200
        and api["identical_readd"][1].get("created") is False
        and api["conflicting_readd"] == 400
        and api["explicit_update"][0] == 200
        and api["explicit_update"][1].get("updated") is True
        and api["bad_update"] == 400,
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
        ("Munawaba 0.8.0 master-data integrity — real benchmark output", "head"),
        ("(PIL rendering of actual output; legacy = measured on 0.7.0)", "dim"),
        ("", "head"),
        ("0.7.0: 23/23 impossible feeders + 12/12 impossible sites stored", "bad"),
        ("       (orphan site, subs -3/2.5/'many', tier NaN, lat 999...)", "bad"),
        ("0.7.0: silent overwrite feeder-a 24x5A -> 240x15A (REPLACE)", "bad"),
        ("       next bill 10700.48 -> 13693.28 (+28.0%), no warning", "bad"),
        ("0.7.0: API bad site/feeder/NaN tier -> 201 created", "bad"),
        ("", "head"),
        (f"0.8.0: impossible feeders refused by name: "
         f"{fx['impossible_feeders_refused_by_name']}, stored "
         f"{fx['feeders_stored_after_bad']}", "ok"),
        (f"0.8.0: impossible sites refused by name: "
         f"{fx['impossible_sites_refused_by_name']}, stored "
         f"{fx['sites_stored_after_bad']}", "ok"),
        ("0.8.0: conflicting re-add refused, feeder unchanged; identical", "ok"),
        (f"       re-add idempotent (created={fx['identical_readd_created']})", "ok"),
        (f"0.8.0: explicit update_feeder 24->25 subs applied + audited; "
         f"bad updates refused", "ok"),
        (f"0.8.0: billing control unchanged both periods: "
         f"{fx['bill_2026_12'][1]} / {fx['bill_2027_01'][1]}", "ok"),
        (f"0.8.0: API bad -> 400 named; good -> {fx['api']['good_feeder'][0]}, "
         f"identical -> {fx['api']['identical_readd'][0]}, "
         f"update -> {fx['api']['explicit_update'][0]}", "ok"),
        ("", "head"),
    ]
    for bar, ok in zip(BARS, results):
        lines.append((f"[{'PASS' if ok else 'FAIL'}] {bar}", "ok" if ok else "bad"))
    root = os.path.join(os.path.dirname(__file__), "..")
    shot = render_screenshot(
        lines, os.path.join(root, "docs", "screenshots",
                            "10-master-data-integrity.png"))
    out = {"legacy_0_7_0_measured": LEGACY_0_7_0, "fixed_0_8_0": fx,
           "bars": [{"bar": b, "passed": bool(r)}
                    for b, r in zip(BARS, results)],
           "screenshot": "docs/screenshots/10-master-data-integrity.png "
                         "(PIL rendering of real benchmark output)"
                         if shot.endswith(".png") else shot,
           "headline": "six-city dispatch headline unchanged (declared, not re-run)"}
    with open(os.path.join(root, "docs", "master-data-integrity.json"), "w") as f:
        json.dump(out, f, indent=1, default=str)
    for text, _ in lines:
        print(text)
    print(json.dumps(out, indent=1, default=str))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
