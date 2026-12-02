import { useEffect, useState } from "react";
import { api } from "../api";
import { AgentGraph, deriveGraph } from "../components/AgentGraph";

const AGENTS: [string, string][] = [
  ["Orchestrator", "Rule-based supervisor. Decides which agent works next, sends failed drafts back for revision, falls back to the template writer after three failed reviews, and pauses for a person. It never uses the LLM to route, so the order of work is predictable and auditable."],
  ["Data Retrieval", "Runs the playbook for the case type (for example login events and payees for a takeover) through read-only tools, then follows up on what it finds, such as checking whether a new payee also receives money from other customers."],
  ["Risk Analysis", "Computes fictional indicators and a score from the evidence with deterministic rules. When an LLM is configured, the LLM may request up to two extra read-only lookups; the rules then re-assess. The LLM cannot change the score."],
  ["Knowledge", "Searches the fictional demo handbook (BM25) for the sections that apply to the case type and the strongest indicators."],
  ["Case Summary", "Writes the structured summary. With an LLM, the output is constrained to a JSON schema and validated with Pydantic, with one repair attempt. Without one, a template writer produces the same structure."],
  ["Review", "Checks the draft before a person sees it: every finding cites real evidence, every indicator is covered, every amount matches the evidence, actions are allowed for the disposition and case type, and no prohibited action is suggested."],
  ["Human approval", "A LangGraph interrupt. The run waits, checkpointed in SQLite, until a reviewer approves, requests changes (the summary is redrafted and reviewed again) or rejects."],
];

const GUARDRAILS = [
  "Tools are read-only: the bank database is opened in SQLite read-only mode, and no tool can move money, block an account or contact anyone.",
  "Recommended actions come from a fixed list and are never executed; the approval only records a decision.",
  "Indicators and the disposition are computed by code, not by the LLM.",
  "LLM tool calls are limited to an allow-list, validated against each tool's schema and capped at two per run.",
  "Every finding must cite evidence ids, and amounts are checked against the evidence.",
  "Tool failures are retried with backoff; persistent failures become disclosed data gaps instead of silent omissions.",
  "Human decisions go to an append-only audit log.",
];

export function About() {
  const [tools, setTools] = useState<{ name: string; description: string; args: string[] }[]>([]);
  const [evals, setEvals] = useState<Record<string, any>>({});
  useEffect(() => {
    api.graph().then((g) => setTools(g.tools)).catch(() => undefined);
    api.metrics().then((m) => setEvals(m.evaluation)).catch(() => undefined);
  }, []);
  const t = evals["test_template"]?.aggregate;
  const l = evals["test_llm"]?.aggregate;
  const o = evals["test_template_outage"]?.aggregate;
  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h1>How AgentBank AI works</h1>
          <p>
            A LangGraph workflow of specialised agents that investigates fictional banking alerts and prepares a structured, evidence-cited summary for a
            human reviewer. Agents can read; only people decide.
          </p>
        </div>
      </div>
      <div className="card">
        <div className="card-h"><h2>Workflow</h2><span className="muted small">supervisor pattern · every agent reports back to the Orchestrator</span></div>
        <div className="card-b"><AgentGraph g={deriveGraph([], undefined)} /></div>
      </div>
      <div className="grid2">
        <div className="card">
          <div className="card-h"><h2>Agents</h2></div>
          <div className="card-b">
            <ul className="agent-list">
              {AGENTS.map(([n, d]) => (
                <li key={n}><b>{n}.</b> <span className="muted">{d}</span></li>
              ))}
            </ul>
          </div>
        </div>
        <div className="stack">
          <div className="card">
            <div className="card-h"><h2>Guardrails</h2></div>
            <div className="card-b">
              <ul style={{ margin: 0, paddingLeft: 18 }}>
                {GUARDRAILS.map((g) => (
                  <li key={g} style={{ marginBottom: 6 }}>{g}</li>
                ))}
              </ul>
            </div>
          </div>
          <div className="card">
            <div className="card-h"><h2>Measured on 30 held-out cases</h2><span className="muted small">eval/run_eval.py · separate synthetic bank</span></div>
            <div className="card-b">
              {t ? (
                <div className="grid3">
                  <div className="stat card"><b>{t.disposition_accuracy_pct}%</b><span>disposition matches ground truth ({t.disposition_correct}/{t.cases})</span></div>
                  <div className="stat card"><b>{t.escalation_recall_pct}%</b><span>of cases that should escalate were escalated</span></div>
                  <div className="stat card"><b>{t.indicator_recall_pct}%</b><span>expected indicators found</span></div>
                  {l && <div className="stat card"><b>{l.review_first_pass_pct}%</b><span>LLM drafts passing review first time ({evals["test_llm"].writer})</span></div>}
                  {l && <div className="stat card"><b>{l.review_final_pass_pct}%</b><span>summaries passing review after the revision loop</span></div>}
                  {o && <div className="stat card"><b>{o.reached_approval}/{o.cases}</b><span>runs reaching approval during a simulated tool outage</span></div>}
                </div>
              ) : (
                <div className="muted">Evaluation results are not available.</div>
              )}
            </div>
          </div>
        </div>
      </div>
      <div className="card">
        <div className="card-h"><h2>Read-only tools ({tools.length})</h2></div>
        <div className="table-wrap">
          <table>
            <thead><tr><th>Tool</th><th>Arguments</th><th>Purpose</th></tr></thead>
            <tbody>
              {tools.map((x) => (
                <tr key={x.name}>
                  <td className="mono">{x.name}</td>
                  <td className="mono small">{x.args.join(", ")}</td>
                  <td className="small">{x.description}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
