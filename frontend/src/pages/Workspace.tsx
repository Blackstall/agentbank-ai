import { useCallback, useEffect, useRef, useState } from "react";
import { api, fmtTs, rm, STATUS_LABEL, TYPE_LABEL, type CaseDetail, type Evidence, type Passage, type RunEvent, type RunInfo } from "../api";
import { AgentGraph, deriveGraph } from "../components/AgentGraph";
import { ApprovalPanel, Drawer, EvidenceView, PassageView, SummaryPanel } from "../components/Summary";
import { Timeline } from "../components/Timeline";

const LIVE = new Set(["queued", "running"]);

export function Workspace({ caseId, runParam, evParam, navigate }: { caseId: string; runParam: string | null; evParam?: string | null; navigate: (h: string) => void }) {
  const [detail, setDetail] = useState<CaseDetail | null>(null);
  const [run, setRun] = useState<RunInfo | null>(null);
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [evidence, setEvidence] = useState<Evidence[]>([]);
  const [knowledge, setKnowledge] = useState<Passage[]>([]);
  const [handbook, setHandbook] = useState<Passage[]>([]);
  const [writer, setWriter] = useState("auto");
  const [outage, setOutage] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [drawer, setDrawer] = useState<{ kind: "ev" | "hb"; id: string } | null>(evParam ? { kind: "ev", id: evParam } : null);
  const lastSeq = useRef(0);
  const runId = runParam ?? detail?.runs[0]?.run_id ?? null;

  useEffect(() => {
    api.caseDetail(caseId).then(setDetail).catch((e) => setErr(String(e.message ?? e)));
    api.handbook().then(setHandbook).catch(() => undefined);
  }, [caseId]);

  // Load and poll the selected run.
  useEffect(() => {
    setRun(null);
    setEvents([]);
    setEvidence([]);
    lastSeq.current = 0;
    if (!runId) return;
    let stop = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const r = await api.run(runId, lastSeq.current);
        if (stop) return;
        setRun(r.run);
        if (r.events.length) {
          lastSeq.current = r.events[r.events.length - 1].seq;
          setEvents((prev) => [...prev, ...r.events]);
        }
        if (LIVE.has(r.run.status)) {
          timer = setTimeout(tick, 450);
        } else {
          const [ev, d] = await Promise.all([api.evidence(runId), api.caseDetail(caseId)]);
          if (!stop) {
            setEvidence(ev.evidence);
            setKnowledge(ev.knowledge);
            setDetail(d);
          }
        }
      } catch (e) {
        if (!stop) setErr(String((e as Error).message ?? e));
      }
    };
    tick();
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [runId, busy, caseId]);

  const start = useCallback(async () => {
    setErr("");
    try {
      const { run_id } = await api.startRun(caseId, { writer, simulate_outage: outage });
      navigate(`#/cases/${caseId}?run=${run_id}`);
      setDetail(await api.caseDetail(caseId));
    } catch (e) {
      setErr(String((e as Error).message ?? e));
    }
  }, [caseId, writer, outage, navigate]);

  const decide = useCallback(
    async (decision: string, reviewer: string, comment: string) => {
      if (!runId) return;
      setBusy(true);
      setErr("");
      try {
        await api.decide(runId, { decision, reviewer, comment });
      } catch (e) {
        setErr(String((e as Error).message ?? e));
      }
      setBusy(false);
    },
    [runId],
  );

  if (!detail) return <div className="empty">{err || "Loading case…"}</div>;
  const c = detail.case;
  const g = deriveGraph(events, run?.status);
  const live = !!run && LIVE.has(run.status);
  const evById = (id: string) => evidence.find((e) => e.id === id);
  const passage = (id: string) => knowledge.find((p) => p.passage_id === id) ?? handbook.find((p) => p.passage_id === id);

  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <a href="#/cases" className="small">← All cases</a>
          <h1>
            {c.case_id} · {TYPE_LABEL[c.case_type]}
          </h1>
          <p>{c.alert_reason}</p>
        </div>
      </div>

      <div className="case-head">
        <div className="card">
          <div className="card-h">
            <h2>Triggering transactions</h2>
            <span className={`tag ${c.priority === "high" ? "err" : c.priority === "medium" ? "warn" : "grey"}`}>{c.priority} priority</span>
            <span className="muted small">opened {fmtTs(c.opened_ts)}</span>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Dir</th>
                  <th>Counterparty</th>
                  <th>Channel</th>
                  <th className="num">Amount</th>
                </tr>
              </thead>
              <tbody>
                {c.trigger_transactions.map((t) => (
                  <tr key={t.txn_id}>
                    <td className="mono">{fmtTs(t.ts)}</td>
                    <td>{t.direction === "out" ? "out" : "in"}</td>
                    <td>
                      {t.counterparty_name}
                      <div className="muted small">{t.description}{t.country !== "MY" ? ` · ${t.country}` : ""}</div>
                    </td>
                    <td className="small">{t.channel.replace("_", " ")}</td>
                    <td className="num">{rm(t.amount_myr)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
        <div className="card">
          <div className="card-h">
            <h2>Customer</h2>
            <span className="tag grey">synthetic</span>
          </div>
          <div className="card-b stack">
            <dl className="kv">
              <dt>Name</dt>
              <dd>{detail.customer.name}</dd>
              <dt>Segment</dt>
              <dd>{detail.customer.segment} · {detail.customer.occupation}</dd>
              <dt>Customer for</dt>
              <dd>{detail.customer.tenure_days.toLocaleString()} days · {detail.customer.city}</dd>
              <dt>Risk rating</dt>
              <dd>{detail.customer.risk_rating}</dd>
              <dt>Expected volume</dt>
              <dd>{rm(detail.customer.expected_monthly_volume_myr)} / month</dd>
            </dl>
            {c.customer_statement && <div className="statement">“{c.customer_statement}”</div>}
          </div>
        </div>
      </div>

      <div className="card">
        <div className="card-h">
          <div className="run-bar">
            <button className="btn primary" onClick={start} disabled={live}>
              {live ? "Investigation running…" : detail.runs.length ? "Run again" : "Run investigation"}
            </button>
            <label className="small">
              Writer{" "}
              <select value={writer} onChange={(e) => setWriter(e.target.value)} aria-label="Summary writer">
                <option value="auto">Auto (LLM if configured)</option>
                <option value="template">Template only</option>
              </select>
            </label>
            <label className="check" title="Makes get_login_events fail twice (recovered by retry) and get_prior_cases fail permanently (recorded as a data gap)">
              <input type="checkbox" checked={outage} onChange={(e) => setOutage(e.target.checked)} /> Simulate tool outage
            </label>
          </div>
          <span className="spacer" />
          {detail.runs.length > 0 && (
            <label className="small">
              Run{" "}
              <select value={runId ?? ""} onChange={(e) => navigate(`#/cases/${caseId}?run=${e.target.value}`)} aria-label="Select run">
                {detail.runs.map((r) => (
                  <option key={r.run_id} value={r.run_id}>
                    {r.run_id} · {STATUS_LABEL[r.status]} · {fmtTs(r.created_at)}
                  </option>
                ))}
              </select>
            </label>
          )}
          {run && <span className={`tag ${run.status === "failed" ? "err" : run.status === "awaiting_approval" ? "warn" : live ? "" : "ok"}`}>{STATUS_LABEL[run.status]}</span>}
        </div>
        <div className="card-b">
          <AgentGraph g={g} />
          {run?.status === "failed" && (
            <div className="notice err" style={{ marginTop: 8 }}>
              Run failed: {run.error}{" "}
              <button className="btn small" onClick={() => api.resume(run.run_id).then(() => setBusy((b) => !b))}>Resume from last checkpoint</button>
            </div>
          )}
        </div>
      </div>

      {err && <div className="notice err">{err}</div>}

      <div className="ws-grid">
        <Timeline events={events} live={live} />
        <div className="stack">
          {run?.summary ? (
            <>
              <ApprovalPanel run={run} onDecide={decide} busy={busy || live} />
              <SummaryPanel run={run} onEvidence={(id) => setDrawer({ kind: "ev", id })} onPassage={(id) => setDrawer({ kind: "hb", id })} />
            </>
          ) : (
            <div className="card">
              <div className="empty">
                {live ? "The agents are working. The summary appears when the Review agent has checked it." : "Run the investigation to produce a reviewed case summary."}
              </div>
            </div>
          )}
        </div>
      </div>

      {drawer?.kind === "ev" && (
        <Drawer title={`Evidence ${drawer.id}`} onClose={() => setDrawer(null)}>
          {evById(drawer.id) ? <EvidenceView ev={evById(drawer.id)!} /> : <div className="muted">Loading evidence…</div>}
        </Drawer>
      )}
      {drawer?.kind === "hb" && (
        <Drawer title={drawer.id} onClose={() => setDrawer(null)}>
          {passage(drawer.id) ? <PassageView p={passage(drawer.id)!} /> : <div className="muted">Not found.</div>}
        </Drawer>
      )}
    </div>
  );
}
