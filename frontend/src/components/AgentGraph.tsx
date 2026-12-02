import type { RunEvent, RunStatus } from "../api";

export type NodeState = "idle" | "running" | "done" | "error" | "waiting";

const WORKERS: { id: string; label: string; sub: string }[] = [
  { id: "data_retrieval", label: "Data Retrieval", sub: "read-only tools" },
  { id: "risk_analysis", label: "Risk Analysis", sub: "indicators + score" },
  { id: "knowledge", label: "Knowledge", sub: "handbook search" },
  { id: "case_summary", label: "Case Summary", sub: "structured output" },
  { id: "review", label: "Review", sub: "completeness checks" },
  { id: "human_approval", label: "Human approval", sub: "approve / return / reject" },
  { id: "finalise", label: "Finalise", sub: "record decision" },
];

export interface GraphState {
  nodes: Record<string, { state: NodeState; runs: number; ms: number }>;
  activeEdge: string | null;
  revisions: number;
  tools: number;
}

export function deriveGraph(events: RunEvent[], status: RunStatus | undefined): GraphState {
  const nodes: GraphState["nodes"] = {};
  const get = (a: string) => (nodes[a] ??= { state: "idle", runs: 0, ms: 0 });
  let activeEdge: string | null = null;
  let summaries = 0;
  let tools = 0;
  for (const e of events) {
    const n = get(e.agent);
    switch (e.type) {
      case "agent_start":
        n.state = "running";
        n.runs += 1;
        if (e.agent === "case_summary") summaries += 1;
        break;
      case "agent_end":
        n.state = "done";
        n.ms += e.duration_ms ?? 0;
        break;
      case "agent_error":
        n.state = "error";
        break;
      case "routing":
        get("orchestrator").runs += 1;
        activeEdge = String(e.detail.next ?? "");
        break;
      case "tool_call":
        tools += 1;
        break;
      case "awaiting_approval":
        get("human_approval").state = "waiting";
        break;
      case "human_decision":
        get("human_approval").state = "done";
        get("human_approval").runs += 1;
        break;
      case "run_complete":
        get("finalise").state = "done";
        break;
      case "run_failed":
        get("orchestrator").state = "error";
        break;
    }
  }
  const orch = get("orchestrator");
  if (orch.state !== "error") {
    orch.state = status === "running" || status === "queued" ? "running" : status === "awaiting_approval" ? "waiting" : events.length ? "done" : "idle";
  }
  if (status === "approved" || status === "rejected") activeEdge = null;
  return { nodes, activeEdge, revisions: Math.max(0, summaries - 1), tools };
}

export function AgentGraph({ g }: { g: GraphState }) {
  const W = 980;
  const top = { x: W / 2, y: 44 };
  const gap = W / WORKERS.length;
  const nodeW = 124;
  const nodeH = 50;
  const y = 168;
  const xs = WORKERS.map((_, i) => gap * i + gap / 2);
  const cls = (id: string) => `gnode ${g.nodes[id]?.state ?? "idle"}`;
  const count = (id: string) => {
    const n = g.nodes[id];
    if (!n || !n.runs) return "";
    return n.runs > 1 ? ` ×${n.runs}` : "";
  };
  const iSum = WORKERS.findIndex((w) => w.id === "case_summary");
  const iRev = WORKERS.findIndex((w) => w.id === "review");
  const orch = g.nodes["orchestrator"];
  return (
    <div className="graph-wrap" role="img" aria-label="Agent workflow status">
      <svg viewBox={`0 0 ${W} 250`}>
        <defs>
          <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
            <path d="M0,0 L10,5 L0,10 z" fill="#8A5A12" />
          </marker>
        </defs>
        {WORKERS.map((w, i) => (
          <path
            key={w.id}
            className={`gedge ${g.activeEdge === w.id ? "active" : ""}`}
            d={`M${top.x},${top.y + 22} C${top.x},${(top.y + y) / 2} ${xs[i]},${(top.y + y) / 2} ${xs[i]},${y - nodeH / 2}`}
          />
        ))}
        <path
          className="gedge loop"
          markerEnd="url(#arrow)"
          d={`M${xs[iRev]},${y + nodeH / 2} C${xs[iRev]},${y + 62} ${xs[iSum]},${y + 62} ${xs[iSum]},${y + nodeH / 2 + 2}`}
        />
        <text x={(xs[iRev] + xs[iSum]) / 2} y={y + 66} textAnchor="middle" fontSize="11" fill="#8A5A12">
          revise{g.revisions ? ` ×${g.revisions}` : ""}
        </text>
        <g className={cls("orchestrator")}>
          <rect x={top.x - 90} y={top.y - 24} width={180} height={48} rx={10} />
          <text x={top.x} y={top.y - 3} textAnchor="middle" fontWeight={600}>
            Orchestrator{orch?.runs ? ` · ${orch.runs} routes` : ""}
          </text>
          <text x={top.x} y={top.y + 14} textAnchor="middle" className="sub">
            supervisor · {g.tools} tool calls
          </text>
        </g>
        {WORKERS.map((w, i) => (
          <g key={w.id} className={cls(w.id)}>
            <rect x={xs[i] - nodeW / 2} y={y - nodeH / 2} width={nodeW} height={nodeH} rx={8} />
            <text x={xs[i]} y={y - 4} textAnchor="middle" fontWeight={600}>
              {w.label}
              {count(w.id)}
            </text>
            <text x={xs[i]} y={y + 13} textAnchor="middle" className="sub">
              {g.nodes[w.id]?.ms ? `${(g.nodes[w.id].ms / 1000).toFixed(2)} s` : w.sub}
            </text>
          </g>
        ))}
      </svg>
    </div>
  );
}
