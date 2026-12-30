"""HTTP API + Arabic RTL operations console. Zero dependencies (http.server).
Auth: Bearer token per operator; roles admin/operator/viewer."""
from __future__ import annotations
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from . import __version__
from .domain import Assets, Group, Tariff, default_groups
from .dispatch import (simulate, grid_series, STRATEGIES,
                       InputContractError, validate_strategies)
from .billing import monthly_bill, BillingContractError
from .solar import forecast_next_day, ForecastContractError
from .store import TelemetryContractError, MasterDataContractError
from .worker import drain

CONSOLE = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<title>مناوبة — وحدة تشغيل شبكة الحي</title><style>
body{font-family:system-ui;background:#0f172a;color:#e2e8f0;margin:0;padding:24px}
h1{color:#fbbf24}.card{background:#1e293b;border-radius:12px;padding:16px;margin:12px 0}
table{width:100%;border-collapse:collapse}td,th{padding:8px;border-bottom:1px solid #334155;text-align:right}
.badge{background:#065f46;padding:2px 10px;border-radius:99px}</style></head><body>
<h1>مناوبة Munawaba</h1><p>تشغيل شبكات المولدات والاشتراكات بالأمبير بعدالة مناوبة موثقة</p>
<div class="card"><h2>حالة النظام</h2><pre id="stats">جارٍ التحميل…</pre></div>
<div class="card"><h2>المواقع</h2><div id="sites"></div></div>
<div class="card"><h2>التنبيهات</h2><div id="alerts"></div></div>
<script>
const tok=localStorage.getItem('munawaba_token')||'';
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function get(p){const r=await fetch(p,{headers:{Authorization:'Bearer '+tok}});return r.json()}
(async()=>{document.getElementById('stats').textContent=JSON.stringify(await get('/api/stats'),null,1);
const s=await get('/api/sites');document.getElementById('sites').innerHTML=
 '<table><tr><th>الموقع</th><th>المدينة</th></tr>'+s.map(x=>`<tr><td>${esc(x.name)}</td><td>${esc(x.city)}</td></tr>`).join('')+'</table>';
const a=await get('/api/alerts');document.getElementById('alerts').innerHTML=
 a.map(x=>`<p><span class="badge">${esc(x.level)}</span> ${esc(x.message)}</p>`).join('')||'لا تنبيهات';})();
</script></body></html>"""

def make_handler(store):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else (
                body.encode() if ctype.startswith("text") else json.dumps(body).encode())
            self.send_response(code); self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(data)
        def _auth(self, write=False):
            op = store.auth_token(self.headers.get("Authorization", "").replace("Bearer ", ""))
            if not op: self._send(401, {"error": "unauthorized"}); return None
            if write and op["role"] == "viewer":
                self._send(403, {"error": "viewer is read-only"}); return None
            return op
        MAX_BODY = 5_000_000
        def _body(self):
            """Parsed JSON object, or None after sending a named 4xx.
            Oversized bodies are discarded without storing so the 413
            actually reaches the client; malformed/non-object JSON is a
            400 naming the problem, never a dropped connection."""
            try:
                n = int(self.headers.get("Content-Length", 0))
            except ValueError:
                self._send(400, {"error": "Content-Length must be an integer"}); return None
            if n < 0:
                self._send(400, {"error": "Content-Length must not be negative"}); return None
            if n > self.MAX_BODY:
                remaining = n
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk: break
                    remaining -= len(chunk)
                self._send(413, {"error": f"request body exceeds {self.MAX_BODY} bytes"})
                return None
            raw = self.rfile.read(n) if n else b"{}"
            try:
                body = json.loads(raw or b"{}")
            except (ValueError, UnicodeDecodeError):
                self._send(400, {"error": "request body must be valid JSON"}); return None
            if not isinstance(body, dict):
                self._send(400, {"error": "request body must be a JSON object"}); return None
            return body
        def _require(self, body, *fields):
            missing = [f for f in fields if f not in body]
            if missing:
                self._send(400, {"error": f"missing required field(s): {', '.join(missing)}"})
                return False
            return True
        def do_GET(self):
            p = urlparse(self.path).path
            if p == "/": return self._send(200, CONSOLE, "text/html")
            if p == "/health": return self._send(200, {"status": "ok", "version": __version__})
            if not self._auth(): return
            if p == "/metrics":
                st = store.stats()
                txt = "\n".join(f"munawaba_{k} {v}" for k, v in st.items()) + "\n"
                return self._send(200, txt, "text/plain")
            if p == "/api/stats": return self._send(200, store.stats())
            if p == "/api/sites": return self._send(200, store.sites())
            if p == "/api/alerts": return self._send(200, store.alerts())
            if p == "/api/ledger": return self._send(200, store.ledger_entries())
            if p.startswith("/api/jobs/"):
                raw_id = p.split("/")[-1]
                if not raw_id.isdigit():
                    return self._send(400, {"error": f"job id must be an integer, got {raw_id!r}"})
                job = store.job(int(raw_id))
                return self._send(200 if job else 404, job or {"error": "no job"})
            return self._send(404, {"error": "not found"})
        def do_POST(self):
            p = urlparse(self.path).path
            op = self._auth(write=True)
            if not op: return
            body = self._body()
            if body is None: return
            store.audit(op["name"], p, json.dumps(body)[:200])
            if p == "/api/sites":
                if not self._require(body, "name"): return
                try:
                    sid = store.create_site(body["name"], body.get("city", ""), body.get("lat", 0),
                                            body.get("lon", 0), body.get("config", {}))
                except MasterDataContractError as e:
                    return self._send(400, {"error": str(e)})
                return self._send(201, {"site_id": sid})
            if p in ("/api/feeders", "/api/feeders/update"):
                if not self._require(body, "site_id", "feeder_key", "subscribers", "ampere_tier"): return
                try:
                    if p == "/api/feeders/update":
                        updated = store.update_feeder(
                            body["site_id"], body["feeder_key"], body["subscribers"],
                            body["ampere_tier"], body.get("critical_kw", 0),
                            body.get("vulnerability", 1.0))
                        return self._send(200, {"ok": True, "updated": updated})
                    created = store.add_feeder(
                        body["site_id"], body["feeder_key"], body["subscribers"],
                        body["ampere_tier"], body.get("critical_kw", 0),
                        body.get("vulnerability", 1.0))
                except MasterDataContractError as e:
                    return self._send(400, {"error": str(e)})
                return self._send(201 if created else 200,
                                  {"ok": True, "created": created})
            if p == "/api/telemetry":
                if not self._require(body, "site_id", "rows"): return
                try:
                    return self._send(200, {"ingested": store.ingest_telemetry(body["site_id"], body["rows"])})
                except TelemetryContractError as e:
                    return self._send(400, {"error": str(e)})
            if p == "/api/jobs":
                if not self._require(body, "kind", "payload"): return
                return self._send(202, {"job_id": store.enqueue(body["kind"], body["payload"])})
            if p == "/api/worker/drain":
                return self._send(200, {"processed": len(drain(store))})
            if p == "/api/bill":
                try:
                    return self._send(200, monthly_bill(body.get("ampere_tier"), body.get("kwh"), Tariff()))
                except BillingContractError as e:
                    return self._send(400, {"error": str(e)})
            if p == "/api/forecast":
                if not self._require(body, "ghi_hist"): return
                try:
                    return self._send(200, {"ghi_next_day": forecast_next_day(body["ghi_hist"])})
                except ForecastContractError as e:
                    return self._send(400, {"error": str(e)})
            if p == "/api/simulate":
                if not self._require(body, "ghi", "temp"): return
                ghi, temp = body["ghi"], body["temp"]
                groups = default_groups()
                try:
                    # Resource envelope (0.9.0): strategies/horizon are
                    # refused by name before any simulation runs — on
                    # 0.8.0 duplicate strategies each re-ran the full
                    # simulation and ghi=5/strategies=5 dropped the
                    # connection with a bare TypeError.
                    strategies = validate_strategies(
                        body.get("strategies", ["munawaba", "load_following"]))
                    for field, series in (("ghi", ghi), ("temp", temp),
                                          ("grid", body.get("grid"))):
                        if series is not None \
                                and not isinstance(series, list):
                            raise InputContractError(
                                f"{field} must be a list of hourly "
                                f"numbers, got {type(series).__name__}")
                    grid = body.get("grid") or grid_series(len(ghi))
                    out = {s: simulate(groups, Assets(fuel_litres=body.get("fuel_monthly", 2800)),
                                       Tariff(), ghi, temp, grid, s,
                                       fuel_refill_monthly=body.get("fuel_monthly", 2800),
                                       start_hour=body.get("start_hour", 0)).as_dict()
                           for s in strategies}
                except InputContractError as e:
                    return self._send(400, {"error": str(e)})
                return self._send(200, out)
            return self._send(404, {"error": "not found"})
    return H

def serve(store, host="127.0.0.1", port=8765):
    ThreadingHTTPServer((host, port), make_handler(store)).serve_forever()
