"""Ampere-subscription billing: fixed charge by tier + metered kWh, prepaid
tokens, arrears and a hash-chained ledger (Lebanon ministry formula shape).

0.4.0 billing contract: impossible inputs are refused by name
(BillingContractError) instead of silently producing credits or NaN totals,
and monthly billing jobs are idempotent per (site, period, feeder) — see
worker.run_once and docs/billing-idempotency.json.
"""
from __future__ import annotations
import hashlib, json, math
from .domain import Tariff

class BillingContractError(ValueError):
    """A billing input that cannot be a real bill; refused by field name."""

def _finite(name, value, *, minimum=None, exclusive_minimum=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise BillingContractError(f"{name} must be a finite number, got {value!r}")
    if minimum is not None and (value <= minimum if exclusive_minimum else value < minimum):
        op = ">" if exclusive_minimum else ">="
        raise BillingContractError(f"{name} must be {op} {minimum}, got {value!r}")
    return float(value)

def validate_tariff(tariff: Tariff) -> Tariff:
    for f in ("fixed_per_5a", "price_per_kwh", "diesel_price_per_litre",
              "grid_price_per_kwh", "lifeline_kwh_day"):
        _finite(f"tariff.{f}", getattr(tariff, f), minimum=0)
    return tariff

def monthly_bill(ampere_tier: float, kwh_used: float, tariff: Tariff) -> dict:
    ampere_tier = _finite("ampere_tier", ampere_tier, minimum=0, exclusive_minimum=True)
    kwh_used = _finite("kwh_used", kwh_used, minimum=0)
    validate_tariff(tariff)
    fixed = tariff.fixed_per_5a * (ampere_tier / 5.0)
    usage = kwh_used * tariff.price_per_kwh
    return {"fixed": round(fixed, 2), "usage": round(usage, 2),
            "total": round(fixed + usage, 2), "kwh": round(kwh_used, 1),
            "ampere_tier": ampere_tier}

def lifeline_protected(balance: float, kwh_today: float, tariff: Tariff) -> bool:
    """A household is never disconnected below the daily lifeline, even in arrears."""
    _finite("kwh_today", kwh_today, minimum=0)
    validate_tariff(tariff)
    return kwh_today < tariff.lifeline_kwh_day

class Ledger:
    """Append-only hash-chained ledger: every entry commits to the previous."""
    def __init__(self): self.entries = []
    def append(self, kind: str, account: str, amount: float, note: str = "") -> dict:
        if not isinstance(kind, str) or not kind:
            raise BillingContractError(f"kind must be a non-empty string, got {kind!r}")
        if not isinstance(account, str) or not account:
            raise BillingContractError(f"account must be a non-empty string, got {account!r}")
        amount = _finite("amount", amount)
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
