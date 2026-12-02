import { useState } from "react";
import { ACTION_LABEL, DISPOSITION_LABEL, type Evidence, type Finding, type Passage, type Review, type RunInfo, type Summary } from "../api";

function EvidenceChips({ ids, onOpen }: { ids: string[]; onOpen: (id: string) => void }) {
  return (
    <span className="row" style={{ display: "inline-flex", gap: 4, marginLeft: 6 }}>
      {ids.map((id) => (
        <button key={id} className="ev-chip" onClick={() => onOpen(id)} title="Show the tool result behind this finding">
          {id}
        </button>
      ))}
    </span>
  );
}

function FindingList({ items, onOpen }: { items: Finding[]; onOpen: (id: string) => void }) {
  return (
    <ul className="findings">
      {items.map((f, i) => (
        <li key={i}>
          {f.indicator_id && <span className="tag grey mono" style={{ marginRight: 6 }}>{f.indicator_id}</span>}
          {f.statement}
          <EvidenceChips ids={f.evidence_ids} onOpen={onOpen} />
        </li>
      ))}
    </ul>
  );
}

export function SummaryPanel({ run, onEvidence, onPassage }: { run: RunInfo; onEvidence: (id: string) => void; onPassage: (id: string) => void }) {
  const s = run.summary as Summary;
  const rv = run.review as Review | null;
  const r = s.risk;
  const pos = Math.max(0, Math.min(100, ((r.score + 40) / 200) * 100));
  return (
    <div className="card">
      <div className="card-h">
        <h2>Investigation summary</h2>
        <span className={`tag ${s.writer.startsWith("llm") ? "llm" : "grey"}`}>{s.writer.startsWith("llm") ? `Written by ${s.writer.slice(4)}` : "Template writer (no LLM)"}</span>
        <span className="spacer" />
        <span className={`disp ${r.disposition}`}>{DISPOSITION_LABEL[r.disposition]}</span>
      </div>
      <div className="card-b stack">
        <div>
          <h2 style={{ fontSize: 17 }}>{s.headline}</h2>
          <p style={{ margin: "6px 0 0" }}>{s.overview}</p>
        </div>
        <div className="score" title="Fictional indicator score: below 25 close, 25–59 request information, 60+ escalate">
          <span className="small muted">Risk score</span>
          <b style={{ fontSize: 18, minWidth: 36 }}>{r.score}</b>
          <div className="score-bar">
            <i style={{ left: `calc(${pos}% - 2px)` }} />
          </div>
          <span className="small muted">0 · 25 · 60</span>
        </div>
        {r.policy_notes.map((n, i) => (
          <div key={i} className="notice info">{n}</div>
        ))}
        <div>
          <h3>Key findings</h3>
          <FindingList items={s.key_findings} onOpen={onEvidence} />
        </div>
        {s.mitigating_factors.length > 0 && (
          <div>
            <h3>Mitigating factors</h3>
            <FindingList items={s.mitigating_factors} onOpen={onEvidence} />
          </div>
        )}
        <div>
          <h3>Recommended next steps (not executed)</h3>
          <div className="row" style={{ marginTop: 6 }}>
            {s.recommended_actions.map((a) => (
              <span key={a} className="tag">{ACTION_LABEL[a] ?? a}</span>
            ))}
          </div>
        </div>
        {s.open_questions.length > 0 && (
          <div>
            <h3>Open questions</h3>
            <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>
              {s.open_questions.map((q, i) => (
                <li key={i}>{q}</li>
              ))}
            </ul>
          </div>
        )}
        {s.data_gaps.length > 0 && (
          <div className="notice warn">
            <b>Data gaps:</b> {s.data_gaps.join("; ")}
          </div>
        )}
        <div>
          <h3>Handbook references</h3>
          <div className="row" style={{ marginTop: 6 }}>
            {s.handbook_references.map((p) => (
              <button key={p} className="ev-chip" onClick={() => onPassage(p)}>{p}</button>
            ))}
          </div>
        </div>
        {s.reviewer_comments.length > 0 && (
          <div className="notice info">
            <b>Reviewer comments:</b> {s.reviewer_comments.join(" · ")}
          </div>
        )}
        {rv && (
          <div>
            <h3>
              Review agent: {rv.passed ? <span className="tag ok">passed</span> : <span className="tag err">{rv.issues.length} issue(s)</span>}
            </h3>
            <ul className="checklist" style={{ marginTop: 6 }}>
              {rv.checks_run.map((c) => (
                <li key={c} className={rv.issues.some((i) => i.check === c) ? "fail" : ""}>{c.replace(/_/g, " ")}</li>
              ))}
            </ul>
            {rv.issues.map((i, k) => (
              <div key={k} className="notice err small" style={{ marginTop: 6 }}>[{i.check}] {i.detail}</div>
            ))}
            {rv.warnings.map((w, k) => (
              <div key={k} className="notice warn small" style={{ marginTop: 6 }}>{w}</div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

export function ApprovalPanel({ run, onDecide, busy }: { run: RunInfo; onDecide: (d: string, reviewer: string, comment: string) => void; busy: boolean }) {
  const [reviewer, setReviewer] = useState("Demo reviewer");
  const [comment, setComment] = useState("");
  if (run.status === "approved" || run.status === "rejected") {
    return (
      <div className={`notice ${run.status === "approved" ? "ok" : "err"}`}>
        <b>{run.status === "approved" ? "Approved" : "Rejected"}.</b> The decision is recorded in the audit log. AgentBank executed no action: any follow-up is
        carried out by people outside this system.
      </div>
    );
  }
  if (run.status !== "awaiting_approval") return null;
  return (
    <div className="card" style={{ borderColor: "#E2CFA8" }}>
      <div className="card-h" style={{ background: "var(--warn-soft)" }}>
        <h2>Human approval required</h2>
        <span className="small muted">The workflow is paused. Nothing happens until a person decides.</span>
      </div>
      <div className="card-b stack">
        <div className="row">
          <label className="small muted" htmlFor="reviewer">Reviewer</label>
          <input id="reviewer" type="text" value={reviewer} maxLength={60} onChange={(e) => setReviewer(e.target.value)} />
        </div>
        <textarea placeholder="Comment (required when requesting changes)" value={comment} maxLength={1000} onChange={(e) => setComment(e.target.value)} />
        <div className="row">
          <button className="btn ok" disabled={busy || !reviewer.trim()} onClick={() => onDecide("approve", reviewer, comment)}>Approve recommendation</button>
          <button className="btn" disabled={busy || !reviewer.trim() || !comment.trim()} onClick={() => onDecide("request_changes", reviewer, comment)}>
            Request changes
          </button>
          <button className="btn danger" disabled={busy || !reviewer.trim()} onClick={() => onDecide("reject", reviewer, comment)}>Reject</button>
        </div>
      </div>
    </div>
  );
}

export function Drawer({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  return (
    <div className="drawer-bg" onClick={onClose}>
      <div className="drawer" onClick={(e) => e.stopPropagation()} role="dialog" aria-label={title}>
        <div className="card-h">
          <h2>{title}</h2>
          <span className="spacer" />
          <button className="btn small" onClick={onClose}>Close</button>
        </div>
        <div className="card-b">{children}</div>
      </div>
    </div>
  );
}

export function EvidenceView({ ev }: { ev: Evidence }) {
  return (
    <div className="stack">
      <dl className="kv">
        <dt>Tool</dt>
        <dd className="mono">{ev.tool}</dd>
        <dt>Called by</dt>
        <dd>{ev.agent.replace("_", " ")}</dd>
        <dt>Arguments</dt>
        <dd className="mono">{JSON.stringify(ev.args)}</dd>
        <dt>Summary</dt>
        <dd>{ev.summary}</dd>
      </dl>
      <pre className="json">{JSON.stringify(ev.result, null, 2)}</pre>
    </div>
  );
}

export function PassageView({ p }: { p: Passage }) {
  return (
    <div className="stack">
      <div className="muted small">{p.document}</div>
      <h2>{p.section}</h2>
      <p>{p.text}</p>
      <div className="notice info small">Fictional demo handbook written for this project. It is not the policy of any bank.</div>
    </div>
  );
}
