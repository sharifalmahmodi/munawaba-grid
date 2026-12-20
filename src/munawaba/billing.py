"""Ampere-subscription billing: fixed charge by tier + metered kWh, prepaid
tokens, arrears and a hash-chained ledger (Lebanon ministry formula shape)."""
from __future__ import annotations
import hashlib, json
from .domain import Tariff

def monthly_bill(ampere_tier: float, kwh_used: float, tariff: Tariff) -> dict:
    fixed = tariff.fixed_per_5a * (ampere_tier / 5.0)
    usage = kwh_used * tariff.price_per_kwh
    return {"fixed": round(fixed, 2), "usage": round(usage, 2),
            "total": round(fixed + usage, 2), "kwh": round(kwh_used, 1),
            "ampere_tier": ampere_tier}

def lifeline_protected(balance: float, kwh_today: float, tariff: Tariff) -> bool:
    """A household is never disconnected below the daily lifeline, even in arrears."""
    return kwh_today < tariff.lifeline_kwh_day

class Ledger:
    """Append-only hash-chained ledger: every entry commits to the previous."""
    def __init__(self): self.entries = []
    def append(self, kind: str, account: str, amount: float, note: str = "") -> dict:
        prev = self.entries[-1]["hash"] if self.entries else "GENESIS"
        body = {"seq": len(self.entries), "kind": kind, "account": account,
                "amount": round(amount, 2), "note": note, "prev": prev}
        body["hash"] = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        self.entries.append(body); return body
    def verify(self) -> bool:
        prev = "GENESIS"
        for e in self.entries:
            body = {k: e[k] for k in ("seq", "kind", "account", "amount", "note", "prev")}
            if e["prev"] != prev: return False
            if hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest() != e["hash"]:
                return False
            prev = e["hash"]
        return True
    def balance(self, account: str) -> float:
        return round(sum(e["amount"] for e in self.entries if e["account"] == account), 2)
