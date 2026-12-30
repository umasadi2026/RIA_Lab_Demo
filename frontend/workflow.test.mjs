// node --test workflow.test.mjs · synthetic trace fragments only
import { test } from "node:test";
import assert from "node:assert/strict";
import { workflow, linkedStep } from "./workflow.ts";

const scope = { claim_id: "claim", investigation_id: "case", run_id: "run" };
const c = { ...scope, request_id: "review", claim_finding: "Saved assessment" };
function pair(agent, n) {
  const start = {
    kind: "agent",
    agent,
    status: "running",
    invocation_id: "call" + n,
    attempt_id: "attempt" + n,
    task_id: "task" + n,
    trace_sequence: n,
    input_ref: "in" + n,
    reference: "start" + n,
  };
  return [
    start,
    {
      ...start,
      status: "succeeded",
      trace_sequence: n + 1,
      output_ref: "out" + n,
      reference: "end" + n,
    },
  ];
}
const [first, done] = pair("A01", 1),
  [claim, complete] = pair("A02", 3),
  [again, last] = pair("A01", 5);
const receipt = {
  kind: "workflow",
  attempt_id: first.attempt_id,
  status: "done",
  step: "decision/1",
  investigation_version: 1,
  supervisor_decision: {
    next_action: "propose",
    rationale: "First",
    target_agent: "A02",
    task_request: { case: { ...scope, investigation_version: 1 } },
  },
};
const read = (...events) => workflow(c, { ...scope, events });
test("trace order and repeated supervisor attempts", () => {
  const steps = read(again, last, claim, complete, first, done, receipt);
  assert.deepEqual(
    steps.map((x) => x.agent),
    ["A01", "A02", "A01"],
  );
  assert.equal(steps[0].decision.rationale, "First");
  assert.equal(steps[2].decision, undefined);
  assert.equal(linkedStep(steps, receipt), steps[0]);
  assert.equal(linkedStep(steps, last), steps[2]);
  assert.equal(steps[1].finding, c.claim_finding);
});
test("proposal, tool and workflow records do not create calls", () => {
  const tool = {
    ...claim,
    kind: "tool",
    agent: "A01",
    parent_invocation_id: first.invocation_id,
    parent_task_id: first.task_id,
  };
  const steps = read(first, done, receipt, tool);
  assert.equal(steps.length, 1);
  assert.equal(steps[0].decision.target_agent, "A02");
  assert.equal(linkedStep(steps, tool), steps[0]);
  assert.equal(
    linkedStep(steps, { ...tool, parent_task_id: "wrong" }),
    undefined,
  );
});
test("failed terminal has no successful finding", () => {
  const [step] = read(claim, { ...complete, status: "failed" });
  assert.equal(step.status, "failed");
  assert.equal(step.finding, null);
});
test("incomplete workflow preserves recorded specialist success", () => {
  assert.equal(
    read(claim, complete, { kind: "workflow", status: "failed" })[0].status,
    "succeeded",
  );
  assert.equal(read(first)[0].status, "unfinished");
  assert.equal(read(done).length, 0);
  assert.equal(read().length, 0);
});
for (const key of [
  "task_id",
  "attempt_id",
  "input_ref",
  "agent",
  "parent_task_id",
  "parent_invocation_id",
  "trace_sequence",
  "reference",
])
  test("unverified " + key, () => {
    const mismatch = {
      ...complete,
      [key]:
        key === "trace_sequence"
          ? 2
          : key === "reference"
            ? claim.reference
            : "foreign",
    };
    assert.equal(read(claim, mismatch)[0].status, "unverified");
  });
test("ambiguous attempts and terminals", () => {
  assert.equal(read(claim, complete, complete)[0].status, "unverified");
  assert.equal(read(first, first, done).length, 1);
  assert.equal(read(first, first, done)[0].status, "unverified");
  assert.equal(read(first, done, receipt, receipt)[0].decision, undefined);
  assert.equal(
    read(first, done, { ...receipt, attempt_id: "another" })[0].decision,
    undefined,
  );
});
for (const key of Object.keys(scope))
  test("reject foreign " + key, () => {
    assert.equal(
      workflow(c, { ...scope, [key]: "other", events: [claim, complete] })
        .length,
      0,
    );
    const fake = structuredClone(receipt);
    fake.supervisor_decision.task_request.case[key] = "other";
    assert.equal(read(first, done, fake)[0].decision, undefined);
  });
test("receipt version mismatch and missing output", () => {
  assert.equal(
    read(first, done, {
      ...receipt,
      step: "decision/2",
      investigation_version: 2,
    })[0].decision,
    undefined,
  );
  assert.equal(
    read(first, { ...done, output_ref: null }, receipt)[0].decision,
    undefined,
  );
});
test("never reuse one finding for two specialist calls", () => {
  const steps = read(claim, complete, ...pair("A02", 7));
  assert(steps.every((x) => !x.finding));
});
test("document verification routes to a human without a specialist task", () => {
  const review = {
    ...receipt,
    supervisor_decision: {
      next_action: "verify_document",
      target_agent: "A04",
      task_request: null,
      rationale: "Check original",
    },
  };
  const steps = read(first, done, review);
  assert.equal(steps.length, 1);
  assert.equal(steps[0].decision.rationale, "Check original");
  assert(!steps[0].task.includes("A04"));
  assert.equal(
    read(first, done, {
      ...review,
      supervisor_decision: {
        ...review.supervisor_decision,
        next_action: "propose",
      },
    })[0].decision,
    undefined,
  );
});
