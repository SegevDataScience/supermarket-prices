"""site-v2 merge gate (GOAL B7): medians of the speed runs vs the owner's targets.

    python ops/site_gate.py run1.json run2.json run3.json --lighthouse lh1.json lh2.json lh3.json --ui ui.json --out gate.json

Every target must be met by the median of 3 runs on the GitHub runner (throttled mobile profile, ops/perf_check.mjs)
and the Lighthouse mobile performance + accessibility scores, plus the accessibility check of the page (ops/ui_check.mjs:
axe-core serious/critical violations, tap targets, visible focus, the picker's focus trap, reflow at 320 px); a missing
measurement fails. Exit 0 only if all pass. The workflow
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
    ("P3 picker", "p3.to_picker_ms", "<=", 5000, "ms"),   # owner, 02.12.2026: 5 s for the 147-item list (was 3 s; ~2.6 s is the
                                                          # whole catalog on Fast 4G + ~2.1 s matching); normal lists: P1 / P4
    ("P3 after picker", "p3.results_after_picker_ms", "<=", 200, "ms"),
    ("P3 radius shrink", "p3.radius_change_ms", "<=", 300, "ms"),   # owner: shrink <= 0.3 s, expand <= 1.0 s
    ("P4 time", "p4.results_ms", "<=", 3000, "ms"),
    ("P4 heap", "p4.heap_mb", "<=", 150, "MB"),
    ("S4 site size", "site.gzip_mb", "<=", 12, "MB gz"),
    ("P5 Lighthouse", "lighthouse.performance", ">=", 90, "score"),
    # WCAG 2.2 AA (owner, 01.12.2026): Lighthouse accessibility >= 95 and ops/ui_check.mjs on every main state
    ("A1 Lighthouse accessibility", "lighthouse.accessibility", ">=", 95, "score"),
    ("A2 axe serious/critical", "ui.axe_serious", "<=", 0, "violations"),
    ("A3 tap targets < 44 px", "ui.small_targets", "<=", 0, "controls"),
    ("A4 focus not visible", "ui.focus_missing", "<=", 0, "controls"),
    ("A5 picker focus trap / Esc / return", "ui.picker_trap_ok", ">=", 1, "ok"),
    ("A6 reflow at 320 px", "ui.reflow_overflow", "<=", 0, "pages"),
]


def get(d, path):
    for k in path.split("."):
        d = d.get(k) if isinstance(d, dict) else None
    return d if isinstance(d, (int, float)) and not isinstance(d, bool) else None


def median(runs, path):
    vals = [v for v in (get(r, path) for r in runs) if v is not None]
    return statistics.median(vals) if len(vals) == len(runs) and vals else None


def evaluate(runs, lighthouse_scores, lighthouse_a11y=(), ui=None):
    """-> (all_ok, rows [(id, median, op, target, unit, ok)]). ui: one ops/ui_check.mjs result (same for every run)."""
    pad = lambda xs: list(xs) + [None] * len(runs)  # noqa: E731
    runs = [dict(r, lighthouse={"performance": s, "accessibility": a}, ui=ui or {})
            for r, s, a in zip(runs, pad(lighthouse_scores), pad(lighthouse_a11y))]
    rows = []
    for i, path, op, target, unit in TARGETS:
        m = median(runs, path)
        ok = m is not None and (m <= target if op == "<=" else m >= target)
        rows.append((i, m, op, target, unit, ok))
    return all(r[-1] for r in rows) and len(runs) >= 3, rows


def lighthouse_score(path, category="performance"):
    """Lighthouse JSON report -> a category score 0..100 (None if missing)."""
    try:
        s = json.load(open(path, encoding="utf-8"))["categories"][category]["score"]
        return round(s * 100) if isinstance(s, (int, float)) else None
    except (OSError, KeyError, TypeError, ValueError):
        return None


LH_METRICS = (("first-contentful-paint", "FCP"), ("largest-contentful-paint", "LCP"), ("total-blocking-time", "TBT"),
              ("speed-index", "Speed Index"), ("cumulative-layout-shift", "CLS"))


def lighthouse_metrics(paths):
    """The Lighthouse performance metrics behind the score: median value and median score (0-100) of each."""
    out = []
    for audit, name in LH_METRICS:
        vals, scores = [], []
        for p in paths:
            try:
                a = json.load(open(p, encoding="utf-8"))["audits"][audit]
                vals.append(a["numericValue"]); scores.append(round(a["score"] * 100))
            except (OSError, KeyError, TypeError, ValueError):
                pass
        if vals:
            out.append((name, statistics.median(vals), statistics.median(scores)))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--lighthouse", nargs="*", default=[])
    ap.add_argument("--ui", help="ops/ui_check.mjs result (ui.json)")
    ap.add_argument("--out", default="gate.json")
    a = ap.parse_args(argv)
    runs = []
    for p in a.runs:
        try:
            runs.append(json.load(open(p, encoding="utf-8")))
        except (OSError, ValueError):
            runs.append({})
    ui = None
    if a.ui:
        try:
            ui = json.load(open(a.ui, encoding="utf-8"))
        except (OSError, ValueError):
            ui = None
    ok, rows = evaluate(runs, [lighthouse_score(p) for p in a.lighthouse],
                        [lighthouse_score(p, "accessibility") for p in a.lighthouse], ui)
    md = "| target | median of 3 | goal | result |\n|---|---|---|---|\n" + "\n".join(
        f"| {i} | {m if m is not None else 'missing'} {unit} | {op} {t} | {'PASS' if k else 'FAIL'} |" for i, m, op, t, unit, k in rows)
    json.dump({"ok": ok, "rows": [dict(zip(("id", "median", "op", "target", "unit", "ok"), r)) for r in rows]},
              open(a.out, "w", encoding="utf-8"), indent=1)
    lm = lighthouse_metrics(a.lighthouse)
    if lm:
        md += "\n\nLighthouse metrics (median): " + " · ".join(
            f"{n} {v:.3f}" if n == "CLS" else f"{n} {v / 1000:.1f} s (score {sc})" if n != "TBT" else f"{n} {round(v)} ms (score {sc})"
            for n, v, sc in lm)
    print(md)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
