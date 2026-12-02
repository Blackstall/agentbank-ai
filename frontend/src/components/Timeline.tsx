import { useEffect, useRef, useState } from "react";
import type { RunEvent } from "../api";

const AGENT: Record<string, string> = {
  orchestrator: "Orchestrator",
  data_retrieval: "Data Retrieval",
  risk_analysis: "Risk Analysis",
  knowledge: "Knowledge",
  case_summary: "Case Summary",
  review: "Review",
  human_approval: "Human",
  finalise: "Finalise",
};

const ICON: Record<string, string> = {
  run_start: "▶",
  routing: "↳",
  agent_start: "●",
  agent_end: "✓",
  agent_error: "✗",
  tool_call: "⚙",
  tool_result: "←",
  tool_retry: "↻",
  tool_error: "!",
  tool_skipped: "⤼",
  indicator: "◆",
  policy: "§",
  llm_call: "✦",
  llm_error: "!",
  reassessed: "↺",
  review_issue: "✗",
  review_warning: "⚠",
  review_result: "☑",
  fallback: "⤵",
  awaiting_approval: "⏸",
  human_decision: "✎",
  run_complete: "■",
  run_failed: "✗",
  run_resumed: "▶",
};

const FILTERS: Record<string, (e: RunEvent) => boolean> = {
  All: () => true,
  Agents: (e) => ["agent_start", "agent_end", "agent_error", "routing", "run_start", "awaiting_approval", "human_decision", "run_complete"].includes(e.type),
  Tools: (e) => e.type.startsWith("tool_"),
  LLM: (e) => e.type.startsWith("llm_") || e.type === "fallback" || e.type === "reassessed",
  "Issues & recovery": (e) => ["tool_retry", "tool_error", "tool_skipped", "agent_error", "review_issue", "review_warning", "fallback", "llm_error", "run_failed"].includes(e.type),
};

export function Timeline({ events, live }: { events: RunEvent[]; live: boolean }) {
  const [filter, setFilter] = useState("All");
  const [open, setOpen] = useState<number | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const t0 = events.length ? Date.parse(events[0].ts) : 0;
  useEffect(() => {
    if (live && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [events.length, live]);
  const shown = events.filter(FILTERS[filter]);
  return (
    <div className="card">
      <div className="card-h">
        <h2>Execution log</h2>
        <span className="muted small">{events.length} events</span>
        <span className="spacer" />
        <div className="filters">
          {Object.keys(FILTERS).map((f) => (
            <button key={f} className={f === filter ? "on" : ""} onClick={() => setFilter(f)}>
              {f}
            </button>
          ))}
        </div>
      </div>
      <div className="timeline" ref={box}>
        {shown.length === 0 && <div className="empty">No events yet. Run the investigation to see each agent and tool call here.</div>}
        {shown.map((e) => {
          const hasDetail = e.detail && Object.keys(e.detail).length > 0;
          return (
            <div key={e.seq} className={`tl-row ${e.type}`} onClick={() => hasDetail && setOpen(open === e.seq ? null : e.seq)} style={{ cursor: hasDetail ? "pointer" : "default" }}>
              <span className="t">+{((Date.parse(e.ts) - t0) / 1000).toFixed(2)}s</span>
              <span className="who">{AGENT[e.agent] ?? e.agent}</span>
              <span className="what">
                <span aria-hidden>{ICON[e.type] ?? "·"} </span>
                {e.title}
              </span>
              <span className="ms">{e.duration_ms != null ? `${e.duration_ms < 1000 ? e.duration_ms.toFixed(1) + " ms" : (e.duration_ms / 1000).toFixed(2) + " s"}` : ""}</span>
              {open === e.seq && (
                <div className="tl-detail">
                  <pre className="json">{JSON.stringify(e.detail, null, 2)}</pre>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
