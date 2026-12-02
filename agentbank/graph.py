"""The LangGraph workflow and the run service.

Topology: a supervisor (Orchestrator) with every specialist agent reporting back to it.

    START → orchestrator ⇄ {data_retrieval, risk_analysis, knowledge, case_summary, review, human_approval}
                         → finalise → END

The Orchestrator is rule-based on purpose: the order of work, the revision loop and the hand-off to a human must be
predictable in an audited process. The LLM is used inside agents, never to decide who acts next.

State is checkpointed to SQLite after every step, so a run paused for approval (or one that failed) can be resumed,
including after the API process restarts.
"""

from __future__ import annotations

import sqlite3
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, RetryPolicy

from . import config
from .agents import (
    AGENT_LABELS,
    CaseState,
    case_summary,
    data_retrieval,
    finalise,
    human_approval,
    knowledge,
    review,
    risk_analysis,
)
from .llm import get_llm
from .schemas import HumanDecision
from .store import get_store

WORKERS = ["data_retrieval", "risk_analysis", "knowledge", "case_summary", "review", "human_approval", "finalise"]


def route(state: CaseState) -> tuple[str, str, dict]:
    """Decide the next agent. Returns (next, reason, state updates)."""
    done = set(state.get("completed", []))
    if "data_retrieval" not in done:
        return "data_retrieval", "start by gathering the case, customer and transaction data", {}
    if "risk_analysis" not in done:
        return "risk_analysis", f"{len(state.get('evidence', []))} evidence items are ready for indicator analysis", {}
    if "knowledge" not in done:
        return "knowledge", f"score {state['risk']['score']} ({state['risk']['disposition']}): find the handbook guidance that applies", {}
    human = state.get("human")
    if human and human.get("decision") in ("approve", "reject"):
        return "finalise", f"reviewer decision: {human['decision']}", {}
    if not state.get("summary") or state.get("needs_redraft"):
        why = "draft the case summary" if not state.get("summary") else "revise the summary: " + "; ".join(state.get("feedback", []))[:200]
        return "case_summary", why, {}
    if state.get("reviewed_version") != state.get("summary_version"):
        return "review", f"check summary version {state['summary_version']} before it goes to a person", {}
    rv = state["review"]
    if not rv["passed"]:
        feedback = [f"[{i['check']}] {i['detail']}" for i in rv["issues"]]
        if state.get("summary_attempts", 0) < config.MAX_SUMMARY_ATTEMPTS:
            return (
                "case_summary",
                f"review found {len(rv['issues'])} issue(s); send the summary back for revision",
                {"needs_redraft": True, "feedback": feedback},
            )
        if not state.get("force_template"):
            return (
                "case_summary",
                "review still failing after the maximum number of revisions; fall back to the template writer",
                {"needs_redraft": True, "force_template": True, "feedback": feedback},
            )
        return "human_approval", "review issues remain after fallback; a person must decide (issues shown)", {}
    return "human_approval", "review passed; waiting for a human decision", {}


def orchestrator(state: CaseState) -> dict:
    nxt, why, updates = route(state)
    store = get_store()
    store.emit(state["run_id"], "orchestrator", "routing", f"→ {AGENT_LABELS[nxt]}: {why}", {"next": nxt})
    if nxt == "human_approval":
        store.update_run(
            state["run_id"],
            status="awaiting_approval",
            disposition=state["risk"]["disposition"],
            score=state["risk"]["score"],
            summary=state["summary"],
            review=state["review"],
            writer=state["summary"]["writer"],
        )
        store.emit(state["run_id"], "human_approval", "awaiting_approval", "Waiting for a reviewer: approve, request changes or reject")
    return {"next": nxt, **updates}


def build_graph(checkpointer=None):
    g = StateGraph(CaseState)
    g.add_node("orchestrator", orchestrator)
    io_retry = RetryPolicy(max_attempts=2, retry_on=sqlite3.OperationalError)
    g.add_node("data_retrieval", data_retrieval, retry_policy=io_retry)
    g.add_node("risk_analysis", risk_analysis)
    g.add_node("knowledge", knowledge, retry_policy=io_retry)
    g.add_node("case_summary", case_summary)
    g.add_node("review", review)
    g.add_node("human_approval", human_approval)
    g.add_node("finalise", finalise)
    g.add_edge(START, "orchestrator")
    g.add_conditional_edges("orchestrator", lambda s: s["next"], {w: w for w in WORKERS})
    for w in WORKERS[:-1]:
        g.add_edge(w, "orchestrator")
    g.add_edge("finalise", END)
    return g.compile(checkpointer=checkpointer)


def mermaid() -> str:
    return build_graph().get_graph().draw_mermaid()


class CaseNotFound(KeyError):
    pass


