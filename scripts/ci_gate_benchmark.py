"""Audit the 0.6.0 CI dispatch-equity gate on the shipped fixtures.

Fixtures: first 720 h of real NASA POWER Sanaa 2024 ghi/temp plus the
documented grid_series model. Baseline = munawaba, passing candidate =
identical, regressed candidate = greedy_rich_first (same total unmet,
worst feeder starved). Writes docs/ci-gate.json.
"""
import json, pathlib, subprocess, sys

root = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root / "src"))
from munawaba.gate import GateRefusal, compare_scenarios  # noqa: E402

fx = root / "examples" / "ci-gate"
baseline = json.load(open(fx / "baseline.json"))
passing = json.load(open(fx / "candidate-pass.json"))
regressed = json.load(open(fx / "candidate-regressed.json"))


def cli(candidate):
    p = subprocess.run([sys.executable, "-m", "munawaba", "gate",
                        "--baseline", str(fx / "baseline.json"),
                        "--candidate", str(fx / candidate)],
                       capture_output=True, text=True,
                       env={"PYTHONPATH": str(root / "src"), "PATH": "/usr/bin:/bin"})
    return p.returncode, p.stdout.strip().splitlines()[-1] if p.stdout else p.stderr


refusals = []
for label, bad in [("unknown key", dict(baseline, bogus=1)),
                   ("unknown strategy", dict(baseline, strategy="nope")),
                   ("length mismatch", dict(baseline, temp=baseline["temp"][:-1])),
                   ("negative ghi", dict(baseline, ghi=[-1] + baseline["ghi"][1:]))]:
    try:
        compare_scenarios(baseline, bad)
        refusals.append({"case": label, "refused": False})
    except GateRefusal as e:
        refusals.append({"case": label, "refused": True, "error": str(e)})

out = {"fixture": "first 720h real NASA POWER Sanaa 2024 ghi/temp + grid_series model",
       "passing": compare_scenarios(baseline, passing),
       "regressed": compare_scenarios(baseline, regressed),
       "cli_pass_exit": cli("candidate-pass.json")[0],
       "cli_regressed_exit": cli("candidate-regressed.json")[0],
       "refusals": refusals}
(root / "docs" / "ci-gate.json").write_text(json.dumps(out, indent=1))
print(json.dumps(out, indent=1))
