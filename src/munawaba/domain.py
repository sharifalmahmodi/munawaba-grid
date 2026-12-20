"""Domain model for neighborhood ampere-subscription microgrids."""
from __future__ import annotations
from dataclasses import dataclass, field

VOLTAGE = 230.0  # single-phase nominal in Yemen/Lebanon/Iraq subscriptions

@dataclass
class Group:
    """A feeder / street group of subscribers sharing one rotation block."""
    id: str
    subscribers: int
    ampere_tier: float          # contracted amperes per subscriber
    critical_kw: float = 0.0    # clinic / water pump / oxygen load, served first
    prepaid_balance: float = 0.0
    vulnerability: float = 1.0  # >1 = poorer feeder, fairness weight
    @property
    def entitlement_kw(self) -> float:
        return self.subscribers * self.ampere_tier * VOLTAGE / 1000.0

@dataclass
class Assets:
    pv_kwp: float = 40.0
    pv_derate: float = 0.82        # soiling, temperature, inverter
    battery_kwh: float = 150.0
    battery_kw: float = 45.0
    soc_min: float = 0.15
    soc_max: float = 0.95
    charge_eff: float = 0.92
    discharge_eff: float = 0.92
    diesel_kw: float = 50.0
    diesel_efficient_frac: float = 0.78
    fuel_litres: float = 30000.0
    grid_kw: float = 80.0

@dataclass
class Tariff:
    fixed_per_5a: float = 4.3      # USD/month fixed charge per 5A (Lebanon formula shape)
    price_per_kwh: float = 0.54    # USD/kWh metered (Lebanon ministry ~Nov 2026)
    diesel_price_per_litre: float = 1.05
    grid_price_per_kwh: float = 0.10
    lifeline_kwh_day: float = 1.2  # never cut below this for a paying household

def diesel_litres_per_hour(output_kw: float, rated_kw: float) -> float:
    """Standard genset fuel curve: fixed no-load burn + load-proportional term.
    Part-load running is where neighborhood generators waste most diesel."""
    if output_kw <= 0:
        return 0.0
    frac = min(1.0, output_kw / rated_kw)
    return rated_kw * (0.028 + 0.24 * frac)  # ~0.27 L/kWh at full, ~0.45 at 25% load

def default_groups() -> list[Group]:
    """120 subscribers on 6 feeders, mixed 5/10/15A tiers (documented example)."""
    return [
        Group("feeder-a", 24, 5,  critical_kw=1.5, prepaid_balance=180, vulnerability=1.4),
        Group("feeder-b", 22, 5,  critical_kw=0.0, prepaid_balance=140, vulnerability=1.3),
        Group("feeder-c", 20, 10, critical_kw=2.0, prepaid_balance=420, vulnerability=1.0),
        Group("feeder-d", 20, 10, critical_kw=0.0, prepaid_balance=380, vulnerability=1.0),
        Group("feeder-e", 18, 15, critical_kw=3.0, prepaid_balance=900, vulnerability=0.8),
        Group("feeder-f", 16, 15, critical_kw=0.0, prepaid_balance=820, vulnerability=0.8),
    ]

# Hourly demand as a fraction of contracted entitlement (diversity included).
# Evening-peaking residential shape; temperature adds cooling load on top.
BASE_PROFILE = [0.05,0.04,0.035,0.03,0.03,0.04,0.06,0.08,0.09,0.10,0.11,0.12,
                0.13,0.135,0.13,0.12,0.115,0.13,0.17,0.21,0.22,0.19,0.13,0.08]

def demand_kw(group: Group, hour: int, temp_c: float, day_factor: float = 1.0) -> float:
    frac = BASE_PROFILE[hour % 24]
    cooling = max(0.0, temp_c - 27.0) * 0.012   # AC uptake above 27C
    heating = max(0.0, 12.0 - temp_c) * 0.006
    return group.entitlement_kw * min(0.85, frac + cooling + heating) * day_factor
