# Algorithms — provenance table

| Component | Source | What was changed | Measured before/after |
|---|---|---|---|
| Solar forecast | Bates–Granger forecast combination (1969): persistence + 7-day profile | Fixed 0.6/0.4 blend tuned for Arab-city hourly GHI; adaptive inverse-error weighting implemented and measured ~equal (21.12 vs 21.07 MAE), fixed blend shipped for simplicity | NASA POWER 2024, 6 cities, every day: blend MAE **21.1 W/m²** vs persistence 22.6, profile 23.7. A clear-sky-index Holt variant was built and **rejected**: 25.5–26.8 MAE (clear-sky model bias) |
| Diesel dispatch baselines | HOMER load-following (LF) and cycle-charging (CC) | Reimplemented as full-system baselines on identical assets/fuel | See benchmarks.md |
| **MUNAWABA** | **Original, designed by Sharif AL-MAHMODI** | See below | See benchmarks.md + ablations |

## MUNAWABA (Metered Unmet-need Neighborhood Allocation With Ampere Budgets and Audit)

**Unsolved sub-problem.** Microgrid dispatch optimizes cost for a utility;
PAYGO platforms optimize payment for a vendor. Neither allocates scarce
energy among *ampere-subscription feeders* — households who bought a
contracted current cap (5/10/15A) from a neighborhood generator — under a
monthly fuel ration, with critical loads (clinic, water pump) absolute, a
lifeline floor, and rotation fairness that remembers who was cut. That
constraint combination is what MUNAWABA is built for. Prior-art search
(OpenEMS, HOMER, pymgrid, Microgrid Planner, M-KOPA/Angaza PAYGO, fair
load-shedding literature) found no system combining these; the claim is a
documented gap in searched sources, not a world-first claim.

**Formulation.** Each hour, choose diesel level `u ∈ {0, .4, .55, .7, .85, 1}·rated`
minimizing a 24h rollout cost in litre-equivalents:
`Σ [litres(u) + λ·unmet + 4·critical_unmet] − 0.30·SOC_end·E_batt + start_penalty`,
where λ (value of served energy) drops from 0.62 to 0.34 L/kWh when fuel
burn is ahead of the calendar pace of the monthly ration — pacing that
protects late-month critical load. Scarce supply is then allocated:
critical first; remaining energy by entitlement-weighted water-filling with
weights `entitlement · vulnerability · (1 + 2.5·max(0, debt))`, where the
fairness-debt ledger updates `debt ← 0.92·debt + (mean service ratio − own ratio)`
hourly. Who was cut yesterday is served first today — مناوبة, rotation.

**Complexity.** O(6 candidates × 24h) per hour for energy; O(G log G) allocation.
A full city-year simulates in ~2 s. **Edge cases:** fuel exhaustion scales
diesel honestly to zero; supply below critical load is shared proportionally
and reported, never hidden; min run/off times prevent start thrash.
**Failure modes:** demand model error (disclosed, modeled load), forecast
error (robustness measured at ±45% noise: unmet +1.4%).

**Defense in one breath:** "HOMER decides how a generator runs; MUNAWABA
decides how a neighborhood shares darkness — by contracted amperes, with a
memory of who was cut, under a fuel ration, critical loads absolute — and
it beats load-following on unmet energy, critical unmet and worst-feeder
service at the same fuel, across six Arab cities' real sun."
