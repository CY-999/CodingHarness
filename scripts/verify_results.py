"""Recompute the published benchmark totals with the Python standard library."""
from collections import Counter
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path


EXPERIMENTS = Path(__file__).resolve().parents[1] / "experiments"
RESULT_DIGEST = "8ef9cf2164b063419293ab29035e792f6a682c9e13cb4f75e7416c29b8605740"
SCORED = {"resolved", "unresolved", "empty_patch"}


def check(actual, expected, label):
    if actual != expected:
        raise ValueError(f"{label}: calculated {actual!r}, expected {expected!r}")


def main():
    raw = (EXPERIMENTS / "benchmark-results.json").read_bytes()
    check(sha256(raw.replace(b"\r\n", b"\n")).hexdigest(), RESULT_DIGEST, "Frozen results, LF")
    results = json.loads(raw)
    manifest = json.loads((EXPERIMENTS / "formal-tasks.json").read_bytes())
    cases = results["cases"]
    ids = [case["instance"] for case in cases]
    check(ids, [task["instance_id"] for task in manifest["tasks"]], "Registered case order")
    check(len(set(ids)), results["denominator"], "Distinct cases")
    for variant, expected in results["outcomes"].items():
        counts = Counter(case["outcomes"][variant] for case in cases)
        check(dict(counts), expected, variant)
        scored = sum(counts[key] for key in SCORED)
        check(scored, results["performance"][variant]["scored"], "Official verdicts")
        print(f"{variant:2}  {counts['resolved']}/{scored} scored; {counts['empty_patch']} empty predictions")

    for name, comparison in results["comparisons"].items():
        x, y = name.split("-")
        pairs = [(c["outcomes"][x], c["outcomes"][y]) for c in cases
                 if c["outcomes"][x] in SCORED and c["outcomes"][y] in SCORED]
        gains = sum(a == "resolved" and b != "resolved" for a, b in pairs)
        losses = sum(a != "resolved" and b == "resolved" for a, b in pairs)
        check((len(pairs), gains, losses), tuple(comparison[k] for k in ("paired", "gains", "losses")), name)

    runs = [run for case in cases for run in case["runs"].values()]
    check(len({run["run"] for run in runs}), results["completed_runs"], "Distinct inference jobs")
    for arm, summary in results["arms"].items():
        arm_runs = [run for run in runs if run["arm"] == arm]
        for key, metric in summary["metrics"].items():
            amounts = [Decimal(str(r["usage"][key] if key in r["usage"] else r[key])) for r in arm_runs]
            check(sum(amounts), Decimal(metric["sum"]), f"{arm} {key}")
    cost = sum(Decimal(r["estimated_cny"]) for r in runs)
    check(cost, Decimal(results["priced_cny"]), "Metered cost")
    # One minute for the archived balance preflight, then each separate job rounded up.
    minutes = 1 + sum(r["rounded_job_minutes"] for r in runs)
    for batch in results["rescores"]:
        minutes += sum((job["seconds"] + 59) // 60 for job in batch["job_usage"].values())
    check(minutes, results["phase_jobs_minutes"], "Runner minutes")
    print(f"{len(ids)} registered cases; {len(runs)} inference runs; CNY {cost}; {minutes} runner minutes")


if __name__ == "__main__":
    main()
