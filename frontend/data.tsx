export type Row = {
  claim_id: string;
  patient_name: string;
  session_id: string;
  status: string;
  adjudication_status: string;
  investigation_id: string | null;
  allowed_actions: string[];
  service_date: string;
  procedure_description: string;
  next_step: string;
  expected_payment_cents: number;
  paid_amount_cents: number;
  billed_amount_cents: number;
  outstanding_cents: number;
};
export type Fields = Record<string, string | number | null>;
type Change = {
  field: string;
  original_value: string | null;
  proposed_value: string;
  source: { source_id: string };
};
export type Case = Row & {
  original: Record<string, Fields>;
  potential_exposure_cents: number | null;
  investigation_version: number;
  evidence_version: number;
  request_id: string;
  recommendation_version: number | null;
  target: string | null;
  decision_id: string;
  decision: string;
  decision_time: string;
  reviewer: string;
  review_event_id: string;
  run_id: string;
  result_id: string;
  recommendation: string;
  claim_finding: string;
  authorization_finding: string;
  correction: Change | null;
  simulation: { difference: Change; simulated_claim: Fields } | null;
  pending_documents: string[];
  conflicts: string[];
  gaps: string[];
};
export type Log = {
  step: string;
  timestamp: string;
  agent: string | null;
  kind: string;
  status: string;
  reference: string;
  trace_sequence: number | null;
  task_id: string | null;
  invocation_id: string | null;
  attempt_id: string | null;
  parent_invocation_id: string | null;
  parent_task_id: string | null;
  input_ref: string | null;
  output_ref: string | null;
  investigation_version: number | null;
  evidence?: Evidence["references"];
  supervisor_decision?: {
    rationale: string;
    next_action: string;
    target_agent: string | null;
    task_request?: {
      objective: string;
      case: {
        claim_id: string;
        investigation_id: string;
        run_id: string;
        investigation_version: number;
      };
    };
  };
  error_code?: string;
  outcome?: string;
  recorded_control?: string;
};
export type Activity = {
  claim_id: string;
  investigation_id: string;
  run_id: string;
  events: Log[];
  unfinished_steps: string[];
};
export type Evidence = {
  authorizations: Fields[];
  documents: {
    document_id: string;
    title: string;
    verification_required: boolean;
  }[];
  references: { source_id: string; page_number: number; excerpt: string }[];
  rules: { id: string; name: string; condition: string; action: string }[];
  applicability: {
    source: { source_id: string };
    findings: string[];
    applicability: string;
  }[];
  restrictions: string[];
  checks: unknown;
  validation_reason: string;
};
export type Bundle = { c: Case; a?: Activity; e?: Evidence };
export type Action = (op: string, body?: object) => void;
export const money = (c: number | null, d = 2) =>
  c == null
    ? "Unassessed"
    : (c / 100).toLocaleString("en-US", {
        style: "currency",
        currency: "USD",
        minimumFractionDigits: c % 100 ? 2 : d,
      });
export const date = (s: string) =>
  new Date(s + "T12:00:00").toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
  });
export const pretty = (s: string) =>
  s
    .replaceAll("_", " ")
    .toLowerCase()
    .replace(/^./, (x) => x.toUpperCase());
const labels: Record<string, [string, string, number]> = {
  DENIED: ["Denied", "red", 5],
  PAID: ["Paid", "green", 5],
  not_started: ["Not started", "gray", 2],
  suppressed: ["Not required", "gray", 4],
  await_approval: ["Awaiting review", "amber", 0],
  decision_recorded: ["Decision recorded", "blue", 0],
  verify_document: ["Verification pending", "amber", 1],
  clarify: ["Clarification pending", "amber", 1],
  held: ["On hold", "amber", 1],
  clarification_held: ["On hold", "amber", 1],
  rejected: ["Rejected", "red", 3],
  simulated_only: ["Simulation complete", "green", 3],
};
export const rank = (r: Row) => labels[r.status]?.[2] ?? 1;
export function Status({ s }: { s: string }) {
  let [label, color] = labels[s] ?? [pretty(s), "gray"];
  return (
    <span className="status">
      <i className={color} />
      {label}
    </span>
  );
}
export const query = (c: Row) => "?investigation_id=" + c.investigation_id;
export async function get<T>(path: string, opts?: RequestInit): Promise<T> {
  const r = await fetch(path, { cache: "no-store", ...opts });
  if (!r.ok)
    throw Error(
      "HTTP " +
        r.status +
        " · " +
        ((await r.json()).message || "Request unavailable."),
    );
  return r.json();
}
