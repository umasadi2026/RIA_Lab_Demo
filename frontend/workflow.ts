import type { Activity, Case, Log } from "./data";

export const agentNames: Record<string, string> = {
  A01: "Supervisor",
  A02: "Claims Investigator",
  A03: "Authorization Investigator",
  A04: "Document Investigator",
  A05: "Revenue Recovery Agent",
};
const tasks: Record<string, string> = {
  A01: "Review the next step",
  A02: "Check the denial and outstanding amount",
  A03: "Check authorization for the service",
  A04: "Review document evidence",
  A05: "Assess a possible correction",
};
export function sameCase(
  c: Case,
  a: Pick<Activity, "claim_id" | "investigation_id" | "run_id">,
) {
  return (
    !!c.investigation_id &&
    !!c.run_id &&
    c.claim_id === a.claim_id &&
    c.investigation_id === a.investigation_id &&
    c.run_id === a.run_id
  );
}

export function workflow(c: Case, a: Activity) {
  if (!sameCase(c, a)) return [];
  const agents = a.events.filter((e) => e.kind === "agent");
  const starts = agents
    .filter((e) => e.status === "running" && e.invocation_id)
    .sort(
      (x, y) => (x.trace_sequence ?? Infinity) - (y.trace_sequence ?? Infinity),
    );
  return starts
    .filter(
      (s, i) =>
        starts.findIndex((x) => x.invocation_id === s.invocation_id) === i,
    )
    .map((start) => {
      const id = start.invocation_id!,
        agent = start.agent ?? "Unknown";
      const pair = agents.filter((e) => e.invocation_id === id);
      const terminal = pair.find((e) => e.status !== "running");
      const valid = (e: Log) =>
        !!e.reference &&
        Number.isInteger(e.trace_sequence) &&
        !!e.trace_sequence &&
        e.trace_sequence > 0 &&
        a.events.filter(
          (x) =>
            x.reference === e.reference ||
            x.trace_sequence === e.trace_sequence,
        ).length === 1;
      const parent = starts.find(
        (e) => e.invocation_id === start.parent_invocation_id,
      );
      const bound =
        valid(start) &&
        !!start.task_id &&
        !!start.attempt_id &&
        Object.hasOwn(agentNames, agent) &&
        starts.filter((e) => e.attempt_id === start.attempt_id).length === 1 &&
        (start.parent_invocation_id
          ? parent &&
            parent.task_id === start.parent_task_id &&
            parent.trace_sequence! < start.trace_sequence!
          : !start.parent_task_id);
      const end =
        bound &&
        terminal &&
        pair.length === 2 &&
        valid(terminal) &&
        terminal.trace_sequence! > start.trace_sequence! &&
        (terminal.status !== "succeeded" ||
          !["A03", "A05"].includes(agent) ||
          !!terminal.output_ref) &&
        terminal.agent === agent &&
        terminal.attempt_id === start.attempt_id &&
        terminal.task_id === start.task_id &&
        terminal.input_ref === start.input_ref &&
        terminal.parent_task_id === start.parent_task_id &&
        terminal.parent_invocation_id === start.parent_invocation_id &&
        (terminal.status === "failed" || terminal.status === "succeeded")
          ? terminal
          : undefined;
      const status =
        end?.status ??
        (bound && pair.length === 1 ? "unfinished" : "unverified");
      const receipts = a.events.filter(
        (e) =>
          e.kind === "workflow" &&
          e.attempt_id === start.attempt_id &&
          e.status === "done" &&
          !!e.investigation_version &&
          e.investigation_version > 0 &&
          e.step === "decision/" + e.investigation_version,
      );
      const receipt = receipts.length === 1 ? receipts[0] : undefined;
      const proposal = receipt?.supervisor_decision;
      const link = proposal?.task_request?.case;
      const decision =
        agent === "A01" &&
        !!start.input_ref &&
        !!end?.output_ref &&
        end.status === "succeeded" &&
        proposal &&
        (proposal.next_action === "propose"
          ? !!link &&
            !!proposal.target_agent &&
            sameCase(c, link) &&
            link.investigation_version === receipt?.investigation_version
          : !proposal.task_request &&
            (proposal.next_action === "verify_document"
              ? proposal.target_agent === "A04"
              : !proposal.target_agent))
          ? proposal
          : undefined;
      const target =
        decision?.next_action === "propose" ? decision.target_agent : null;
      const task = target
        ? "Propose " + target
        : decision
          ? decision.next_action === "verify_document"
            ? "Request human document verification"
            : decision.next_action === "clarify"
              ? "Request clarification"
              : decision.next_action.replaceAll("_", " ")
          : (tasks[agent] ?? "Task unavailable");
      // Case findings have no invocation key. Withhold them for ambiguous specialist histories.
      const finding =
        end?.status === "succeeded" &&
        c.request_id &&
        starts.filter((s) => s.agent === agent).length === 1
          ? agent === "A02"
            ? c.claim_finding
            : agent === "A03"
              ? c.authorization_finding
              : agent === "A05" && c.result_id && end.output_ref === c.result_id
                ? c.recommendation
                : null
          : null;
      return {
        id,
        agent,
        start,
        end,
        status,
        decision,
        receipt: decision ? receipt : undefined,
        task,
        finding,
      };
    });
}
export type Step = ReturnType<typeof workflow>[number];
export function linkedStep(steps: Step[], event: Log) {
  return steps.find(
    (s) =>
      event === s.start ||
      event === s.end ||
      event === s.receipt ||
      (event.kind === "tool" &&
        event.parent_invocation_id === s.id &&
        event.parent_task_id === s.start.task_id &&
        event.agent === s.agent),
  );
}