class RunStateError(RuntimeError):
    pass


class Service:
    """Starts, resumes and records workflow runs in background threads."""

    def __init__(self, max_workers: int = 2):
        config.STATE_DIR.mkdir(parents=True, exist_ok=True)
        self._cp_con = sqlite3.connect(config.STATE_DIR / "checkpoints.db", check_same_thread=False)
        self.saver = SqliteSaver(self._cp_con)
        self.graph = build_graph(self.saver)
        self.pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="run")
        self.store = get_store()
        self._lock = threading.Lock()
        # Runs that were mid-flight when the process stopped can be resumed from their last checkpoint.
        for r in self.store.list_runs():
            if r["status"] in ("queued", "running"):
                self.store.update_run(r["run_id"], status="failed", error="interrupted by a restart; resume continues from the last checkpoint")

    @staticmethod
    def _cfg(run_id: str) -> dict:
        return {"configurable": {"thread_id": run_id}, "recursion_limit": 60}

    def start(self, case_id: str, options: dict) -> str:
        from .tools import get_case

        try:
            get_case.invoke({"case_id": case_id})
        except Exception as e:
            raise CaseNotFound(case_id) from e
        writer = "template (no LLM)" if options.get("writer") == "template" else get_llm()[1].label
        run_id = self.store.create_run(case_id, writer, options)
        self.store.emit(run_id, "orchestrator", "run_start", f"Run {run_id} started for {case_id}", {"options": options, "writer": writer})
        initial: CaseState = {
            "case_id": case_id,
            "run_id": run_id,
            "options": options,
            "completed": [],
            "evidence": [],
            "data_gaps": [],
            "summary_version": 0,
            "summary_attempts": 0,
            "human_rounds": 0,
            "reviewer_comments": [],
        }
        self.pool.submit(self._execute, run_id, initial)
        return run_id

    def _execute(self, run_id: str, payload) -> None:
        self.store.update_run(run_id, status="running", error=None)
        try:
            self.graph.invoke(payload, self._cfg(run_id))
            snap = self.graph.get_state(self._cfg(run_id))
            if snap.next:  # paused at the human approval interrupt
                return
            outcome = snap.values.get("outcome", "")
            self.store.update_run(
                run_id,
                status="approved" if outcome.startswith("approved") else "rejected",
                outcome=outcome,
                summary=snap.values.get("summary"),
                review=snap.values.get("review"),
            )
        except Exception as e:
            self.store.emit(
                run_id,
                "orchestrator",
                "run_failed",
                f"Run failed: {type(e).__name__}: {e}. It can be resumed from the last checkpoint.",
                {"traceback": traceback.format_exc()[-2000:]},
            )
            self.store.update_run(run_id, status="failed", error=f"{type(e).__name__}: {e}")

    def decide(self, run_id: str, decision: HumanDecision) -> None:
        with self._lock:
            run = self.store.get_run(run_id)
            if not run:
                raise RunStateError("unknown run")
            if run["status"] != "awaiting_approval":
                raise RunStateError(f"run is {run['status']}, not awaiting approval")
            self.store.update_run(run_id, status="running")
        self.pool.submit(self._execute, run_id, Command(resume=decision.model_dump()))

    def resume(self, run_id: str) -> None:
        run = self.store.get_run(run_id)
        if not run or run["status"] != "failed":
            raise RunStateError("only failed runs can be resumed")
        self.store.emit(run_id, "orchestrator", "run_resumed", "Resuming from the last checkpoint")
        self.pool.submit(self._execute, run_id, None)

    def state(self, run_id: str) -> dict:
        return dict(self.graph.get_state(self._cfg(run_id)).values)

    def run_sync(self, case_id: str, options: dict, decision: HumanDecision | None = None) -> tuple[str, dict]:
        """Run to the approval pause (and optionally through a decision) in the calling thread. Used by tests and evaluation."""
        writer = "template (no LLM)" if options.get("writer") == "template" else get_llm()[1].label
        run_id = self.store.create_run(case_id, writer, options)
        initial: CaseState = {
            "case_id": case_id,
            "run_id": run_id,
            "options": options,
            "completed": [],
            "evidence": [],
            "data_gaps": [],
            "summary_version": 0,
            "summary_attempts": 0,
            "human_rounds": 0,
            "reviewer_comments": [],
        }
        self._execute(run_id, initial)
        if decision is not None and self.store.get_run(run_id)["status"] == "awaiting_approval":
            self.store.update_run(run_id, status="running")
            self._execute(run_id, Command(resume=decision.model_dump()))
        return run_id, self.state(run_id)


_service: Service | None = None
_service_lock = threading.Lock()


def get_service() -> Service:
    global _service
    with _service_lock:
        if _service is None:
            _service = Service()
        return _service
