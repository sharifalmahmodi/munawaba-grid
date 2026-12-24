# Benchmarks — real sun, modeled load, identical fuel

Data: NASA POWER hourly irradiance + temperature, 2024, six cities
(Sanaa, Aden, Taiz, Beirut, Baghdad, Gaza) = 52,704 hours. Neighborhood:
120 subscribers, 6 feeders, 5/10/15A tiers, 40 kWp PV, 150 kWh battery,
50 kW diesel, state grid ~4 h/day in rotating windows, fuel ration
2,800 L/month. Load profile is **modeled** (entitlement fraction +
temperature cooling) and disclosed; sun and temperature are real.
Full numbers: `evaluation.json`; rerun: `scripts/fetch_data.py` + `scripts/benchmark.py`.

## Six-city totals (same fuel, ±0.3%)

| Strategy | Unmet kWh | Critical unmet | Mean worst feeder |
|---|---:|---:|---:|
| **MUNAWABA** | **600,535** | **51,134** | **71.1%** |
| Load-following (HOMER LF) | 611,683 | 55,588 | 67.6% |
| Cycle-charging (HOMER CC) | 664,379 | 66,743 | 66.4% |
| Rich-first allocation* | 600,535 | 51,134 | 58.6% |
| Proportional static* | 600,535 | 51,134 | 68.5% |

\* shares MUNAWABA's energy layer to isolate allocation. MUNAWABA vs LF:
unmet −1.8%, critical unmet −8.0%, worst feeder +3.5 pts. Vs rich-first,
worst feeder +12.4 pts at identical energy — fairness is not bought with fuel.

## Ablations (each component carries measurable weight)
- No fairness debt: worst feeder 71.1% → 68.5%.
- No MPC (load-following energy): unmet 600,535 → 611,683; critical +8.7%.
- No lookahead (1h MPC): unmet → 640,149 (+6.6%).
- Block-only diesel (efficient point or off) was implemented first and
  **lost** to load-following (battery round-trip losses); replaced by MPC.

## Forecast (next-day hourly GHI, every day of 2024)
Blend MAE 21.1 W/m² vs persistence 22.6, 7-day profile 23.7; wins in all
six cities. Clear-sky-index Holt: 25.5–26.8 — rejected, documented.

## Robustness (Sanaa)
Fuel 1,800/2,800/3,800 L/mo → unmet 98,264 / 56,553 / 16,235 kWh;
grid 0/4/8 h/day → 116,996 / 56,553 / 23,345; forecast noise ±45% →
unmet +1.4% only. Critical unmet remains large in absolute terms under
this ration — the system rations darkness fairly; it does not abolish it.
Load test: telemetry ingest ~135k rows/s batched, billing API ~757 calls/s
(single process, this VM).

## Plan-input contract audit (0.3.0)
Impossible inputs silently rewrote plans: on real NASA POWER Sanaa 2024
(30-day window, clean unmet 3,577.8 / critical 388.21 kWh) a −50 W/m² GHI
offset gave unmet 4,461.4 (+24.7%) / critical 511.09 (+31.6%), a −999
temperature fill inflated demand 6.5× (worst feeder 13.9%), NaN/negative
grid distorted results, mismatched lengths crashed bare, duplicate feeder
ids collapsed, and zero vulnerability stranded 5 of 15 kW allocatable.
The demand profile also assumed midnight starts: over 138 non-midnight
30-day starts in six cities, median unmet error 3.92%, max critical error
34.97% (the pre-registered median ≥5% bar did not trip). 0.3.0 refuses
each impossible input by name, treats zero weight as neutral, and adds
`start_hour`; clean six-city totals above are bit-identical. Reproduce:
`scripts/input_contract_benchmark.py` → `docs/input-contract.json`.

## Order-blind allocation audit (0.2.0)
Pre-0.2.0 allocation handed shares from a shrinking pool in feeder-list
order: six equal feeders under scarcity received 7.52/6.27/5.22/4.35/
3.63/3.02 kW (max/min 2.49x), and reversing the config reversed who won.
0.2.0 solves exact weighted water-filling for lambda; all 720 feeder
permutations give identical allocation (deviation 0.0 kW), equal feeders
get exactly 5.00 kW each. Rerunning the six-city benchmark changed only
distribution, not energy: unmet/critical/fuel identical, MUNAWABA mean
worst feeder 69.4% -> 71.1%, load-following 63.5% -> 67.6% (its gap to
MUNAWABA honestly narrows to +3.5 pts). Reproduce:
`scripts/fairness_benchmark.py` -> `docs/fairness-allocation.json`.
