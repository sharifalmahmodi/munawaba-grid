# ADR 0004 — Exact water-filling, never shrinking-pool handouts
Status: accepted (0.2.0, 2026-12-23)
Context: allocate() computed each feeder's share from the shrinking
remaining pool inside the list loop. Equal feeders under scarcity got
7.52 vs 3.02 kW purely by config order — the fairness core was
order-biased, and the debt ledger only partially masked it.
Decision: solve sum(min(want_g, lambda*weight_g)) = remaining for lambda
by bisection; allocation is then a pure function of weights/wants.
Consequences: permutation-invariant by construction (720/720 verified);
six-city worst feeder 69.4% -> 71.1% at identical energy; baselines
using the same allocator also improve, honestly narrowing gaps.
