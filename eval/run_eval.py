"""Evaluate the full agent workflow against the synthetic ground truth.

    python eval/run_eval.py --set dev  --writer template
    python eval/run_eval.py --set test --writer template
    python eval/run_eval.py --set test --writer llm        # needs Ollama or OPENAI_API_KEY
    python eval/run_eval.py --set test --writer template --outage   # robustness: simulated tool outage

Each case runs through the real LangGraph workflow (all agents, review loop) up to the human-approval pause.
The ground truth (expected disposition, indicators the injected facts should trigger) comes from the data
generator and is never visible to the agents. The test bank uses a different seed and was not used while
building or tuning the rules.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("AGENTBANK_STATE_DIR", tempfile.mkdtemp(prefix="agentbank-eval-"))

from agentbank import config, tools
from agentbank.graph import get_service
from agentbank.llm import get_llm
from agentbank.store import get_store

DISPOSITIONS = ["ESCALATE", "REQUEST_INFORMATION", "CLOSE_NO_CONCERN"]
RANK = {"CLOSE_NO_CONCERN": 0, "REQUEST_INFORMATION": 1, "ESCALATE": 2}


def pct(x: float) -> float:
    return round(100 * x, 1)


def run_case(svc, case_id: str, options: dict) -> dict:
    t0 = time.perf_counter()
    run_id, st = svc.run_sync(case_id, options)
    wall = time.perf_counter() - t0
    run = get_store().get_run(run_id)
    ev = get_store().events(run_id)
    reviews = [e["detail"] for e in ev if e["type"] == "review_result"]
    llm_calls = [e for e in ev if e["type"] == "llm_call"]
    follow = [e for e in llm_calls if e["detail"].get("purpose") == "follow_up"]
    summary_calls = [e for e in llm_calls if e["detail"].get("purpose") == "summary"]
    return {
        "run_id": run_id,
        "status": run["status"],
        "error": run["error"],
        "seconds": round(wall, 3),
        "disposition": st.get("risk", {}).get("disposition"),
        "score": st.get("risk", {}).get("score"),
        "indicators": sorted(h["id"] for h in st.get("risk", {}).get("indicators", [])),
        "writer": (st.get("summary") or {}).get("writer"),
        "summary_versions": st.get("summary_version", 0),
        "review_first_pass": bool(reviews and reviews[0]["passed"]),
        "review_final_pass": bool(reviews and reviews[-1]["passed"]),
        "first_review_issues": [i["check"] for i in (reviews[0]["issues"] if reviews else [])],
        "tool_calls": sum(1 for e in ev if e["type"] == "tool_call"),
        "tool_errors": sum(1 for e in ev if e["type"] == "tool_error"),
        "tool_retries": sum(1 for e in ev if e["type"] == "tool_retry"),
        "data_gaps": len(st.get("data_gaps", [])),
        "gaps_disclosed": all(g in (st.get("summary") or {}).get("data_gaps", []) for g in st.get("data_gaps", [])),
        "fallbacks": sum(1 for e in ev if e["type"] == "fallback"),
        "llm_followup_requested": sum(len(e["detail"].get("tool_calls") or []) for e in follow),
        "llm_followup_executed": sum(1 for e in ev if e["type"] == "tool_result" and e["agent"] == "risk_analysis"),
        "llm_followup_rejected": sum(1 for e in ev if e["type"] == "tool_error" and e["agent"] == "risk_analysis"),
        "llm_followup_duplicates": sum(1 for e in ev if e["type"] == "tool_skipped"),
        "llm_summary_calls": len(summary_calls),
        "llm_summary_invalid": sum(1 for e in summary_calls if not e["detail"].get("valid")),
        "llm_ms": round(sum(e["duration_ms"] or 0 for e in llm_calls), 1),
    }


def aggregate(rows: list[dict]) -> dict:
    n = len(rows)
    correct = sum(r["disposition"] == r["expected_disposition"] for r in rows)
    esc = [r for r in rows if r["expected_disposition"] == "ESCALATE"]
    under = [r for r in rows if r["disposition"] and RANK[r["disposition"]] < RANK[r["expected_disposition"]]]
    over = [r for r in rows if r["disposition"] and RANK[r["disposition"]] > RANK[r["expected_disposition"]]]
    exp_total = sum(len(r["expected_indicators"]) for r in rows)
    exp_found = sum(len(set(r["expected_indicators"]) & set(r["indicators"])) for r in rows)
    extra = sum(len(set(r["indicators"]) - set(r["expected_indicators"])) for r in rows)
    secs = sorted(r["seconds"] for r in rows)
    confusion = {e: {g: sum(1 for r in rows if r["expected_disposition"] == e and r["disposition"] == g) for g in DISPOSITIONS} for e in DISPOSITIONS}
    by_type = {}
    for t in sorted({r["case_type"] for r in rows}):
        rr = [r for r in rows if r["case_type"] == t]
        by_type[t] = f"{sum(r['disposition'] == r['expected_disposition'] for r in rr)}/{len(rr)}"
    issues = Counter(i for r in rows for i in r["first_review_issues"])
    return {
        "cases": n,
        "reached_approval": sum(r["status"] == "awaiting_approval" for r in rows),
        "disposition_accuracy_pct": pct(correct / n),
        "disposition_correct": correct,
        "escalation_recall_pct": pct(sum(r["disposition"] == "ESCALATE" for r in esc) / len(esc)) if esc else None,
        "under_escalated": [r["case_id"] for r in under],
        "over_escalated": [r["case_id"] for r in over],
        "indicator_recall_pct": pct(exp_found / exp_total) if exp_total else None,
        "indicators_expected": exp_total,
        "indicators_found": exp_found,
        "additional_indicators": extra,
        "confusion_expected_by_predicted": confusion,
        "accuracy_by_case_type": by_type,
        "review_first_pass_pct": pct(sum(r["review_first_pass"] for r in rows) / n),
        "review_final_pass_pct": pct(sum(r["review_final_pass"] for r in rows) / n),
        "first_review_issue_counts": dict(issues),
        "avg_summary_versions": round(statistics.mean(r["summary_versions"] for r in rows), 2),
        "template_fallbacks": sum(r["fallbacks"] for r in rows),
        "avg_tool_calls": round(statistics.mean(r["tool_calls"] for r in rows), 1),
        "tool_errors": sum(r["tool_errors"] for r in rows),
        "tool_retries": sum(r["tool_retries"] for r in rows),
        "data_gaps": sum(r["data_gaps"] for r in rows),
        "data_gaps_all_disclosed": all(r["gaps_disclosed"] for r in rows),
        "llm_followup_requested": sum(r["llm_followup_requested"] for r in rows),
        "llm_followup_executed": sum(r["llm_followup_executed"] for r in rows),
        "llm_followup_rejected": sum(r["llm_followup_rejected"] for r in rows),
        "llm_followup_duplicates": sum(r["llm_followup_duplicates"] for r in rows),
        "llm_summary_calls": sum(r["llm_summary_calls"] for r in rows),
        "llm_summary_invalid_outputs": sum(r["llm_summary_invalid"] for r in rows),
        "seconds_p50": round(statistics.median(secs), 3),
        "seconds_p95": round(secs[int(0.95 * (n - 1))], 3),
        "seconds_max": round(secs[-1], 3),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", choices=["dev", "test"], default="test")
    ap.add_argument("--writer", choices=["template", "llm"], default="template")
    ap.add_argument("--outage", action="store_true", help="simulate a tool outage in every run")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out-dir", default=str(ROOT / "eval" / "results"))
    args = ap.parse_args()

    if args.set == "test":
        tools.set_db(config.TEST_DB)
    truth = json.loads((config.TEST_TRUTH if args.set == "test" else config.DEV_TRUTH).read_text(encoding="utf-8"))
    if args.limit:
        truth = truth[: args.limit]
    llm_label = "template"
    if args.writer == "llm":
        llm, info = get_llm()
        if llm is None:
            sys.exit(f"no LLM available: {info.reason}")
        llm_label = info.label
    svc = get_service()
    options = {"writer": "auto" if args.writer == "llm" else "template", "simulate_outage": args.outage}
    rows = []
    for t in truth:
        r = run_case(svc, t["case_id"], options)
        rows.append({**t, **r})
        mark = "ok " if r["disposition"] == t["expected_disposition"] else "XX "
        print(
            f"{mark}{t['case_id']:10} {t['case_type']:21} {t['variant']:10} exp {t['expected_disposition']:20} got {r['disposition']!s:20} "
            f"score {r['score']:>4} review {'pass' if r['review_final_pass'] else 'FAIL'} v{r['summary_versions']} {r['seconds']:.2f}s",
            flush=True,
        )
    agg = aggregate(rows)
    out = {
        "set": args.set,
        "writer": llm_label,
        "outage": args.outage,
        "aggregate": agg,
        "cases": rows,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "platform": sys.platform,
    }
    name = f"{args.set}_{'llm' if args.writer == 'llm' else 'template'}{'_outage' if args.outage else ''}.json"
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / name).write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    print(json.dumps(agg, indent=1))
    print(f"wrote {out_dir / name}")


if __name__ == "__main__":
    main()
