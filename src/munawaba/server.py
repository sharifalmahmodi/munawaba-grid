"""HTTP API + Arabic RTL operations console. Zero dependencies (http.server).
Auth: Bearer token per operator; roles admin/operator/viewer."""
from __future__ import annotations
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from . import __version__
from .domain import Assets, Group, Tariff, default_groups
from .dispatch import simulate, grid_series, STRATEGIES, InputContractError
from .billing import monthly_bill, BillingContractError
from .solar import forecast_next_day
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
async function get(p){const r=await fetch(p,{headers:{Authorization:'Bearer '+tok}});return r.json()}
(async()=>{document.getElementById('stats').textContent=JSON.stringify(await get('/api/stats'),null,1);
const s=await get('/api/sites');document.getElementById('sites').innerHTML=
 '<table><tr><th>الموقع</th><th>المدينة</th></tr>'+s.map(x=>`<tr><td>${x.name}</td><td>${x.city}</td></tr>`).join('')+'</table>';
const a=await get('/api/alerts');document.getElementById('alerts').innerHTML=
 a.map(x=>`<p><span class="badge">${x.level}</span> ${x.message}</p>`).join('')||'لا تنبيهات';})();
</script></body></html>"""

def make_handler(store):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else (
                body.encode() if ctype.startswith("text") else json.dumps(body).encode())
            self.send_response(code); self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data))); self.end_headers()
            self.wfile.write(data)
        def _auth(self, write=False):
            op = store.auth_token(self.headers.get("Authorization", "").replace("Bearer ", ""))
            if not op: self._send(401, {"error": "unauthorized"}); return None
            if write and op["role"] == "viewer":
                self._send(403, {"error": "viewer is read-only"}); return None
            return op
        def _body(self):
            n = int(self.headers.get("Content-Length", 0))
            return json.loads(self.rfile.read(n) or b"{}")
        def do_GET(self):
            p = urlparse(self.path).path
            if p == "/": return self._send(200, CONSOLE, "text/html")
            if p == "/health": return self._send(200, {"status": "ok", "version": __version__})
            if p == "/metrics":
                st = store.stats()
                txt = "\n".join(f"munawaba_{k} {v}" for k, v in st.items()) + "\n"
                return self._send(200, txt, "text/plain")
            if not self._auth(): return
            if p == "/api/stats": return self._send(200, store.stats())
            if p == "/api/sites": return self._send(200, store.sites())
            if p == "/api/alerts": return self._send(200, store.alerts())
            if p == "/api/ledger": return self._send(200, store.ledger_entries())
            if p.startswith("/api/jobs/"):
                job = store.job(int(p.split("/")[-1]))
                return self._send(200 if job else 404, job or {"error": "no job"})
            return self._send(404, {"error": "not found"})
        def do_POST(self):
            p = urlparse(self.path).path
            op = self._auth(write=True)
            if not op: return
            body = self._body()
            store.audit(op["name"], p, json.dumps(body)[:200])
            if p == "/api/sites":
                sid = store.create_site(body["name"], body.get("city", ""), body.get("lat", 0),
                                        body.get("lon", 0), body.get("config", {}))
                return self._send(201, {"site_id": sid})
            if p == "/api/feeders":
                store.add_feeder(body["site_id"], body["feeder_key"], body["subscribers"],
                                 body["ampere_tier"], body.get("critical_kw", 0),
                                 body.get("vulnerability", 1.0))
                return self._send(201, {"ok": True})
            if p == "/api/telemetry":
                return self._send(200, {"ingested": store.ingest_telemetry(body["site_id"], body["rows"])})
            if p == "/api/jobs":
                return self._send(202, {"job_id": store.enqueue(body["kind"], body["payload"])})
            if p == "/api/worker/drain":
                return self._send(200, {"processed": len(drain(store))})
            if p == "/api/bill":
                try:
                    return self._send(200, monthly_bill(body.get("ampere_tier"), body.get("kwh"), Tariff()))
                except BillingContractError as e:
                    return self._send(400, {"error": str(e)})
            if p == "/api/forecast":
                return self._send(200, {"ghi_next_day": forecast_next_day(body["ghi_hist"])})
            if p == "/api/simulate":
                ghi, temp = body["ghi"], body["temp"]
                grid = body.get("grid") or grid_series(len(ghi))
                groups = default_groups()
                try:
                    out = {s: simulate(groups, Assets(fuel_litres=body.get("fuel_monthly", 2800)),
                                       Tariff(), ghi, temp, grid, s,
                                       fuel_refill_monthly=body.get("fuel_monthly", 2800),
                                       start_hour=body.get("start_hour", 0)).as_dict()
                           for s in body.get("strategies", ["munawaba", "load_following"])}
                except InputContractError as e:
                    return self._send(400, {"error": str(e)})
                return self._send(200, out)
            return self._send(404, {"error": "not found"})
    return H

def serve(store, host="127.0.0.1", port=8765):
    ThreadingHTTPServer((host, port), make_handler(store)).serve_forever()
