"""Test Execution Reporting: one concise QA report from runs, defects and progress.

Combines the three pillars a release stakeholder actually asks about:

* **Execution results** — latest run per recording, pass rate, failures split
  into product / automation / data / environment, flaky tests, cancelled and
  pending work.
* **Defect status** — open defects grouped by severity, plus the product-class
  failures the run evidence points at.
* **Testing progress** — how much of the suite has a latest run. From a stored
  project the denominator is the library's recording count; pasted input may
  pass ``total_tests`` instead.

Verdict, derived from the same latest-run policy as the release decision but
worded for a progress report:

* no data    nothing executed in scope.
* blocked    a critical/smoke test is failing at its latest run, or an open
             blocker/critical defect exists, or the pass rate is below 85%.
* at risk    pass rate 85-95%, or product failures, flaky tests or open majors.
* on track   pass rate at least 95% with none of those.
"""
from __future__ import annotations

from collections import Counter, defaultdict

from .common import MAX_ITEMS, clip, envelope, finding, scrub
from .release import DEFECT_SEVERITY, EXECUTED, _defects, _when
from .triage import classify

STATUS_LABEL = {"blocked": "Blocked", "at risk": "At risk", "on track": "On track", "no data": "No data"}


def _int(value) -> int | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return max(0, number) if 0 <= number <= 1_000_000 else None


