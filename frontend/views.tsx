import { useEffect, useState } from "react";
import {
  ArrowRight,
  ChevronRight,
  ChevronLeft,
  FileText,
  Search,
  Network,
} from "lucide-react";
import { Button } from "./button";
import {
  Status,
  date,
  money,
  pretty,
  type Case,
  type Action,
  type Bundle,
} from "./data";
import {
  agentNames,
  workflow,
  linkedStep,
  sameCase,
  type Step,
} from "./workflow";
type Props = Bundle & { write: Action };
const statusColor = (s: string) =>
  s === "succeeded" || s === "done" ? "green" : s === "failed" ? "red" : "gray";
function Inspector({
  steps,
  idx,
  choose,
  c,
}: {
  steps: Step[];
  idx: number;
  choose: (id: string) => void;
  c: Case;
}) {
  const step = steps[idx],
    next = steps[idx + 1];
  if (!step)
    return (
      <article>
        <h2>
          <Search />
          Step Inspector
        </h2>
        No verified agent start available.
      </article>
    );
  const { agent, start, end, decision, receipt, finding, status, task } = step;
  const refs = end?.evidence?.map(
    (r) => r.source_id + (r.page_number ? " · p. " + r.page_number : ""),
  );
  return (
    <article className="inspector">
      <h2>
        <Search />
        Step Inspector
      </h2>
      <div className="stepControls">
        <button
          disabled={!idx}
          aria-label="Previous step"
          onClick={() => choose(steps[idx - 1].id)}
        >
          <ChevronLeft />
        </button>
        <span aria-live="polite">
          Step {idx + 1} of {steps.length}
        </span>
        <button
          disabled={!next}
          aria-label="Next step"
          onClick={() => choose(next.id)}
        >
          <ChevronRight />
        </button>
      </div>
      <div key={step.id} data-invocation={step.id}>
        <h2>
          {agent} · {agentNames[agent] ?? "Unavailable"}
        </h2>
        <div className="line">
          <h3>Task</h3>
          {decision?.task_request?.objective
            ? pretty(decision.task_request.objective)
            : task}
        </div>
        <div className="line">
          <h3>{agent === "A01" ? "Routing decision" : "Recorded finding"}</h3>
          {decision?.next_action === "propose" && (
            <p>Proposed route to {decision.target_agent}</p>
          )}
          {status === "failed"
            ? "Execution failed. " + (end?.error_code ?? "Reason unavailable.")
            : decision?.rationale || finding || "Unavailable"}
        </div>
        <div className="line">
          <h3>What followed</h3>
          {next ? (
            "Next recorded start · " +
            next.agent +
            " · " +
            (agentNames[next.agent] ?? "Unavailable")
          ) : c.request_id ? (
            <>
              Human review · <Status s={c.status} />
            </>
          ) : (
            "No later agent start recorded."
          )}
        </div>
        <div className="line">
          <h3>Source references</h3>
          {refs?.length ? [...new Set(refs)].join(", ") : "Unavailable"}
        </div>
        <details>
          <summary>Execution details</summary>
          <pre>
            {JSON.stringify(
              {
                start,
                terminal: end ?? "Unavailable",
                routing: receipt ?? "Unavailable",
              },
              null,
              2,
            )}
          </pre>
        </details>
        {c.request_id && (
          <a className="back" href={"#review/" + c.claim_id}>
            View evidence <ArrowRight size={16} />
          </a>
        )}
      </div>
    </article>
  );
}
export function Investigation({ c, a, write, busy }: Props & { busy: string }) {
  const steps = a ? workflow(c, a) : [];
  const events = a && sameCase(c, a) ? a.events : [];
  const scope = [c.session_id, c.investigation_id, c.run_id].join("/");
  const [selected, select] = useState(() => {
    const stored = sessionStorage.getItem("workflow");
    return stored?.startsWith(scope + "/")
      ? stored.slice(scope.length + 1)
      : "";
  });
  const [timeline, toggle] = useState(false);
  const idx = Math.max(
    0,
    steps.findIndex((s) => s.id === selected),
  );
  const current = steps[idx]?.id;
  useEffect(() => {
    if (current) sessionStorage.setItem("workflow", scope + "/" + current);
    if (timeline) {
      const box = document.querySelector<HTMLElement>(".timeline");
      const row = box?.querySelector<HTMLElement>(".selected");
      if (box && row) box.scrollTop = row.offsetTop - 42;
    }
  }, [current, scope, timeline]);
  return (
    <div className="workspace">
      <article>
        <h2>
          <FileText />
          Claim 360
        </h2>
        {Object.entries({
          Patient: c.patient_name,
          "Claim ID": c.claim_id,
          "Service date": date(c.service_date),
          Service: c.procedure_description,
          "Denial category": pretty(
            String(c.original.remittance.denial_category ?? "None"),
          ),
          "Assessed exposure": money(c.potential_exposure_cents),
        }).map(([k, v]) => (
          <div className="line" key={k}>
            <h3>{k}</h3>
            {v}
          </div>
        ))}
        <details>
          <summary>Claim details</summary>
          {Object.entries(c.original).map(([k, o]) => (
            <section key={k}>
              <h3>{pretty(k)}</h3>
              {Object.entries(o).map(([label, v]) => (
                <p key={label}>
                  {pretty(label)} · {v ?? "Blank"}
                </p>
              ))}
            </section>
          ))}
        </details>
      </article>
      <article className="flex flex-col">
        <h2 className="justify-center">
          <Network />
          Agent collaboration
        </h2>
        {!a ? (
          <div className="empty">
            <div className="orb">
              <Network />
            </div>
            {busy ? (
              <div role="status">
                Investigation requested
                <p>Results appear after the request finishes.</p>
              </div>
            ) : (
              <>
                <Status s={c.status} />
                <p>{c.next_step}</p>
              </>
            )}
            {c.allowed_actions.includes("investigate") && (
              <Button onClick={() => write("investigate")}>
                {busy ? "Starting…" : "Start investigation"}{" "}
                <ArrowRight size={18} />
              </Button>
            )}
            <p>No claim will be submitted.</p>
          </div>
        ) : (
          <>
            <div className="tabs">
              {["Agent Workflow", "Activity Timeline"].map((title, i) => (
                <button
                  key={title}
                  aria-pressed={timeline === !!i}
                  onClick={() => toggle(!!i)}
                >
                  {title}
                </button>
              ))}
            </div>
            <div className="historyLabel">
              <span>Saved history</span>
              <span>{steps.length} agent steps</span>
            </div>
            {c.status === "held" && <p role="alert">{c.next_step}</p>}
            {!!a.unfinished_steps.length && sameCase(c, a) && (
              <p>
                Unfinished · {a.unfinished_steps.join(", ")}. Current execution
                unknown.
              </p>
            )}
            {events.some(
              (e) => e.kind === "agent" && !linkedStep(steps, e),
            ) && <p>Unmatched agent history. Inspect the timeline.</p>}
            {!steps.length && <p>Agent history unavailable.</p>}
            {timeline ? (
              <div className="timeline relative">
                {events.map((event, i) => {
                  const step = linkedStep(steps, event);
                  return (
                    <details
                      key={i}
                      onToggle={(ev) => {
                        if (ev.currentTarget.open && step) select(step.id);
                      }}
                    >
                      <summary
                        data-step={step?.id}
                        className={
                          step && step.id === current ? "selected" : ""
                        }
                      >
                        <span className="status">
                          <i className={statusColor(event.status)} />
                          {event.agent}{" "}
                          {event.supervisor_decision
                            ? "Supervisor decision"
                            : pretty(event.step)}{" "}
                          · {event.status}
                        </span>
                        <small>
                          {new Date(event.timestamp).toLocaleTimeString()}
                        </small>
                      </summary>
                      <pre>
                        {JSON.stringify(
                          event,
                          (_, v) => (v === null ? "Unavailable" : v),
                          2,
                        )}
                      </pre>
                    </details>
                  );
                })}
              </div>
            ) : (
              <>
                <div className="sequence">
                  {steps.map((step, i) => (
                    <div key={step.id}>
                      <button
                        data-step={step.id}
                        aria-pressed={idx === i}
                        onClick={() => select(step.id)}
                      >
                        <span className="ordinal">{i + 1}</span>
                        <span>
                          <strong>
                            {step.agent} ·{" "}
                            {agentNames[step.agent] ?? "Unavailable"}
                          </strong>
                          <small>{step.task}</small>
                        </span>
                        <span className="status">
                          <i className={statusColor(step.status)} />
                          {pretty(step.status)}
                        </span>
                      </button>
                    </div>
                  ))}
                </div>
                <div className="legend">
                  <span>
                    <i /> Selected step
                  </span>
                  <span className="status">
                    <i className="green" />
                    Succeeded
                  </span>
                  <span className="status">
                    <i className="red" />
                    Failed
                  </span>
                  <span className="status">
                    <i className="amber" />
                    Human review
                  </span>
                  <span className="status">
                    <i className="gray" />
                    Unverified or unfinished
                  </span>
                </div>
              </>
            )}
            <div className="flex justify-between gap-2 mt-auto items-center pt-5 flex-wrap">
              <div>
                {c.request_id && <h3>Human review</h3>}
                {c.decision && <div>{pretty(c.decision)} · recorded</div>}
                <Status s={c.status} />
              </div>
              {c.request_id && (
                <Button asChild>
                  <a href={"#review/" + c.claim_id}>
                    Human review <ArrowRight size={16} />
                  </a>
                </Button>
              )}
            </div>
          </>
        )}
      </article>
      <Inspector c={c} steps={steps} idx={idx} choose={select} />
    </div>
  );
}
export { Review } from "./review";
