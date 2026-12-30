"""Python SDK client for the Munawaba API."""
from __future__ import annotations
import json, urllib.request
from .dispatch import validate_strategies, MAX_HORIZON_HOURS
from .solar import MIN_FORECAST_HISTORY, MAX_FORECAST_HISTORY
from .store import MAX_TELEMETRY_BATCH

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
        # Resource envelope (0.9.0): refused by name client-side,
        # before the oversized batch is serialised or sent.
        if isinstance(rows, list) and len(rows) > MAX_TELEMETRY_BATCH:
            raise ValueError(
                f"telemetry batch has {len(rows)} rows, above the "
                f"resource-envelope cap MAX_TELEMETRY_BATCH="
                f"{MAX_TELEMETRY_BATCH}; split the batch")
        return self._call("POST", "/api/telemetry", {"site_id": site_id, "rows": rows})
    def simulate(self, ghi, temp, strategies=("munawaba", "load_following"),
                 grid=None, fuel_monthly=2800, start_hour=0):
        strategies = validate_strategies(list(strategies))
        if isinstance(ghi, (list, tuple)) and len(ghi) > MAX_HORIZON_HOURS:
            raise ValueError(
                f"horizon {len(ghi)} hours exceeds the resource-"
                f"envelope cap MAX_HORIZON_HOURS={MAX_HORIZON_HOURS}; "
                f"split the plan into windows")
        body = {"ghi": ghi, "temp": temp, "strategies": strategies,
                "fuel_monthly": fuel_monthly, "start_hour": start_hour}
        if grid is not None:
            body["grid"] = grid
        return self._call("POST", "/api/simulate", body)
    def forecast(self, ghi_hist):
        if isinstance(ghi_hist, (list, tuple)) and not (
                MIN_FORECAST_HISTORY <= len(ghi_hist)
                <= MAX_FORECAST_HISTORY):
            raise ValueError(
                f"ghi_hist has {len(ghi_hist)} values; forecast "
                f"requires {MIN_FORECAST_HISTORY}.."
                f"{MAX_FORECAST_HISTORY} hourly values")
        return self._call("POST", "/api/forecast", {"ghi_hist": ghi_hist})
    def enqueue(self, kind, payload):
        return self._call("POST", "/api/jobs", {"kind": kind, "payload": payload})
    def job(self, job_id): return self._call("GET", f"/api/jobs/{job_id}")
    def drain(self): return self._call("POST", "/api/worker/drain", {})
    def bill(self, ampere_tier, kwh):
        return self._call("POST", "/api/bill", {"ampere_tier": ampere_tier, "kwh": kwh})
