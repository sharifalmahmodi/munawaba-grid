"""Order-bias audit for feeder allocation (0.2.0).

Reimplements the pre-0.2.0 shrinking-pool handout as a labelled baseline
and compares it with the shipped exact weighted water-filling on equal
feeders under scarcity, including every list permutation.
Writes docs/fairness-allocation.json.
"""
import itertools, json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from munawaba.domain import Assets, Group, Tariff
from munawaba.dispatch import Dispatcher

def old_shrinking_pool(available, wants, weights, order):
    served = {k: 0.0 for k in order}; remaining = available
    active = [k for k in order if wants[k] > 0]
    while remaining > 1e-9 and active:
        tw = sum(weights[k] for k in active); progressed = False
        for k in list(active):
            give = min(remaining * weights[k] / tw, wants[k] - served[k])
            if give > 1e-9:
                served[k] += give; remaining -= give; progressed = True
            if served[k] >= wants[k] - 1e-9:
                active.remove(k)
        if not progressed:
            break
    return served

def main():
    groups = [Group(f"g{i}", 10, 10) for i in range(6)]
    dem = {g.id: 10.0 for g in groups}; crit = {g.id: 0.0 for g in groups}
    wants = dict(dem); weights = {g.id: g.entitlement_kw for g in groups}
    old = old_shrinking_pool(30.0, wants, weights, [g.id for g in groups])
    old_rev = old_shrinking_pool(30.0, wants, weights,
                                 [g.id for g in reversed(groups)])
    new = Dispatcher(groups, Assets(), Tariff()).allocate(30.0, dem, crit)
    max_perm_dev = 0.0
    for perm in itertools.permutations(groups):
        r = Dispatcher(list(perm), Assets(), Tariff()).allocate(30.0, dem, crit)
        max_perm_dev = max(max_perm_dev,
                           max(abs(r[k] - new[k]) for k in new))
    out = {
        "scenario": "6 equal feeders, 10 kW demand each, 30 kW available",
        "old_shrinking_pool_kw": {k: round(v, 3) for k, v in old.items()},
        "old_reversed_order_kw": {k: round(v, 3) for k, v in old_rev.items()},
        "old_max_min_ratio": round(max(old.values()) / min(old.values()), 3),
        "new_exact_waterfilling_kw": {k: round(v, 6) for k, v in new.items()},
        "new_max_permutation_deviation_kw": max_perm_dev,
        "permutations_checked": 720,
    }
    dest = os.path.join(os.path.dirname(__file__), "..", "docs",
                        "fairness-allocation.json")
    json.dump(out, open(dest, "w"), indent=1)
    print(json.dumps(out, indent=1))

if __name__ == "__main__":
    main()
