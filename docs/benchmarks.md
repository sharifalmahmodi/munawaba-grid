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
| **MUNAWABA** | **600,535** | **51,134** | **69.4%** |
| Load-following (HOMER LF) | 611,683 | 55,588 | 63.5% |
| Cycle-charging (HOMER CC) | 664,379 | 66,743 | 64.2% |
| Rich-first allocation* | 600,535 | 51,134 | 58.6% |
| Proportional static* | 600,535 | 51,134 | 65.3% |

\* shares MUNAWABA's energy layer to isolate allocation. MUNAWABA vs LF:
unmet −1.8%, critical unmet −8.0%, worst feeder +5.9 pts. Vs rich-first,
worst feeder +10.8 pts at identical energy — fairness is not bought with fuel.

## Ablations (each component carries measurable weight)
- No fairness debt: worst feeder 69.4% → 65.3%.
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