def report(runs: list[dict], release: str = "", window: str = "", known_defects=None,
           open_risks=None, total_tests=None, critical_names: list[str] | None = None) -> dict:
    release = scrub(str(release or "QA execution report"))[:120]
    window = scrub(str(window or ""))[:120]
    runs = [r for r in (runs or [])[:5000] if isinstance(r, dict)]
    total_tests = _int(total_tests)

    executed = [r for r in runs if str(r.get("status", "")).lower() in EXECUTED]
    cancelled = sum(1 for r in runs if str(r.get("status", "")).lower() == "cancelled")
    pending = sum(1 for r in runs if str(r.get("status", "")).lower() in ("queued", "running"))

    by_recording: dict[str, list[dict]] = defaultdict(list)
    for run in executed:
        key = str(run.get("recording_id") or run.get("recording_name") or "?")
        by_recording[key].append(run)

    latest: dict[str, dict] = {}
    flaky, failing = [], []
    product_failures = 0
    critical_set = {str(n).lower() for n in (critical_names or [])}
    for key, rows in by_recording.items():
        rows.sort(key=lambda r: _when(r.get("created_at")))
        last = rows[-1]
        latest[key] = last
        outcomes = {str(r.get("status")).lower() == "passed" for r in rows}
        if len(outcomes) == 2:
            flaky.append({"name": scrub(str(last.get("recording_name") or key))[:160],
                          "runs": len(rows),
                          "passes": sum(1 for r in rows if str(r.get("status")).lower() == "passed")})
        if str(last.get("status")).lower() != "passed":
            error = scrub(str(last.get("error") or ""))
            category = classify(error)["category"] if error else "automation"
            is_critical = bool(last.get("critical")) or \
                any(tag in critical_set for tag in (str(t).lower() for t in (last.get("tags") or []))) or \
                any(str(name).lower() in critical_set for name in
                    (last.get("recording_name") or "", last.get("name") or ""))
            if category == "product":
                product_failures += 1
            failing.append({"name": scrub(str(last.get("recording_name") or key))[:160],
                            "status": last.get("status"), "category": category, "critical": is_critical,
                            "error": clip(error, 240), "run_id": last.get("id")})

    total_latest = len(latest)
    passing_latest = sum(1 for r in latest.values() if str(r.get("status")).lower() == "passed")
    pass_rate = round(passing_latest / total_latest, 3) if total_latest else None
    raw_pass = sum(1 for r in executed if str(r.get("status")).lower() == "passed")
    raw_rate = round(raw_pass / len(executed), 3) if executed else None
    critical_failing = [f for f in failing if f["critical"]]

    defects = _defects(known_defects)
    defect_counts = Counter(d["severity"] for d in defects)
    open_blockers = [d for d in defects if DEFECT_SEVERITY.get(d["severity"], 0) >= 3]
    open_majors = [d for d in defects if d["severity"] == "major"]
    risks = [clip(scrub(str(r)), 200) for r in (open_risks or []) if str(r).strip()][:20]

    if total_tests:
        covered = min(total_latest, total_tests)
        progress = {"total_tests": total_tests, "executed": covered,
                    "coverage": round(covered / total_tests, 3),
                    "remaining": total_tests - covered}
    else:
        progress = {"total_tests": None, "executed": total_latest, "coverage": None, "remaining": None}

    if total_latest == 0:
        verdict = "no data"
    elif critical_failing or open_blockers or (pass_rate is not None and pass_rate < 0.85):
        verdict = "blocked"
    elif (pass_rate is not None and pass_rate < 0.95) or product_failures or flaky or open_majors:
        verdict = "at risk"
    else:
        verdict = "on track"

    reasons: list[str] = []
    if total_latest == 0:
        reasons.append("No test was executed inside this window.")
    else:
        if critical_failing:
            reasons.append(f"{len(critical_failing)} critical/smoke test(s) failing at their latest run.")
        if open_blockers:
            reasons.append(f"{len(open_blockers)} open blocker/critical defect(s).")
        if not reasons and pass_rate is not None and pass_rate < 0.85:
            reasons.append(f"Latest pass rate {round(pass_rate * 100)}% is below 85%.")
        elif verdict == "at risk":
            if pass_rate is not None and pass_rate < 0.95:
                reasons.append(f"Latest pass rate {round(pass_rate * 100)}% is below 95%.")
            if product_failures:
                reasons.append(f"{product_failures} failure(s) classified as product defects.")
            if flaky:
                reasons.append(f"{len(flaky)} flaky test(s) in the window.")
            if open_majors:
                reasons.append(f"{len(open_majors)} open major defect(s).")
        if not reasons:
            reasons.append("All in-scope tests passed at their latest run with no blocking defects.")

    by_category = Counter(f["category"] for f in failing)
    metrics = {"executed_runs": len(executed), "recordings": total_latest, "passing_latest": passing_latest,
               "failing_latest": len(failing), "pass_rate_latest": pass_rate, "pass_rate_all_runs": raw_rate,
               "cancelled": cancelled, "pending": pending, "flaky": len(flaky),
               "critical_failing": len(critical_failing), "product_failures": product_failures,
               "failure_categories": dict(by_category),
               "defects_open": len(defects), "defects_by_severity": dict(defect_counts),
               "defects_blocker_critical": len(open_blockers), "defects_major": len(open_majors)}

    md = [f"# {release} — QA execution report"]
    if window:
        md.append(f"Window: {window}")
    md.append(f"**Status: {STATUS_LABEL.get(verdict, verdict).upper()}**")
    md.extend(f"- {reason}" for reason in reasons)
    md.append("")
    md.append("## Testing progress")
    if progress["total_tests"]:
        md.append(f"- Suite in scope: {progress['total_tests']} test(s); executed with a latest run: "
                  f"{progress['executed']} ({round((progress['coverage'] or 0) * 100)}%); "
                  f"remaining: {progress['remaining']}")
    else:
        md.append(f"- Recordings executed (latest run each): {total_latest}; suite size not provided")
    md.append(f"- Runs recorded in window: {len(executed)}; cancelled: {cancelled}; pending: {pending}")
    md.append("")
    md.append("## Execution results")
    if total_latest:
        md.append(f"- Passing at latest run: {passing_latest}/{total_latest} ({round((pass_rate or 0) * 100)}%)")
        md.append(f"- Pass rate across all runs in window: {round((raw_rate or 0) * 100)}%")
        md.append(f"- Flaky test(s): {len(flaky)}; critical/smoke failing: {len(critical_failing)}")
    else:
        md.append("- Nothing executed in this window.")
    if failing:
        md.append("")
        md.append("### Failing tests (latest run)")
        for item in sorted(failing, key=lambda f: (not f["critical"], f["category"]))[:15]:
            tag = " [CRITICAL]" if item["critical"] else ""
            md.append(f"- {item['name']}{tag} — {item['category']}: {clip(item['error'] or str(item['status']), 120)}")
    if flaky:
        md.append("")
        md.append("### Flaky tests")
        for item in flaky[:10]:
            md.append(f"- {item['name']} — passed {item['passes']} of {item['runs']} runs")
    md.append("")
    md.append("## Defect status")
    if defects:
        md.append("- Open defects: " + ", ".join(f"{count} {severity}" for severity, count in
                                                 sorted(defect_counts.items(),
                                                        key=lambda kv: -DEFECT_SEVERITY.get(kv[0], 0))))
        for item in defects[:10]:
            md.append(f"- [{item['severity'].upper()}] {item['title']}")
    else:
        md.append("- No open defects were reported for this window.")
    if product_failures:
        md.append(f"- {product_failures} failing test(s) classified as probable product defects (see Failing tests).")
    if risks:
        md.append("")
        md.append("## Open risks")
        for risk in risks[:10]:
            md.append(f"- {risk}")
    md.append("")
    md.append("## Summary")
    md.append(f"- {STATUS_LABEL.get(verdict, verdict)}: " + " ".join(reasons))
    markdown = "\n".join(md) + "\n"

    findings = []
    if verdict == "blocked":
        findings.append(finding("REP-01", "critical", "Execution blocked", "; ".join(reasons),
                                "Resolve the blocking items, re-run the affected tests, then re-issue this report."))
    elif verdict == "at risk":
        findings.append(finding("REP-02", "high", "Quality at risk", "; ".join(reasons),
                                "Fix or explicitly accept the listed risks before the release decision."))
    elif verdict == "no data":
        findings.append(finding("REP-03", "high", "No executed evidence", "Nothing ran in this window.",
                                "Run the regression selection or the affected suites, then re-issue this report."))
    if open_blockers:
        findings.append(finding("REP-04", "critical", f"{len(open_blockers)} blocker/critical defect(s) open",
                                "; ".join(d["title"] for d in open_blockers[:3]),
                                "Block the release until these are verified fixed or formally re-triaged."))
    if flaky:
        findings.append(finding("REP-05", "medium", "Flaky tests in scope",
                                f"{len(flaky)} test(s) flipped outcome inside the window.",
                                "Run Flaky Test Analysis on each before trusting the pass rate."))
    if progress["coverage"] is not None and progress["coverage"] < 0.5:
        findings.append(finding("REP-06", "low", "Less than half the suite has run",
                                f"{progress['executed']} of {progress['total_tests']} test(s) have a latest run.",
                                "Prioritise the unexecuted P1/smoke tests before sign-off."))

    summary = (f"{STATUS_LABEL.get(verdict, verdict)}: {passing_latest}/{total_latest} recordings passing at "
               f"their latest run" + (f" ({round((pass_rate or 0) * 100)}%)" if pass_rate is not None else "")
               + (f"; {progress['executed']}" + (f"/{progress['total_tests']}" if progress["total_tests"] else "")
                  + " test(s) executed in scope."))
    return envelope("reporting", "Test Execution Reporting", summary, verdict, findings,
                    artifacts={"verdict": verdict, "reasons": reasons, "metrics": metrics,
                               "progress": progress, "failing": failing[:MAX_ITEMS],
                               "flaky": flaky[:MAX_ITEMS], "defects": defects[:50], "risks": risks,
                               "markdown": markdown, "release": release, "window": window}, scored=False)
