import { date, money, type Case, type Evidence } from "./data";

const decisions: Record<string, string> = {
  approve: "A simulation was approved.",
  reject: "The proposal was rejected.",
  clarify: "A request for clarification was recorded.",
  request_evidence: "A request for more evidence was recorded.",
  escalate: "An escalation was recorded for review.",
};

export function investigationSummary(c: Case, e?: Evidence) {
  const can = (action: string) => c.allowed_actions.includes(action);
  const when = c.service_date ? " on " + date(c.service_date) : "";
  const service = c.procedure_description?.replace(
    " (synthetic procedure)",
    "",
  );
  const why =
    c.original.remittance?.denial_category === "AUTHORIZATION"
      ? " because of an authorization issue"
      : "";
  const happened =
    c.adjudication_status === "DENIED"
      ? `The payer denied the claim${why}.` +
        (c.outstanding_cents != null
          ? ` ${money(c.outstanding_cents, 0)} remains outstanding.`
          : "")
      : c.adjudication_status === "PAID"
        ? "The payer paid the claim."
        : "The payer outcome is unavailable.";
  let found = "The investigation findings are unavailable.";
  let action = "No review action is available.";
  let note = "";

  if (
    !e ||
    !c.request_id ||
    c.status === "held" ||
    c.status === "inspection_only"
  )
    return { happened, found, action, note };

  const approvals = e.authorizations.filter(
    (r) =>
      r.authorization_status === "APPROVED" &&
      e.applicability.some(
        (a) =>
          a.source.source_id === r.auth_record_id &&
          a.applicability === "valid",
      ),
  );
  const pending = c.pending_documents ?? [];
  const documents = e.documents.filter(
    (d) => d.verification_required && pending.includes(d.document_id),
  );
  const change =
    c.status === "simulated_only"
      ? c.simulation?.difference
      : c.status === "await_approval"
        ? c.correction
        : null;
  if (pending.length) {
    const letters = documents.map((d) => d.document_id).join(", ");
    found =
      "The records don’t confirm authorization for this service." +
      (letters
        ? ` Payer correspondence (${letters}) may contain the missing details.`
        : " The linked document is unavailable.");
    if (letters && can("clarify"))
      action = `Open ${letters} below. Check that the patient and payer match and that the authorization covers ${service ? `“${service}”` : "the service"}${when}.`;
    note =
      "Human verification is required. Opening the letter alone won’t clear the hold.";
  } else if (c.conflicts?.length) {
    const records = e.authorizations.filter(
      (r) => r.auth_record_id && r.authorization_status,
    );
    found =
      records.length >= 2
        ? records
            .map(
              (r) =>
                `${r.auth_record_id} says “${String(r.authorization_status).toLowerCase()}”`,
            )
            .join(", but ") +
          ". The records disagree, so neither status can be used to correct the claim."
        : "The authorization records conflict. The status details are incomplete.";
    if (can("clarify"))
      action = `Request clarification of which status applied to the service${when}.`;
    note = "The correction stays blocked until the conflict is resolved.";
  } else if (
    change?.field === "claims.authorization_reference" &&
    change.proposed_value &&
    change.source?.source_id &&
    change.original_value !== undefined
  ) {
    const from =
      change.original_value === null ? "blank" : change.original_value;
    const difference = `the authorization reference from ${from} to ${change.proposed_value}`;
    if (c.status === "simulated_only") {
      found = `The approved simulation changed ${difference} using record ${change.source.source_id}. The original claim and payments are unchanged.`;
      action =
        "Compare the two versions below. Preview and download are for simulation only.";
    } else {
      found = `Record ${change.source.source_id} supports changing ${difference}. The original claim is unchanged.`;
      if (can("approve") && can("reject"))
        action =
          "Check the authorization against the original claim. Decide whether to approve a simulation or reject the proposal.";
    }
  } else if (c.status === "decision_recorded" || c.status === "rejected") {
    const record = approvals.length === 1 ? approvals[0].auth_record_id : null;
    found =
      (record ? `Record ${record} shows an applicable approval. ` : "") +
      "The saved view does not include the proposed change.";
  }

  const decision = decisions[c.decision];
  if (c.status === "decision_recorded" && c.decision_id) {
    action =
      (decision ?? "The decision details are unavailable.") +
      (can("resume")
        ? " Select Resume to continue with the saved decision."
        : " No further action is available.");
    note =
      pending.length || c.conflicts?.length
        ? "The decision is saved locally. No message was sent and the evidence still needs verification."
        : "No simulation has been created.";
  } else if (c.status === "clarification_held") {
    action =
      (decision ?? "The decision details are unavailable.") +
      " No further action is available here.";
    note =
      "This is a local record only. Nothing was sent externally and the hold continues until the evidence is resolved.";
  } else if (c.status === "rejected") {
    action = "The correction was rejected. No simulation is available.";
  }
  return { happened, found, action, note };
}
