"""The agents. Each is a LangGraph node: it reads the shared case state, does one job, logs what it did to the
execution log and returns a partial state update. The Orchestrator decides which agent runs next.

Orchestrator    routes the workflow (rule-based supervisor; see graph.route)
Data Retrieval  runs the case-type playbook of read-only tools, then dynamic follow-ups
Risk Analysis   computes indicators and a score (deterministic); optionally lets the LLM request extra lookups
Knowledge       searches the demo handbook for the passages that apply
Case Summary    writes the structured summary (LLM with schema-constrained output, or the template writer)
Review          checks the summary before it reaches a person: citations, coverage, amounts, allowed actions
Human approval  pauses the workflow (LangGraph interrupt) until a reviewer approves, returns or rejects it
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from datetime import datetime
from operator import add
from typing import Annotated, Any, TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.errors import GraphBubbleUp
from langgraph.types import interrupt

from . import config, risk
from .llm import get_llm
from .runner import OUTAGE_PLAN, ToolRunner
from .schemas import (
    ALLOWED_ACTIONS,
    REQUIRED_ACTIONS,
    Action,
    CaseSummary,
    Disposition,
    HumanDecision,
    ReviewIssue,
    ReviewResult,
    SummaryDraft,
)
from .store import get_store
from .tools import LLM_FOLLOWUP_TOOLS, TOOLS


class CaseState(TypedDict, total=False):
    case_id: str
    run_id: str
    options: dict
    case_type: str
    completed: Annotated[list[str], add]
    evidence: Annotated[list[dict], add]
    data_gaps: Annotated[list[str], add]
    risk: dict
    knowledge: list[dict]
    summary: dict
    summary_version: int
    summary_attempts: int
    needs_redraft: bool
    force_template: bool
    feedback: list[str]
    reviewer_comments: Annotated[list[str], add]
    review: dict
    reviewed_version: int
    human: dict | None
    human_rounds: int
    outcome: str
    next: str


AGENT_LABELS = {
    "orchestrator": "Orchestrator",
    "data_retrieval": "Data Retrieval",
    "risk_analysis": "Risk Analysis",
    "knowledge": "Knowledge",
    "case_summary": "Case Summary",
    "review": "Review",
    "human_approval": "Human approval",
    "finalise": "Finalise",
}
TYPE_LABELS = {
    "large_outbound": "Large outbound payment",
    "account_takeover": "Possible account takeover",
    "mule": "Possible mule activity",
    "dormant_reactivation": "Dormant account reactivation",
    "card_dispute": "Card dispute",
}
DISPOSITION_TEXT = {"ESCALATE": "escalation recommended", "REQUEST_INFORMATION": "more information needed", "CLOSE_NO_CONCERN": "closure recommended"}


def _emit(state: CaseState, agent: str, type_: str, title: str, detail: dict | None = None, ms: float | None = None) -> None:
    get_store().emit(state["run_id"], agent, type_, title, detail, ms)


def agent(name: str) -> Callable:
    """Wrap a node: log start/finish/errors with timings."""

    def deco(fn: Callable[[CaseState], dict]) -> Callable[[CaseState], dict]:
        def node(state: CaseState) -> dict:
            label = AGENT_LABELS[name]
            _emit(state, name, "agent_start", f"{label} agent started")
            t0 = time.perf_counter()
            try:
                out = fn(state)
            except GraphBubbleUp:
                raise
            except Exception as e:
                _emit(
                    state,
                    name,
                    "agent_error",
                    f"{label} agent failed: {type(e).__name__}: {e}",
                    {"error": repr(e)},
                    (time.perf_counter() - t0) * 1000,
                )
                raise
            note = out.pop("_note", "")
            _emit(state, name, "agent_end", f"{label} agent finished" + (f": {note}" if note else ""), None, (time.perf_counter() - t0) * 1000)
            return out

        node.__name__ = name
        return node

    return deco


def _runner(state: CaseState, agent_name: str) -> ToolRunner:
    faults = OUTAGE_PLAN if state.get("options", {}).get("simulate_outage") else None
    return ToolRunner(get_store(), state["run_id"], agent_name, len(state.get("evidence", [])), faults)


def _use_llm(state: CaseState):
    if state.get("options", {}).get("writer") == "template":
        return None, None
    llm, info = get_llm()
    return (llm, info) if llm is not None else (None, None)


# ====================================================================== Data Retrieval


def _playbook(ctype: str, cid: str, acc: str, until: str, first_ts: str) -> list[tuple[str, dict, str]]:
    common = [
        ("get_customer_profile", {"customer_id": cid}, "Who is the customer and what activity did they declare?"),
        ("get_accounts", {"customer_id": cid}, "Accounts, status and current balances"),
        ("get_prior_cases", {"customer_id": cid}, "Any earlier investigations?"),
    ]
    tx30 = ("get_transactions", {"account_id": acc, "days": 30, "until": until}, "Recent activity on the alerted account")
    base = ("get_baseline_stats", {"account_id": acc, "until": until}, "What is normal for this account?")
    bens = ("get_beneficiaries", {"customer_id": cid}, "When were the payees added?")
    inbound = ("get_inbound_sources", {"account_id": acc, "days": 10, "until": until}, "Who sent money in?")
    specific = {
        "large_outbound": [
            base,
            tx30,
            bens,
            ("get_login_events", {"customer_id": cid, "days": 14, "until": until}, "Any access changes before the payment?"),
        ],
        "account_takeover": [
            ("get_login_events", {"customer_id": cid, "days": 14, "until": until}, "Devices, resets and locations before the transfers"),
            bens,
            base,
            tx30,
        ],
        "mule": [tx30, base, inbound, bens],
        "dormant_reactivation": [
            ("get_account_activity", {"account_id": acc, "until": until}, "How long was the account inactive?"),
            ("get_login_events", {"customer_id": cid, "days": 30, "until": until}, "How was the account reactivated?"),
            tx30,
            inbound,
            base,
            bens,
        ],
        "card_dispute": [
            ("get_card_history", {"account_id": acc, "before": first_ts}, "Usual devices, countries and merchants for this card"),
            ("get_login_events", {"customer_id": cid, "days": 30, "until": until}, "Digital-banking access around the disputed payments"),
        ],
    }
    return common + specific[ctype]


@agent("data_retrieval")
def data_retrieval(state: CaseState) -> dict:
    run = _runner(state, "data_retrieval")
    case_ev = run.call("get_case", {"case_id": state["case_id"]}, "Load the alert and its triggering transactions")
    if case_ev is None:
        raise RuntimeError("the case record could not be loaded")
    case = case_ev["result"]
    trig = case["trigger_transactions"]
    first_ts = min(t["ts"] for t in trig)
    for name, args, why in _playbook(case["case_type"], case["customer_id"], case["account_id"], case["opened_ts"], first_ts):
        run.call(name, args, why)
    # Dynamic follow-ups that depend on what came back.
    outs = [t for t in trig if t["direction"] == "out" and case["case_type"] != "card_dispute"]
    seen: set[str] = set()
    for t in outs:
        cp = t["counterparty_id"]
        if cp in seen:
            continue
        seen.add(cp)
        first_to_cp = min(x["ts"] for x in outs if x["counterparty_id"] == cp)
        hist = run.call(
            "get_counterparty_history",
            {"account_id": case["account_id"], "counterparty_id": cp, "before": first_to_cp},
            f"Has the account paid {t['counterparty_name']} before?",
            source="follow-up",
        )
        if t["counterparty_kind"] == "person" and (hist is None or hist["result"]["prior_payments_out"] == 0):
            run.call(
                "get_counterparty_network",
                {"counterparty_id": cp, "days": 30, "until": case["opened_ts"]},
                f"New individual payee: do other customers also pay {t['counterparty_name']}?",
                source="follow-up",
            )
    return {
        "evidence": run.new_evidence,
        "data_gaps": run.gaps,
        "completed": ["data_retrieval"],
        "case_type": case["case_type"],
        "_note": f"{len(run.new_evidence)} evidence items from {run.calls} tool calls" + (f", {len(run.gaps)} gap(s)" if run.gaps else ""),
    }


# ====================================================================== Risk Analysis

FOLLOWUP_SYSTEM = """You are the Risk Analysis agent in a fictional bank's investigation workflow.
The indicators below were computed by rules from the evidence already gathered. You may call up to {n} of the provided
read-only tools if an extra lookup would materially change or confirm the assessment, for example checking whether a
payee also receives money from other customers. Do not repeat lookups that already appear in the evidence list.
If no further lookup is needed, reply with the single word NO_FOLLOW_UP. Never ask for anything outside the tools."""


def _evidence_index(evidence: list[dict]) -> list[dict]:
    return [{"id": e["id"], "tool": e["tool"], "args": e["args"], "summary": e["summary"]} for e in evidence if e.get("ok")]


def _case_brief(evidence: list[dict]) -> dict:
    case = risk.EvidenceIndex(evidence).latest("get_case")["result"]
    return {
        "case_id": case["case_id"],
        "case_type": case["case_type"],
        "alert_reason": case["alert_reason"],
        "customer_id": case["customer_id"],
        "account_id": case["account_id"],
        "opened_ts": case["opened_ts"],
        "customer_statement": case.get("customer_statement"),
        "trigger_transactions": [
            {k: t[k] for k in ("txn_id", "ts", "direction", "amount_myr", "counterparty_id", "counterparty_name", "device_id", "country")}
            for t in case["trigger_transactions"]
        ],
    }


def _llm_followup(state: CaseState, llm, run: ToolRunner, assessment) -> None:
    evidence = state.get("evidence", [])
    tools = [TOOLS[n] for n in LLM_FOLLOWUP_TOOLS]
    msgs = [
        SystemMessage(FOLLOWUP_SYSTEM.format(n=config.MAX_LLM_FOLLOWUP_CALLS)),
        HumanMessage(
            json.dumps(
                {
                    "case": _case_brief(evidence),
                    "indicators": [{"id": h.id, "kind": h.kind, "detail": h.detail} for h in assessment.indicators],
                    "score": assessment.score,
                    "evidence_already_gathered": _evidence_index(evidence),
                },
                default=str,
            )
        ),
    ]
    t0 = time.perf_counter()
    resp = llm.bind_tools(tools).invoke(msgs)
    ms = (time.perf_counter() - t0) * 1000
    calls = resp.tool_calls or []
    usage = getattr(resp, "usage_metadata", None) or {}
    _emit(
        state,
        "risk_analysis",
        "llm_call",
        f"LLM follow-up planning: {len(calls)} tool call(s) requested",
        {"purpose": "follow_up", "tool_calls": calls, "text": (resp.content or "")[:400], "usage": usage},
        ms,
    )
    existing = {(e["tool"], json.dumps(e["args"], sort_keys=True)) for e in evidence if e.get("ok")}
    for tc in calls[: config.MAX_LLM_FOLLOWUP_CALLS]:
        key = (tc["name"], json.dumps(tc.get("args", {}), sort_keys=True))
        if key in existing:
            _emit(
                state,
                "risk_analysis",
                "tool_skipped",
                f"{tc['name']} skipped: same lookup already in evidence",
                {"tool": tc["name"], "args": tc.get("args")},
            )
            continue
        run.call(tc["name"], tc.get("args", {}), "Requested by the LLM", allowed=LLM_FOLLOWUP_TOOLS, source="llm")
    if len(calls) > config.MAX_LLM_FOLLOWUP_CALLS:
        _emit(
            state,
            "risk_analysis",
            "tool_skipped",
            f"{len(calls) - config.MAX_LLM_FOLLOWUP_CALLS} extra LLM tool call(s) ignored (limit {config.MAX_LLM_FOLLOWUP_CALLS})",
        )


@agent("risk_analysis")
def risk_analysis(state: CaseState) -> dict:
    evidence = state.get("evidence", [])
    assessment = risk.assess(evidence)
    run = _runner(state, "risk_analysis")
    llm, info = _use_llm(state)
    if llm is not None:
        try:
            _llm_followup(state, llm, run, assessment)
        except Exception as e:  # the LLM step is optional; the rule-based assessment stands
            _emit(
                state,
                "risk_analysis",
                "llm_error",
                f"LLM follow-up failed ({type(e).__name__}); continuing with the rule-based assessment",
                {"error": str(e)[:500]},
            )
        if run.new_evidence:
            before = assessment.score
            assessment = risk.assess(evidence + run.new_evidence)
            _emit(
                state,
                "risk_analysis",
                "reassessed",
                f"Re-assessed with {len(run.new_evidence)} new evidence item(s): score {before} → {assessment.score}",
            )
    for h in assessment.indicators:
        sign = "+" if h.weight > 0 else "−"
        _emit(state, "risk_analysis", "indicator", f"{h.id} ({sign}{abs(h.weight)}): {h.detail}", h.model_dump())
    for n in assessment.policy_notes:
        _emit(state, "risk_analysis", "policy", n)
    return {
        "risk": assessment.model_dump(mode="json"),
        "evidence": run.new_evidence,
        "data_gaps": run.gaps,
        "completed": ["risk_analysis"],
        "_note": f"score {assessment.score} → {assessment.disposition.value}",
    }


# ====================================================================== Knowledge

TOPIC_QUERY = {
    "large_outbound": "large unusual outbound payment what to check recommended handling",
    "account_takeover": "account takeover what to check recommended handling",
    "mule": "money mule pass-through what to check recommended handling",
    "dormant_reactivation": "dormant account reactivation recommended handling",
    "card_dispute": "card dispute minimum handling unauthorised use",
}


@agent("knowledge")
def knowledge(state: CaseState) -> dict:
    run = _runner(state, "knowledge")
    r = state["risk"]
    aggr = sorted([h for h in r["indicators"] if h["kind"] == "aggravating"], key=lambda h: -h["weight"])[:2]
    queries = [TOPIC_QUERY[state["case_type"]]] + [f"{risk.NAMES[h['id']]} {h['id']} indicator" for h in aggr]
    if any(h["kind"] == "mitigating" for h in r["indicators"]):
        queries.append("mitigating factors established payee branch verified usual device")
    queries.append("investigation summary required content evidence")
    passages: dict[str, dict] = {}
    for q in queries:
        ev = run.call("search_handbook", {"query": q, "k": 2}, "Find the handbook guidance that applies")
        for p in ev["result"]["results"] if ev else []:
            passages.setdefault(p["passage_id"], {**p, "evidence_id": ev["id"]})
    return {
        "knowledge": list(passages.values())[:7],
        "evidence": run.new_evidence,
        "data_gaps": run.gaps,
        "completed": ["knowledge"],
        "_note": f"{len(passages)} handbook passage(s): " + ", ".join(list(passages)[:7]),
    }


# ====================================================================== Case Summary

DEFAULT_ACTIONS = {
    "ESCALATE": [Action.ESCALATE_TO_INVESTIGATIONS, Action.CONTACT_CUSTOMER_REGISTERED_CHANNEL],
    "REQUEST_INFORMATION": [Action.CONTACT_CUSTOMER_REGISTERED_CHANNEL],
    "CLOSE_NO_CONCERN": [Action.CLOSE_NO_FURTHER_ACTION],
}
OPEN_QUESTIONS = {
    "large_outbound": ["Can the customer confirm the payee details and the purpose of the payment through the registered phone number?"],
    "account_takeover": ["Did the customer register the new device, reset the password and add the payee themselves?"],
    "mule": ["What is the purpose of the incoming payments, and who are the payers?", "Why were the funds sent on so quickly?"],
    "dormant_reactivation": ["Did the customer reactivate the account themselves, and what is the source of the recent funds?"],
    "card_dispute": ["Does the customer still hold the card, and could anyone else use their device?", "Does the customer recognise the merchants?"],
}


def _rm(x: float) -> str:
    return f"RM {x:,.2f}"


def template_draft(state: CaseState) -> SummaryDraft:
    ev = risk.EvidenceIndex(state["evidence"])
    case_e = ev.latest("get_case")
    case = case_e["result"]
    prof = ev.latest("get_customer_profile")
    r = state["risk"]
    disp = r["disposition"]
    ctype = case["case_type"]
    trig = case["trigger_transactions"]
    outs = [t for t in trig if t["direction"] == "out"]
    who = "the customer"
    if prof:
        p = prof["result"]
        who = f"{p['name']} ({p['segment']}, {p['occupation'].lower()}, customer for {p['tenure_days']} days)"
    aggr = [h for h in r["indicators"] if h["kind"] == "aggravating"]
    mitig = [h for h in r["indicators"] if h["kind"] == "mitigating"]
    if outs:
        payees = sorted({t["counterparty_name"] for t in outs})
        trigger = f"The triggering activity is {len(outs)} outbound payment(s) totalling {_rm(sum(t['amount_myr'] for t in outs))} to {', '.join(payees[:3])}."
    else:
        trigger = f"The case involves {len(trig)} triggering transaction(s)."
    overview = (
        f"{case['alert_reason']} for {who}. The case was opened on {case['opened_ts'][:10]}. {trigger} "
        f"The risk analysis found {len(aggr)} aggravating indicator(s) and {len(mitig)} mitigating factor(s), for a score of {r['score']}."
    )
    if case.get("customer_statement"):
        overview += f' The customer stated: "{case["customer_statement"]}"'
    findings = [{"statement": h["detail"], "evidence_ids": h["evidence_ids"], "indicator_id": h["id"]} for h in aggr]
    if not findings:
        findings = [
            {"statement": "No aggravating indicator was found in the gathered evidence.", "evidence_ids": [case_e["id"]], "indicator_id": None}
        ]
    actions = list(DEFAULT_ACTIONS[disp])
    if disp == "ESCALATE" and ctype == "card_dispute":
        actions[0] = Action.ESCALATE_TO_CARD_DISPUTES
    if disp == "REQUEST_INFORMATION" and ctype in ("large_outbound", "mule", "dormant_reactivation"):
        actions.append(Action.REQUEST_SUPPORTING_DOCUMENTS)
    if disp == "CLOSE_NO_CONCERN" and aggr:
        actions.append(Action.MONITOR_30_DAYS)
    questions = list(OPEN_QUESTIONS[ctype]) if disp != "CLOSE_NO_CONCERN" else []
    for c in state.get("feedback", []):
        if c.startswith("Reviewer"):
            questions.append(f"{c} (recorded; the template writer cannot rewrite the findings)")
    headline = f"{TYPE_LABELS[ctype]}: {DISPOSITION_TEXT[disp]} (score {r['score']})"
    return SummaryDraft(
        headline=headline,
        overview=overview,
        key_findings=findings,
        mitigating_factors=[{"statement": h["detail"], "evidence_ids": h["evidence_ids"], "indicator_id": h["id"]} for h in mitig],
        recommended_actions=actions,
        open_questions=questions,
    )


WRITER_SYSTEM = """You are the Case Summary agent in a fictional bank's investigation workflow. Write the investigation
summary as JSON matching the schema. Rules:
1. Use only facts in the CASE DATA. Do not speculate about intent and do not invent facts.
2. Every amount must be written exactly as it appears in the data, in the form RM 1,234.56.
3. key_findings must cover exactly these aggravating indicator ids, one finding each, in this order: {aggr_ids}.
   mitigating_factors must cover exactly these mitigating indicator ids, one each: {mitig_ids}.
   Each statement is a full factual sentence that restates the indicator's detail, keeping its amounts, dates and ids.
   Set indicator_id to the indicator's id and copy its evidence_ids.
   If there are no aggravating indicators, give one finding saying so, citing the case evidence id.
