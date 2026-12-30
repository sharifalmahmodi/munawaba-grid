"""Python SDK client for the Munawaba API."""
from __future__ import annotations
import json, urllib.request

class MunawabaClient:
    def __init__(self, base="http://127.0.0.1:8765", token=""):
        self.base = base.rstrip("/"); self.token = token
    def _call(self, method, path, body=None):
        req = urllib.request.Request(self.base + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self.token}"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())
    def health(self): return self._call("GET", "/health")
    def stats(self): return self._call("GET", "/api/stats")
    def create_site(self, name, city="", lat=0, lon=0): 
        return self._call("POST", "/api/sites", {"name": name, "city": city, "lat": lat, "lon": lon})
    def add_feeder(self, site_id, key, subscribers, tier, critical_kw=0, vulnerability=1.0):
        return self._call("POST", "/api/feeders", {"site_id": site_id, "feeder_key": key,
            "subscribers": subscribers, "ampere_tier": tier,
            "critical_kw": critical_kw, "vulnerability": vulnerability})
    def update_feeder(self, site_id, key, subscribers, tier, critical_kw=0, vulnerability=1.0):
        """Explicit, audited feeder correction (add_feeder refuses conflicts)."""
        return self._call("POST", "/api/feeders/update", {"site_id": site_id, "feeder_key": key,
            "subscribers": subscribers, "ampere_tier": tier,
            "critical_kw": critical_kw, "vulnerability": vulnerability})
    def ingest(self, site_id, rows):
        return self._call("POST", "/api/telemetry", {"site_id": site_id, "rows": rows})
    def enqueue(self, kind, payload):
        return self._call("POST", "/api/jobs", {"kind": kind, "payload": payload})
    def job(self, job_id): return self._call("GET", f"/api/jobs/{job_id}")
    def drain(self): return self._call("POST", "/api/worker/drain", {})
    def bill(self, ampere_tier, kwh):
        return self._call("POST", "/api/bill", {"ampere_tier": ampere_tier, "kwh": kwh})
