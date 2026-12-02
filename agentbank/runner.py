"""Tool execution with validation, retries, fault injection and logging.

Every tool call made by an agent (or proposed by the LLM) goes through ToolRunner.call:

1. the tool name is checked against the registry (or an allow-list for LLM calls);
2. arguments are validated against the tool's schema; bad arguments are rejected, not retried;
3. transient failures (database busy, or a simulated outage) are retried with exponential backoff;
4. a call that still fails becomes a recorded data gap instead of crashing the workflow;
5. every successful result gets an evidence id (E1, E2, ...) that findings must cite.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time

from pydantic import ValidationError

from . import config
from .store import Store
from .tools import TOOLS, ToolInputError


class TransientToolError(RuntimeError):
    pass


# Simulated outage: tool -> number of consecutive failures before it recovers (99 = stays down for the run).
OUTAGE_PLAN = {"get_login_events": 2, "get_prior_cases": 99}

_fault_lock = threading.Lock()
_fault_counts: dict[tuple[str, str], int] = {}


def _inject(run_id: str, tool: str, plan: dict[str, int] | None) -> None:
    if not plan or tool not in plan:
        return
    with _fault_lock:
        n = _fault_counts.get((run_id, tool), 0)
        _fault_counts[(run_id, tool)] = n + 1
    if n < plan[tool]:
        raise TransientToolError(f"simulated outage: {tool} service unavailable (attempt {n + 1})")


def summarize(name: str, r: dict) -> str:
    try:
        match name:
            case "get_case":
                return f"{r['case_type']} case for {r['customer_id']}, {len(r['trigger_transactions'])} triggering transaction(s)"
            case "get_customer_profile":
                return f"{r['name']}, {r['segment']}, {r['occupation']}, customer for {r['tenure_days']} days, expected RM {r['expected_monthly_volume_myr']:,.0f}/month"
            case "get_accounts":
                return f"{len(r['accounts'])} account(s)"
            case "get_prior_cases":
                return f"{len(r['prior_cases'])} prior case(s)"
            case "get_transactions":
                return f"{r['count']} transactions in {r['window_days']} days; in RM {r['total_in_myr']:,.2f}, out RM {r['total_out_myr']:,.2f}"
            case "get_baseline_stats":
                med = r["outbound_median_myr"]
                return f"usual outbound median {'RM ' + format(med, ',.2f') if med else 'n/a'}; {r['avg_distinct_payers_per_week']} payers/week"
            case "get_inbound_sources":
                return f"{r['inbound_count']} inbound payments from {r['distinct_payers']} payers, RM {r['total_in_myr']:,.2f}"
            case "get_counterparty_history":
                return f"{r['name']}: paid {r['prior_payments_out']} time(s) before"
            case "get_counterparty_network":
                return f"{r['name']}: {r['distinct_sending_customers']} sending customer(s) in {r['window_days']} days"
            case "get_login_events":
                return f"{sum(r['event_counts'].values())} events, {len(r['devices'])} device(s), {len(r['non_routine_events'])} non-routine"
            case "get_beneficiaries":
                return f"{r['count']} saved payee(s)"
            case "get_card_history":
                return f"{r['card_transactions']} card payments, {len(r['online_devices'])} online device(s), {len(r['merchants'])} merchants"
            case "get_account_activity":
                return (
                    f"inactive {r['inactive_days_before_resumption']} days before resumption"
                    if r["inactive_days_before_resumption"] is not None
                    else "no recent activity"
                )
            case "search_handbook":
                return ", ".join(x["passage_id"] for x in r["results"]) or "no results"
    except Exception:
        pass
    return "ok"


def _preview(result: dict, limit: int = 6000) -> dict | str:
    s = json.dumps(result, default=str)
    return result if len(s) <= limit else s[:limit] + " ...(truncated)"


class ToolRunner:
    def __init__(self, store: Store, run_id: str, agent: str, evidence_count: int, faults: dict[str, int] | None = None):
        self.store, self.run_id, self.agent = store, run_id, agent
        self.next_index = evidence_count + 1
        self.faults = faults
        self.new_evidence: list[dict] = []
        self.gaps: list[str] = []
        self.calls = 0

    def call(self, name: str, args: dict, why: str = "", allowed: list[str] | None = None, source: str = "playbook") -> dict | None:
        self.calls += 1
        short = ", ".join(f"{k}={v}" for k, v in args.items())
        self.store.emit(self.run_id, self.agent, "tool_call", f"{name}({short})", {"tool": name, "args": args, "why": why, "source": source})
        if name not in TOOLS or (allowed is not None and name not in allowed):
            self.store.emit(self.run_id, self.agent, "tool_error", f"{name} rejected: not an allowed tool", {"tool": name, "kind": "unknown_tool"})
            return None
        tool = TOOLS[name]
        try:
            clean = tool.args_schema.model_validate(args).model_dump(exclude_none=True)
        except ValidationError as e:
            self.store.emit(
                self.run_id,
                self.agent,
                "tool_error",
                f"{name} rejected: invalid arguments",
                {"tool": name, "kind": "invalid_arguments", "error": e.errors(include_url=False, include_context=False)},
            )
            return None
        for attempt in range(1, config.TOOL_MAX_RETRIES + 1):
            t0 = time.perf_counter()
            try:
                _inject(self.run_id, name, self.faults)
                result = tool.invoke(clean)
                ms = (time.perf_counter() - t0) * 1000
                eid = f"E{self.next_index}"
                self.next_index += 1
                ev = {"id": eid, "tool": name, "args": clean, "ok": True, "result": result, "summary": summarize(name, result), "agent": self.agent}
                self.new_evidence.append(ev)
                self.store.emit(
                    self.run_id,
                    self.agent,
                    "tool_result",
                    f"{eid} · {name}: {ev['summary']}",
                    {"tool": name, "evidence_id": eid, "attempt": attempt, "result": _preview(result)},
                    ms,
                )
                return ev
            except ToolInputError as e:
                self.store.emit(self.run_id, self.agent, "tool_error", f"{name}: {e}", {"tool": name, "kind": "not_found", "error": str(e)})
                return None
            except (ValueError, TypeError, KeyError) as e:
                # Arguments that pass the schema but cannot be used, e.g. an LLM sending the string "null" as a timestamp.
                self.store.emit(
                    self.run_id,
                    self.agent,
                    "tool_error",
                    f"{name} rejected: unusable arguments ({e})",
                    {"tool": name, "kind": "invalid_arguments", "error": str(e)},
                )
                return None
            except (TransientToolError, sqlite3.OperationalError) as e:
                if attempt < config.TOOL_MAX_RETRIES:
                    backoff = 0.15 * 2 ** (attempt - 1)
                    self.store.emit(
                        self.run_id,
                        self.agent,
                        "tool_retry",
                        f"{name} failed ({e}); retry {attempt} in {backoff * 1000:.0f} ms",
                        {"tool": name, "attempt": attempt, "error": str(e), "backoff_ms": backoff * 1000},
                    )
                    time.sleep(backoff)
                    continue
                gap = f"{name}({short}) unavailable after {attempt} attempts"
                self.gaps.append(gap)
                self.store.emit(
                    self.run_id,
                    self.agent,
                    "tool_error",
                    f"{name} unavailable after {attempt} attempts; recorded as a data gap",
                    {"tool": name, "kind": "unavailable", "error": str(e)},
                )
                return None
        return None
