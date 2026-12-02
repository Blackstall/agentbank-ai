# Architecture

## Components

| Module | Responsibility |
|---|---|
| `agentbank/data_gen.py` | Deterministic synthetic bank (pure Python `random`): customers, accounts, counterparties, transactions, beneficiaries, login events, cases, prior cases. Writes the dev bank (seed 7) and the held-out test bank (seed 2027), and the ground truth to `eval/truth_*.json` only. |
| `agentbank/tools.py` | 14 LangChain `@tool` functions with Pydantic argument schemas over a read-only SQLite connection (`mode=ro`). `LLM_FOLLOWUP_TOOLS` is the allow-list available to the LLM. |
| `agentbank/runner.py` | `ToolRunner`: allow-list check, argument validation, retries with exponential backoff for transient errors, data-gap recording, evidence ids, and fault injection for the outage demo. |
| `agentbank/risk.py` | Indicator rules and weights from handbook HB-02; `assess(evidence) → RiskAssessment`. |
| `agentbank/knowledge.py` | BM25 search over the handbook, split into passages (`HB-02 §4`). |
| `agentbank/schemas.py` | Pydantic models: `RiskAssessment`, `SummaryDraft`, `CaseSummary`, `ReviewResult`, `HumanDecision`; the action vocabulary and which actions each disposition allows. |
| `agentbank/llm.py` | Provider selection (OpenAI-compatible, Ollama, none). |
| `agentbank/agents.py` | The agent nodes, the template and LLM writers, and the review checks. |
| `agentbank/graph.py` | `StateGraph`, the orchestrator's `route()`, and `Service` (start, decide, resume, thread pool, SQLite checkpointer). |
| `agentbank/store.py` | Runs, events (execution log) and the append-only audit log. |
| `api/main.py` | FastAPI endpoints, rate limit, security headers, serves the built UI. |
| `frontend/` | React + TypeScript UI: case queue, workspace (agent graph, timeline, summary, approval, evidence drawer), runs, audit log, how it works. |

## Graph

```
START → orchestrator ─┬→ data_retrieval ─┐
                      ├→ risk_analysis  ─┤
                      ├→ knowledge      ─┤
                      ├→ case_summary   ─┤  every worker returns to the orchestrator
                      ├→ review         ─┤
                      ├→ human_approval ─┘  (interrupt)
                      └→ finalise → END
```

`route(state)` in `graph.py` is the whole orchestration policy:

1. `data_retrieval`, then `risk_analysis`, then `knowledge`, each once.
2. Human decision `approve` or `reject` → `finalise`.
3. No summary, or a redraft is needed (review issues or a `request_changes` comment) → `case_summary`.
4. Current summary version not yet reviewed → `review`.
5. Review failed and fewer than 3 attempts → `case_summary` with the review issues as feedback.
   After 3 attempts → `case_summary` with `force_template`. If even that fails → `human_approval` with the issues shown.
6. Reviewed and passed → `human_approval`, which calls `interrupt()`.

Each routing decision is logged with its reason. Nodes have a `RetryPolicy` for SQLite
`OperationalError`; other errors are logged as `agent_error` events. `GraphBubbleUp`
(the interrupt) is re-raised untouched.

## State

`CaseState` is a `TypedDict`. Lists that grow during a run (evidence, events, data gaps, handbook
passages) use add reducers. Each node returns only the keys it changed. The state is checkpointed to
`STATE_DIR/checkpoints.db` after every step, so a run waiting for approval survives a restart and is
resumed with `Command(resume=decision)`.

## Evidence and citations

Every successful tool call becomes an evidence item: `{id: "E7", tool, args, result, agent, why}`.
Indicators cite the ids they were computed from; summary findings must cite existing ids. When the
same tool and arguments appear twice, `EvidenceIndex.latest` prefers the playbook's call over an LLM
follow-up, so the model cannot replace the facts the indicators were computed from.

## Execution log

`Store.emit` writes events such as `run_start`, `agent_start`, `agent_end`, `tool_call`, `tool_result`,
`tool_retry`, `tool_error`, `tool_skipped`, `routing`, `indicator`, `llm_call`, `llm_error`, `fallback`,
`review_issue`, `review_result`, `awaiting_approval`, `human_decision` and `run_complete`. The UI polls `/api/runs/{id}?after=N` every 450 ms and draws the
timeline and the agent graph from these events.

## Why not let an LLM orchestrate?

A supervisor LLM choosing the next agent is common in demos, but it makes the path unpredictable and
harder to test, and it adds a failure mode (the model skipping review). Here the path is fixed by
code, and the LLM is used only where language is needed: writing the summary and suggesting a small
number of extra lookups.
