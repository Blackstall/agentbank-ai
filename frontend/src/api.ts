export type Disposition = "ESCALATE" | "REQUEST_INFORMATION" | "CLOSE_NO_CONCERN";
export type RunStatus = "queued" | "running" | "awaiting_approval" | "approved" | "rejected" | "failed";

export interface Health {
  status: string;
  version: string;
  cases: number;
  writer: string;
  writer_reason: string;
  tools: number;
  disclaimer: string;
}

export interface Txn {
  txn_id: string;
  ts: string;
  direction: "in" | "out";
  amount_myr: number;
  channel: string;
  counterparty_id: string;
  counterparty_name: string;
  counterparty_kind: string;
  description: string;
  device_id: string | null;
  country: string;
}

export interface CaseRow {
  case_id: string;
  case_type: string;
  opened_ts: string;
  priority: string;
  alert_reason: string;
  customer_id: string;
  customer_name: string;
  segment: string;
  latest_run: { run_id: string; status: RunStatus; disposition: Disposition | null; score: number | null; outcome: string | null; created_at: string } | null;
}

export interface CaseDetail {
  case: {
    case_id: string;
    case_type: string;
    opened_ts: string;
    customer_id: string;
    account_id: string;
    alert_reason: string;
    priority: string;
    customer_statement: string | null;
    trigger_transactions: Txn[];
  };
  customer: { name: string; segment: string; occupation: string; tenure_days: number; risk_rating: string; city: string; expected_monthly_volume_myr: number };
  runs: RunInfo[];
}

export interface Indicator {
  id: string;
  name: string;
  kind: "aggravating" | "mitigating";
  weight: number;
  detail: string;
  evidence_ids: string[];
}

export interface Finding {
  statement: string;
  evidence_ids: string[];
  indicator_id: string | null;
}

export interface Summary {
  case_id: string;
  writer: string;
  headline: string;
  overview: string;
  key_findings: Finding[];
  mitigating_factors: Finding[];
  recommended_actions: string[];
  open_questions: string[];
  risk: { score: number; disposition: Disposition; indicators: Indicator[]; policy_notes: string[]; not_evaluated: string[] };
  handbook_references: string[];
  data_gaps: string[];
  reviewer_comments: string[];
}

export interface Review {
  passed: boolean;
  checks_run: string[];
  issues: { check: string; detail: string }[];
  warnings: string[];
}

export interface RunInfo {
  run_id: string;
  case_id: string;
  status: RunStatus;
  created_at: string;
  updated_at: string;
  writer: string;
  options: { writer?: string; simulate_outage?: boolean };
  disposition: Disposition | null;
  score: number | null;
  summary: Summary | null;
  review: Review | null;
  outcome: string | null;
  error: string | null;
}

export interface RunEvent {
  seq: number;
  run_id: string;
  ts: string;
  agent: string;
  type: string;
  title: string;
  detail: Record<string, unknown>;
  duration_ms: number | null;
}

export interface Evidence {
  id: string;
  tool: string;
  args: Record<string, unknown>;
  ok: boolean;
  result: unknown;
  summary: string;
  agent: string;
}

export interface Passage {
  passage_id: string;
  document: string;
  section: string;
  text: string;
  evidence_id?: string;
}

export interface AuditRow {
  id: number;
  ts: string;
  run_id: string;
  case_id: string;
  reviewer: string;
  decision: string;
  comment: string;
  disposition: string | null;
  summary_version: number;
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...init });
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`;
    try {
      const j = await r.json();
      msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
    } catch {
      /* keep status text */
    }
    throw new Error(msg);
  }
  return r.json() as Promise<T>;
}

export const api = {
  health: () => req<Health>("/api/health"),
  cases: () => req<CaseRow[]>("/api/cases"),
  caseDetail: (id: string) => req<CaseDetail>(`/api/cases/${id}`),
  startRun: (id: string, body: { writer: string; simulate_outage: boolean }) =>
    req<{ run_id: string }>(`/api/cases/${id}/runs`, { method: "POST", body: JSON.stringify(body) }),
  run: (id: string, after = 0) => req<{ run: RunInfo; events: RunEvent[] }>(`/api/runs/${id}?after=${after}`),
  evidence: (id: string) => req<{ evidence: Evidence[]; data_gaps: string[]; knowledge: Passage[] }>(`/api/runs/${id}/evidence`),
  decide: (id: string, body: { decision: string; reviewer: string; comment: string }) =>
    req<{ ok: boolean }>(`/api/runs/${id}/decision`, { method: "POST", body: JSON.stringify(body) }),
  resume: (id: string) => req<{ ok: boolean }>(`/api/runs/${id}/resume`, { method: "POST" }),
  runs: () => req<RunInfo[]>("/api/runs"),
  audit: () => req<AuditRow[]>("/api/audit"),
  graph: () => req<{ tools: { name: string; description: string; args: string[] }[] }>("/api/graph"),
  handbook: () => req<Passage[]>("/api/handbook"),
  metrics: () => req<{ live: Record<string, unknown>; evaluation: Record<string, { set: string; writer: string; outage: boolean; generated_at: string; aggregate: Record<string, any> }> }>("/api/metrics"),
};

export const TYPE_LABEL: Record<string, string> = {
  large_outbound: "Large outbound payment",
  account_takeover: "Possible account takeover",
  mule: "Possible mule activity",
  dormant_reactivation: "Dormant reactivation",
  card_dispute: "Card dispute",
};

export const DISPOSITION_LABEL: Record<Disposition, string> = {
  ESCALATE: "Escalate",
  REQUEST_INFORMATION: "Request information",
  CLOSE_NO_CONCERN: "Close – no concern",
};

export const STATUS_LABEL: Record<RunStatus, string> = {
  queued: "Queued",
  running: "Running",
  awaiting_approval: "Awaiting approval",
  approved: "Approved",
  rejected: "Rejected",
  failed: "Failed",
};

export const ACTION_LABEL: Record<string, string> = {
  ESCALATE_TO_INVESTIGATIONS: "Escalate to investigations team",
  ESCALATE_TO_CARD_DISPUTES: "Escalate to card disputes team",
  CONTACT_CUSTOMER_REGISTERED_CHANNEL: "Contact customer via registered channel",
  REQUEST_SUPPORTING_DOCUMENTS: "Request supporting documents",
  MONITOR_30_DAYS: "Monitor for 30 days",
  CLOSE_NO_FURTHER_ACTION: "Close with no further action",
};

export const rm = (x: number) => "RM " + x.toLocaleString("en-MY", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export const fmtTs = (s: string) => s.replace("T", " ").slice(0, 16);