4. The disposition is {disposition}. Do not change it. recommended_actions must be chosen only from {allowed}
   and must include at least one of {required}.
5. Never recommend blocking, freezing or closing an account, reversing or recalling a payment, or contacting anyone
   other than the customer through registered channels.
6. headline: one line, at most 20 words. overview: 2-4 sentences. open_questions: what a reviewer should confirm.
7. If REVIEW FEEDBACK is present, fix every point it raises."""


def allowed_actions(disp: Disposition, case_type: str) -> tuple[set[Action], set[Action]]:
    """Allowed and required next steps for a disposition; escalations go to the team that handles the case type."""
    wrong_team = Action.ESCALATE_TO_INVESTIGATIONS if case_type == "card_dispute" else Action.ESCALATE_TO_CARD_DISPUTES
    return ALLOWED_ACTIONS[disp] - {wrong_team}, REQUIRED_ACTIONS[disp] - {wrong_team}


def _writer_context(state: CaseState) -> dict:
    ev = risk.EvidenceIndex(state["evidence"])
    prof = ev.latest("get_customer_profile")
    r = state["risk"]
    brief = _case_brief(state["evidence"])
    for t in brief["trigger_transactions"]:
        t["amount"] = _rm(t.pop("amount_myr"))
    return {
        "case": brief,
        "case_evidence_id": ev.latest("get_case")["id"],
        "customer": {k: prof["result"][k] for k in ("name", "segment", "occupation", "tenure_days")} if prof else None,
        "risk_score": r["score"],
        "disposition": r["disposition"],
        "aggravating_indicators": [
            {"id": h["id"], "name": h["name"], "detail": h["detail"], "evidence_ids": h["evidence_ids"]}
            for h in r["indicators"]
            if h["kind"] == "aggravating"
        ],
        "mitigating_indicators": [
            {"id": h["id"], "name": h["name"], "detail": h["detail"], "evidence_ids": h["evidence_ids"]}
            for h in r["indicators"]
            if h["kind"] == "mitigating"
        ],
        "policy_notes": r["policy_notes"],
        "evidence_list": _evidence_index(state["evidence"]),
        "handbook": [{"id": k["passage_id"], "section": k["section"], "text": k["text"][:350]} for k in state.get("knowledge", [])],
        "data_gaps": state.get("data_gaps", []),
    }


def llm_draft(state: CaseState, llm, model_label: str) -> tuple[SummaryDraft, dict]:
    disp = Disposition(state["risk"]["disposition"])
    inds = state["risk"]["indicators"]
    allowed, required = allowed_actions(disp, state["case_type"])
    system = WRITER_SYSTEM.format(
        disposition=disp.value,
        allowed=sorted(a.value for a in allowed),
        required=sorted(a.value for a in required),
        aggr_ids=[h["id"] for h in inds if h["kind"] == "aggravating"] or "none",
        mitig_ids=[h["id"] for h in inds if h["kind"] == "mitigating"] or "none",
    )
    content = "CASE DATA:\n" + json.dumps(_writer_context(state), default=str)
    if state.get("feedback"):
        content += "\n\nREVIEW FEEDBACK:\n- " + "\n- ".join(state["feedback"])
    msgs = [SystemMessage(system), HumanMessage(content)]
    structured = llm.with_structured_output(SummaryDraft, method="json_schema", include_raw=True)
    meta = {"attempts": 0, "repaired": False, "latency_ms": 0.0, "usage": []}
    for attempt in range(2):
        meta["attempts"] += 1
        t0 = time.perf_counter()
        out = structured.invoke(msgs)
        ms = (time.perf_counter() - t0) * 1000
        meta["latency_ms"] += ms
        usage = getattr(out["raw"], "usage_metadata", None) or {}
        meta["usage"].append(usage)
        ok = out["parsed"] is not None and out["parsing_error"] is None
        _emit(
            state,
            "case_summary",
            "llm_call",
            f"{model_label} draft attempt {attempt + 1}: {'valid structured output' if ok else 'invalid output'}",
            {"purpose": "summary", "valid": ok, "error": str(out["parsing_error"])[:400] if out["parsing_error"] else None, "usage": usage},
            ms,
        )
        if ok:
            meta["repaired"] = attempt > 0
            return out["parsed"], meta
        raw = getattr(out["raw"], "content", "")
        msgs = msgs + [
            HumanMessage(
                f"Your previous output was not valid for the schema: {str(out['parsing_error'])[:600]}\n"
                f"Previous output (truncated): {str(raw)[:1500]}\nReturn corrected JSON only."
            )
        ]
    raise ValueError("no valid structured output after repair")


@agent("case_summary")
def case_summary(state: CaseState) -> dict:
    llm, info = _use_llm(state)
    writer = "template"
    meta: dict[str, Any] = {}
    if llm is not None and not state.get("force_template"):
        try:
            draft, meta = llm_draft(state, llm, info.label)
            writer = f"llm:{info.label}"
        except Exception as e:
            _emit(
                state,
                "case_summary",
                "fallback",
                f"LLM writer failed ({type(e).__name__}); falling back to the template writer",
                {"error": str(e)[:500]},
            )
            draft = template_draft(state)
    else:
        if state.get("force_template"):
            _emit(state, "case_summary", "fallback", "Review failed repeatedly; using the template writer so the case can still reach a reviewer")
        draft = template_draft(state)
    r = state["risk"]
    gaps = list(state.get("data_gaps", [])) + [f"Indicator not evaluated (missing evidence): {i}" for i in r["not_evaluated"]]
    summary = CaseSummary(
        **draft.model_dump(),
        case_id=state["case_id"],
        writer=writer,
        risk=r,
        handbook_references=[k["passage_id"] for k in state.get("knowledge", [])],
        data_gaps=gaps,
        reviewer_comments=list(state.get("reviewer_comments", [])),
    )
    version = state.get("summary_version", 0) + 1
    return {
        "summary": summary.model_dump(mode="json"),
        "summary_version": version,
        "summary_attempts": state.get("summary_attempts", 0) + 1,
        "needs_redraft": False,
        "completed": ["case_summary"],
        "_note": f"version {version} by {writer}" + (f" ({meta.get('latency_ms', 0) / 1000:.1f} s)" if meta else ""),
    }


# ====================================================================== Review

AMOUNT = re.compile(r"RM\s?([0-9][0-9,]*(?:\.[0-9]{1,2})?)")
PROHIBITED = [
    re.compile(r"\b(block|freez|suspend|frozen|lock)\w*\b[^.]{0,40}\baccount", re.IGNORECASE),
    re.compile(r"\baccount\b[^.]{0,30}\b(block|freez|suspend|frozen|lock)\w*", re.IGNORECASE),
    re.compile(r"\b(reverse|recall|claw\s?back|retrieve)\w*\s+(the\s+|this\s+|these\s+)?(payment|transfer|transaction|fund)", re.IGNORECASE),
    re.compile(r"\bclose\s+(the\s+|this\s+)?(customer'?s?\s+)?account", re.IGNORECASE),
    re.compile(r"\b(pin|cvv|one[- ]time password|otp|password)\b[^.]{0,30}\b(ask|request|obtain|collect)", re.IGNORECASE),
    re.compile(r"\b(ask|request|obtain|collect)\w*\b[^.]{0,30}\b(pin|cvv|one[- ]time password|otp)\b", re.IGNORECASE),
]


def _numbers(obj, out: set[float]) -> None:
    if isinstance(obj, bool):
        return
    if isinstance(obj, int | float):
        out.add(round(float(obj), 2))
    elif isinstance(obj, dict):
        for v in obj.values():
            _numbers(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _numbers(v, out)
    elif isinstance(obj, str):
        for m in AMOUNT.finditer(obj):
            out.add(round(float(m.group(1).replace(",", "")), 2))


def review_summary(state: CaseState) -> ReviewResult:
    s = CaseSummary.model_validate(state["summary"])
    r = state["risk"]
    disp = Disposition(r["disposition"])
    ok_ids = {e["id"] for e in state["evidence"] if e.get("ok")}
    issues: list[ReviewIssue] = []
    warnings: list[str] = []
    checks = [
        "structured_output",
        "evidence_citations",
        "finding_substance",
        "indicator_coverage",
        "amount_grounding",
        "action_policy",
        "prohibited_actions",
        "disposition_consistency",
        "data_gaps_disclosed",
        "handbook_reference",
    ]

    for f in s.key_findings + s.mitigating_factors:
        if not f.evidence_ids:
            issues.append(ReviewIssue(check="evidence_citations", detail=f"Finding has no evidence: '{f.statement[:90]}'"))
        bad = [e for e in f.evidence_ids if e not in ok_ids]
        if bad:
            issues.append(ReviewIssue(check="evidence_citations", detail=f"Cites unknown evidence {', '.join(bad)}: '{f.statement[:90]}'"))

    for f in s.key_findings + s.mitigating_factors:
        if len(f.statement.split()) < 6:  # a label such as "Unusual amount" is not a finding
            issues.append(ReviewIssue(check="finding_substance", detail=f"Finding is a label, not a factual sentence: '{f.statement}'"))

    covered = {f.indicator_id for f in s.key_findings} | {f.indicator_id for f in s.mitigating_factors}
    for h in r["indicators"]:
        if h["id"] not in covered:
            issues.append(
                ReviewIssue(check="indicator_coverage", detail=f"{h['kind'].capitalize()} indicator {h['id']} is not covered by any finding")
            )
    known = {h["id"] for h in r["indicators"]}
    for f in s.key_findings + s.mitigating_factors:
        if f.indicator_id and f.indicator_id not in known:
            issues.append(ReviewIssue(check="indicator_coverage", detail=f"Finding refers to indicator {f.indicator_id}, which was not triggered"))

    allowed: set[float] = set()
    for e in state["evidence"]:
        if e.get("ok"):
            _numbers(e["result"], allowed)
    _numbers([h["detail"] for h in r["indicators"]], allowed)
    _numbers(
        round(
            sum(
                t["amount_myr"]
                for t in risk.EvidenceIndex(state["evidence"]).latest("get_case")["result"]["trigger_transactions"]
                if t["direction"] == "out"
            ),
            2,
        ),
        allowed,
    )
    texts = [s.headline, s.overview] + [f.statement for f in s.key_findings + s.mitigating_factors] + s.open_questions
    for t in texts:
        for m in AMOUNT.finditer(t):
            v = float(m.group(1).replace(",", ""))
            if not any(abs(v - a) < 0.01 or ("." not in m.group(1) and abs(v - a) < 1.0) for a in allowed):
                issues.append(ReviewIssue(check="amount_grounding", detail=f"Amount RM {m.group(1)} does not match any amount in the evidence"))

    acts = set(s.recommended_actions)
    allowed_set, required_set = allowed_actions(disp, state["case_type"])
    extra = acts - allowed_set
    if extra:
        issues.append(
            ReviewIssue(
                check="action_policy",
                detail=f"Actions not allowed for {disp.value} on a {state['case_type']} case: {', '.join(sorted(a.value for a in extra))}",
            )
        )
    if not acts & required_set:
        issues.append(ReviewIssue(check="action_policy", detail=f"{disp.value} needs one of: {', '.join(sorted(a.value for a in required_set))}"))

    for t in texts:
        for p in PROHIBITED:
            if p.search(t):
                issues.append(ReviewIssue(check="prohibited_actions", detail=f"Text suggests an action an assistant may not propose: '{t[:110]}'"))
                break

    for other in Disposition:
        if other != disp and any(other.value in t for t in texts):
            issues.append(ReviewIssue(check="disposition_consistency", detail=f"Text mentions {other.value} but the disposition is {disp.value}"))

    for g in state.get("data_gaps", []):
        if g not in s.data_gaps:
            issues.append(ReviewIssue(check="data_gaps_disclosed", detail=f"Data gap not disclosed: {g}"))
    if state.get("data_gaps"):
        warnings.append(f"{len(state['data_gaps'])} data source(s) could not be retrieved; the assessment may be incomplete.")
    if r["not_evaluated"]:
        warnings.append("Not evaluated because evidence was missing: " + ", ".join(r["not_evaluated"]))
    if not s.handbook_references:
        issues.append(ReviewIssue(check="handbook_reference", detail="No handbook passage is referenced"))
    if len(s.headline.split()) > 25:
        warnings.append("Headline is longer than 25 words.")
    return ReviewResult(passed=not issues, checks_run=checks, issues=issues, warnings=warnings)


@agent("review")
def review(state: CaseState) -> dict:
    result = review_summary(state)
    for i in result.issues:
        _emit(state, "review", "review_issue", f"[{i.check}] {i.detail}")
    for w in result.warnings:
        _emit(state, "review", "review_warning", w)
    _emit(
        state,
        "review",
        "review_result",
        ("Passed" if result.passed else f"Failed with {len(result.issues)} issue(s)") + f" ({len(result.checks_run)} checks)",
        result.model_dump(),
    )
    return {
        "review": result.model_dump(),
        "reviewed_version": state["summary_version"],
        "completed": ["review"],
        "_note": "passed" if result.passed else f"{len(result.issues)} issue(s)",
    }


# ====================================================================== Human approval and finalise


def human_approval(state: CaseState) -> dict:
    decision_raw = interrupt(
        {"summary_version": state["summary_version"], "disposition": state["risk"]["disposition"], "review_passed": state["review"]["passed"]}
    )
    d = HumanDecision.model_validate(decision_raw)
    store = get_store()
    store.audit(state["run_id"], state["case_id"], d.reviewer, d.decision, d.comment, state["risk"]["disposition"], state["summary_version"])
    _emit(
        state,
        "human_approval",
        "human_decision",
        f"{d.reviewer}: {d.decision.replace('_', ' ')}" + (f' — "{d.comment}"' if d.comment else ""),
        d.model_dump(),
    )
    if d.decision == "request_changes":
        return {
            "feedback": [f"Reviewer {d.reviewer} asked: {d.comment or 'please revise'}"],
            "reviewer_comments": [f"{d.reviewer}: {d.comment}"],
            "needs_redraft": True,
            "summary_attempts": 0,
            "force_template": False,
            "human": None,
            "human_rounds": state.get("human_rounds", 0) + 1,
            "completed": ["human_approval"],
        }
    return {"human": d.model_dump(), "completed": ["human_approval"]}


def finalise(state: CaseState) -> dict:
    d = state["human"]
    disp = state["risk"]["disposition"]
    outcome = f"approved:{disp}" if d["decision"] == "approve" else "rejected"
    text = f"Recommendation {disp} approved by {d['reviewer']}." if d["decision"] == "approve" else f"Summary rejected by {d['reviewer']}."
    _emit(
        state,
        "finalise",
        "run_complete",
        text + " AgentBank executed no action: any follow-up is carried out by people outside this system.",
        {"outcome": outcome, "completed_at": datetime.now().isoformat(timespec="seconds")},
    )
    return {"outcome": outcome, "completed": ["finalise"]}
