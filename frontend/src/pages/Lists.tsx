import { useEffect, useState } from "react";
import { api, DISPOSITION_LABEL, fmtTs, STATUS_LABEL, TYPE_LABEL, type AuditRow, type CaseRow, type RunInfo } from "../api";

export function Cases({ navigate }: { navigate: (h: string) => void }) {
  const [rows, setRows] = useState<CaseRow[] | null>(null);
  const [type, setType] = useState("all");
  const [err, setErr] = useState("");
  useEffect(() => {
    api.cases().then(setRows).catch((e) => setErr(String(e.message ?? e)));
  }, []);
  const shown = (rows ?? []).filter((r) => type === "all" || r.case_type === type);
  return (
    <div>
      <div className="page-head">
        <div>
          <h1>Investigation cases</h1>
          <p>
            Fictional alerts on a synthetic bank. Open a case and run the investigation: six agents gather evidence with read-only tools, assess risk indicators,
            check the demo handbook and draft a summary that a person must approve.
          </p>
        </div>
        <span className="spacer" />
        <select value={type} onChange={(e) => setType(e.target.value)} aria-label="Filter by case type">
          <option value="all">All case types</option>
          {Object.entries(TYPE_LABEL).map(([k, v]) => (
            <option key={k} value={k}>{v}</option>
          ))}
        </select>
      </div>
      {err && <div className="notice err">{err}</div>}
      <div className="card table-wrap">
        <table>
          <thead>
            <tr>
              <th>Case</th>
              <th>Type</th>
              <th>Customer</th>
              <th>Alert</th>
              <th>Priority</th>
              <th>Opened</th>
              <th>Latest run</th>
            </tr>
          </thead>
          <tbody>
            {rows === null && (
              <tr><td colSpan={7} className="empty">Loading…</td></tr>
            )}
            {shown.map((r) => (
              <tr key={r.case_id} className="click" onClick={() => navigate(`#/cases/${r.case_id}`)}>
                <td className="mono"><a href={`#/cases/${r.case_id}`}>{r.case_id}</a></td>
                <td>{TYPE_LABEL[r.case_type]}</td>
                <td>
                  {r.customer_name}
                  <div className="muted small">{r.segment}</div>
                </td>
                <td className="small">{r.alert_reason}</td>
                <td><span className={`tag ${r.priority === "high" ? "err" : r.priority === "medium" ? "warn" : "grey"}`}>{r.priority}</span></td>
                <td className="mono small">{fmtTs(r.opened_ts)}</td>
                <td>
                  {r.latest_run ? (
                    <div className="row">
                      <span className="small">{STATUS_LABEL[r.latest_run.status]}</span>
                      {r.latest_run.disposition && <span className={`disp ${r.latest_run.disposition}`}>{DISPOSITION_LABEL[r.latest_run.disposition]}</span>}
                    </div>
                  ) : (
                    <span className="muted small">not run</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function Runs({ navigate }: { navigate: (h: string) => void }) {
  const [rows, setRows] = useState<RunInfo[] | null>(null);
  useEffect(() => {
    const load = () => api.runs().then(setRows).catch(() => undefined);
    load();
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, []);
  return (
    <div>
      <div className="page-head">
        <div>
          <h1>Workflow runs</h1>
          <p>Every run of the agent workflow, its status and the recommended disposition. Runs reset when the demo server restarts.</p>
        </div>
      </div>
      <div className="card table-wrap">
        <table>
          <thead>
            <tr>
              <th>Run</th>
              <th>Case</th>
              <th>Status</th>
              <th>Disposition</th>
              <th className="num">Score</th>
              <th>Writer</th>
              <th>Options</th>
              <th>Started</th>
            </tr>
          </thead>
          <tbody>
            {rows?.length === 0 && (
              <tr><td colSpan={8} className="empty">No runs yet. Open a case and run the investigation.</td></tr>
            )}
            {rows?.map((r) => (
              <tr key={r.run_id} className="click" onClick={() => navigate(`#/cases/${r.case_id}?run=${r.run_id}`)}>
                <td className="mono">{r.run_id}</td>
                <td className="mono">{r.case_id}</td>
                <td>{STATUS_LABEL[r.status]}</td>
                <td>{r.disposition ? <span className={`disp ${r.disposition}`}>{DISPOSITION_LABEL[r.disposition]}</span> : "–"}</td>
                <td className="num">{r.score ?? "–"}</td>
                <td className="small">{r.writer}</td>
                <td className="small">{r.options.simulate_outage ? <span className="tag warn">outage</span> : ""}</td>
                <td className="mono small">{fmtTs(r.created_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function Audit() {
  const [rows, setRows] = useState<AuditRow[] | null>(null);
  useEffect(() => {
    api.audit().then(setRows).catch(() => undefined);
  }, []);
  return (
    <div>
      <div className="page-head">
        <div>
          <h1>Audit log</h1>
          <p>Human decisions on agent recommendations. The table is append-only: database triggers block updates and deletes.</p>
        </div>
      </div>
      <div className="card table-wrap">
        <table>
          <thead>
            <tr>
              <th>Time (UTC)</th>
              <th>Run</th>
              <th>Case</th>
              <th>Reviewer</th>
              <th>Decision</th>
              <th>Disposition</th>
              <th>Version</th>
              <th>Comment</th>
            </tr>
          </thead>
          <tbody>
            {rows?.length === 0 && (
              <tr><td colSpan={8} className="empty">No decisions recorded yet.</td></tr>
            )}
            {rows?.map((a) => (
              <tr key={a.id}>
                <td className="mono small">{fmtTs(a.ts)}</td>
                <td className="mono small"><a href={`#/cases/${a.case_id}?run=${a.run_id}`}>{a.run_id}</a></td>
                <td className="mono small">{a.case_id}</td>
                <td>{a.reviewer}</td>
                <td><span className={`tag ${a.decision === "approve" ? "ok" : a.decision === "reject" ? "err" : "warn"}`}>{a.decision.replace("_", " ")}</span></td>
                <td className="small">{a.disposition}</td>
                <td className="num">v{a.summary_version}</td>
                <td className="small">{a.comment}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
