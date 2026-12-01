"""site-v2 merge gate (GOAL B7): medians of the speed runs vs the owner's targets.

    python ops/site_gate.py run1.json run2.json run3.json --lighthouse lh1.json lh2.json lh3.json --out gate.json

Every target must be met by the median of 3 runs on the GitHub runner (throttled mobile profile, ops/perf_check.mjs)
and the Lighthouse mobile performance score; a missing measurement fails. Exit 0 only if all pass. The workflow
(.github/workflows/site-v2-gate.yml) merges site-v2 into main only after this and the QA suites pass.
"""
import argparse
import json
import statistics
import sys

# the owner's targets (P1a typical click -> results, P1b list ready / click right after the street, P1c fresh-visit
# bytes, P3 147 items: picker / after picker / radius change, P4 Tel Aviv 20 km time + heap, S4 total site data, P5)
TARGETS = [
    ("P1a", "p1.click_to_results_ms", "<=", 1000, "ms"),
    ("P1b", "p1.click_immediately_ms", "<=", 3000, "ms"),
    ("P1c", "p1.total_downloaded_kb", "<=", 2048, "KB"),
    ("P3 picker", "p3.to_picker_ms", "<=", 3000, "ms"),
    ("P3 after picker", "p3.results_after_picker_ms", "<=", 200, "ms"),
    ("P3 radius shrink", "p3.radius_change_ms", "<=", 300, "ms"),   # owner: shrink <= 0.3 s, expand <= 1.0 s
    ("P4 time", "p4.results_ms", "<=", 3000, "ms"),
    ("P4 heap", "p4.heap_mb", "<=", 150, "MB"),
    ("S4 site size", "site.gzip_mb", "<=", 12, "MB gz"),
    ("P5 Lighthouse", "lighthouse.performance", ">=", 90, "score"),
]


def get(d, path):
    for k in path.split("."):
        d = d.get(k) if isinstance(d, dict) else None
    return d if isinstance(d, (int, float)) and not isinstance(d, bool) else None


def median(runs, path):
    vals = [v for v in (get(r, path) for r in runs) if v is not None]
    return statistics.median(vals) if len(vals) == len(runs) and vals else None


def evaluate(runs, lighthouse_scores):
    """-> (all_ok, rows [(id, median, op, target, unit, ok)])."""
    runs = [dict(r, lighthouse={"performance": s}) for r, s in zip(runs, lighthouse_scores + [None] * len(runs))]
    rows = []
    for i, path, op, target, unit in TARGETS:
        m = median(runs, path)
        ok = m is not None and (m <= target if op == "<=" else m >= target)
        rows.append((i, m, op, target, unit, ok))
    return all(r[-1] for r in rows) and len(runs) >= 3, rows


def lighthouse_score(path):
    """Lighthouse JSON report -> performance score 0..100 (None if missing)."""
    try:
        s = json.load(open(path, encoding="utf-8"))["categories"]["performance"]["score"]
        return round(s * 100) if isinstance(s, (int, float)) else None
    except (OSError, KeyError, TypeError, ValueError):
        return None


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--lighthouse", nargs="*", default=[])
    ap.add_argument("--out", default="gate.json")
    a = ap.parse_args(argv)
    runs = []
    for p in a.runs:
        try:
            runs.append(json.load(open(p, encoding="utf-8")))
        except (OSError, ValueError):
            runs.append({})
    ok, rows = evaluate(runs, [lighthouse_score(p) for p in a.lighthouse])
    md = "| target | median of 3 | goal | result |\n|---|---|---|---|\n" + "\n".join(
        f"| {i} | {m if m is not None else 'missing'} {unit} | {op} {t} | {'PASS' if k else 'FAIL'} |" for i, m, op, t, unit, k in rows)
    json.dump({"ok": ok, "rows": [dict(zip(("id", "median", "op", "target", "unit", "ok"), r)) for r in rows]},
              open(a.out, "w", encoding="utf-8"), indent=1)
    print(md)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
