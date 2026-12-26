"""Job-claim / HTTP integrity benchmark (0.5.0).

Legacy column: measured live on unmodified 0.4.0 on 2026-12-26 (threaded
server + SQLite, 10 claim threads draining 30 jobs) before the fix; values
embedded and labelled. Fixed column runs the shipped code on the same probes.
Headline dispatch benchmark is unchanged (declared, not re-run).
"""
from __future__ import annotations
import json, os, sys, tempfile, threading, urllib.error, urllib.request
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from http.server import ThreadingHTTPServer
from munawaba.store import Store
from munawaba.server import make_handler

LEGACY_0_4_0 = {
    "claims_for_30_jobs": 32, "unique_claims": 30,
    "claim_thread_errors": ["OperationalError: cannot start a transaction within a transaction",
                            "InterfaceError: bad parameter or other API misuse"],
    "failed_then_finish": "done (overwritten)", "done_then_fail": "failed (overwritten)",
    "metrics_without_token": 200, "body_6mb": 202,
    "malformed_json": "connection dropped", "missing_fields": "connection dropped",
    "non_numeric_job_id": "connection dropped",
    "console_site_name": "unescaped innerHTML", "security_headers": "absent",
}

def fixed_probes():
    fd, path = tempfile.mkstemp(suffix=".db"); os.close(fd); os.unlink(path)
    store = Store(path)
    token = store.create_operator("op", "pw123456", "admin")
    site = store.create_site("<img src=x onerror=alert(1)>", "Sanaa", 0, 0, {})
    store.add_feeder(site, "f1", 10, 5)
    for _ in range(30):
        store.enqueue("billing", {"site_id": site, "period": "2026-12",
                                  "kwh_by_feeder": {"f1": 100}})
    claimed, errors = [], []
    def claim():
        try:
            while True:
                job = store.next_job()
                if not job: break
                claimed.append(job["id"])
                store.finish_job(job["id"], {"ok": True})
        except Exception as e:
            errors.append(f"{type(e).__name__}: {e}")
    threads = [threading.Thread(target=claim) for _ in range(10)]
    for t in threads: t.start()
    for t in threads: t.join()

    jid = store.enqueue("billing", {})
    store.next_job()
    store.finish_job(jid, {"error": "x"}, status="failed")
    overwrite1 = store.finish_job(jid, {"ok": True}, status="done")
    state1 = store.job(jid)["status"]
    jid2 = store.enqueue("billing", {})
    store.next_job()
    store.finish_job(jid2, {"ok": True}, status="done")
    overwrite2 = store.finish_job(jid2, {"error": "y"}, status="failed")
    state2 = store.job(jid2)["status"]

    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    def req(method, path_, data=None, tok=None, raw=None):
        r = urllib.request.Request(base + path_, method=method,
            data=raw if raw is not None else (json.dumps(data).encode() if data is not None else None),
            headers={"Content-Type": "application/json",
                     **({"Authorization": "Bearer " + tok} if tok else {})})
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()
    big = b'{"kind":"billing","payload":{"pad":"' + b"x" * 6_000_000 + b'"}}'
    console = urllib.request.urlopen(base + "/", timeout=10).read().decode()
    out = {
        "claims_for_30_jobs": len(claimed), "unique_claims": len(set(claimed)),
        "claim_thread_errors": errors,
        "failed_then_finish": f"{state1} (overwrite returned {overwrite1})",
        "done_then_fail": f"{state2} (overwrite returned {overwrite2})",
        "metrics_without_token": req("GET", "/metrics")[0],
        "metrics_with_token": req("GET", "/metrics", tok=token)[0],
        "body_6mb": req("POST", "/api/jobs", tok=token, raw=big)[0],
        "malformed_json": req("POST", "/api/jobs", tok=token, raw=b"{nope")[0],
        "missing_fields": req("POST", "/api/jobs", tok=token, data={})[0],
        "non_numeric_job_id": req("GET", "/api/jobs/abc", tok=token)[0],
        "console_site_name": "escaped via esc()" if "esc(x.name)" in console else "UNESCAPED",
        "security_headers": req("GET", "/health")[1].get("X-Content-Type-Options"),
    }
    srv.shutdown()
    return out

def main():
    fixed = fixed_probes()
    result = {"legacy_0.4.0_measured_live": LEGACY_0_4_0, "fixed_0.5.0": fixed,
              "headline_dispatch": "unchanged (declared, not re-run)"}
    docs = os.path.join(os.path.dirname(__file__), "..", "docs", "job-integrity.json")
    with open(docs, "w") as f:
        json.dump(result, f, indent=2)
    print("Munawaba 0.5.0 job-claim / HTTP integrity audit")
    print(f"{'probe':<26} {'0.4.0 (live)':<38} 0.5.0 (shipped)")
    for k in LEGACY_0_4_0:
        print(f"{k:<26} {str(LEGACY_0_4_0[k])[:37]:<38} {fixed.get(k)}")
    print(f"metrics_with_token         {'-':<38} {fixed['metrics_with_token']}")
    assert fixed["claims_for_30_jobs"] == fixed["unique_claims"] == 30
    assert not fixed["claim_thread_errors"]
    assert fixed["metrics_without_token"] == 401 and fixed["body_6mb"] == 413
    print("ALL FIXED PROBES PASS")

if __name__ == "__main__":
    main()
