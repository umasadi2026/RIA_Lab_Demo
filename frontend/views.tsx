import { useEffect, useState } from "react";
import {
  ArrowRight,
  ChevronRight,
  ChevronLeft,
  FileText,
  Search,
  Network,
  LoaderCircle,
} from "lucide-react";
import { Button } from "./button";
import {
  Status,
  date,
  money,
  pretty,
  type Activity,
  type Action,
  type Bundle,
} from "./data";
type Props = Bundle & { write: Action };
const statusColor = (s: string) =>
  s === "succeeded" || s === "done" ? "green" : s === "failed" ? "red" : "blue";
const agents: Record<string, string> = {
  A02: "Claim review",
  A03: "Authorization",
  A05: "Recovery",
};
export function Investigation({
  c,
  a,
  write,
  busy,
  live,
}: Props & { busy: string; live?: Activity }) {
  const [idx, select] = useState(0),
    [timeline, toggle] = useState(false);
  const events = a?.events ?? [],
    ds = events.filter((e) => e.supervisor_decision),
    d = ds[idx]?.supervisor_decision,
    t = d?.target_agent;
  useEffect(() => {
    if (timeline) {
      const el = document.querySelector<HTMLElement>(".timeline .selected");
      if (el?.parentElement?.parentElement)
        el.parentElement.parentElement.scrollTop =
          el.parentElement.offsetTop - 64;
    }
  }, [idx, timeline]);
  const actual = events.find(
    (x) => x.agent === t && x.kind === "agent" && x.status !== "running",
  );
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
              {busy ? <LoaderCircle className="animate-spin" /> : <Network />}
            </div>
            {busy ? (
              <div role="status">
                Investigation requested
                <p>
                  {live?.events.length
                    ? live.events.length + " saved events"
                    : "Waiting for the first saved update."}
                </p>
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
              {["Agent Map", "Activity Timeline"].map((s, i) => (
                <button
                  key={s}
                  aria-pressed={timeline === !!i}
                  onClick={() => toggle(!!i)}
                >
                  {s}
                </button>
              ))}
            </div>
            <div className="text-center my-3">Saved history</div>
            {c.status === "held" && <p role="alert">{c.next_step}</p>}
            {a.unfinished_steps.length > 0 && (
              <p>
                Unfinished · {a.unfinished_steps.join(", ")}. Current execution
                unknown.
              </p>
            )}
            {timeline ? (
              <div className="timeline relative">
                {events.map((e) => {
                  const i = ds.indexOf(e);
                  return (
                    <details
                      key={e.reference}
                      onToggle={(ev) => {
                        if (ev.currentTarget.open && i >= 0) select(i);
                      }}
                    >
                      <summary className={i === idx ? "selected" : ""}>
                        <span className="status">
                          <i className={statusColor(e.status)} />
                          {e.agent}{" "}
                          {e.supervisor_decision
                            ? "A01 → " +
                              (e.supervisor_decision.target_agent ||
                                e.supervisor_decision.next_action)
                            : pretty(e.step)}{" "}
                          · {e.status}
                        </span>
                        <small>
                          {new Date(e.timestamp).toLocaleTimeString()}
                        </small>
                      </summary>
                      <pre>
                        {JSON.stringify(
                          e,
                          (_, v) => (v === null ? "Unavailable" : v),
                          2,
                        )}
                      </pre>
                    </details>
                  );
                })}
              </div>
            ) : d ? (
              <>
                <div className="node">
                  <span className="status">
                    <i className="green" />
                    A01 · Supervisor
                  </span>
                  <br />
                  {ds.length} decisions
                </div>
                <div className="nodes">
                  {ds.map((e, i) => {
                    const target = e.supervisor_decision!.target_agent;
                    const result = events.find(
                      (x) =>
                        x.agent === target &&
                        x.kind === "agent" &&
                        x.status !== "running",
                    );
                    return (
                      <button
                        key={e.reference}
                        aria-pressed={idx === i}
                        onClick={() => select(i)}
                      >
                        <span className="status">
                          {result && (
                            <i className={statusColor(result.status)} />
                          )}
                          {i + 1} · {target || "Hold"}
                        </span>
                        <br />
                        {agents[target] ||
                          pretty(e.supervisor_decision!.next_action)}
                      </button>
                    );
                  })}
                </div>
                <div className="result">
                  Step {idx + 1} of {ds.length}
                  <p>
                    {actual
                      ? actual.agent + " · " + pretty(actual.status)
                      : "No specialist result linked"}
                  </p>
                </div>
              </>
            ) : (
              <p>No verified supervisor decision available.</p>
            )}
            <div className="flex justify-between gap-2 mt-auto items-center pt-5 flex-wrap">
              <Status s={c.status} />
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
      <article>
        <h2>
          <Search />
          {d ? "Supervisor decision" : "Decision inspector"}
        </h2>
        A01 · Supervisor
        {d ? (
          <>
            <div className="flex items-center justify-between line">
              <button
                disabled={!idx}
                aria-label="Previous decision"
                onClick={() => select(idx - 1)}
              >
                <ChevronLeft />
              </button>
              Decision {idx + 1} of {ds.length}
              <button
                disabled={idx === ds.length - 1}
                aria-label="Next decision"
                onClick={() => select(idx + 1)}
              >
                <ChevronRight />
              </button>
            </div>
            <h2>{t ? "A01 → " + t : pretty(d.next_action)}</h2>
            <div className="line">
              <h3>Task</h3>
              {pretty(d.task_request?.objective || d.next_action)}
            </div>
            <div className="line">
              <h3>Rationale</h3>
              {d.rationale}
            </div>
            <div className="line">
              <h3>Recorded finding</h3>
              {(t === "A02"
                ? c.claim_finding
                : t === "A03"
                  ? c.authorization_finding
                  : t === "A05"
                    ? c.recommendation
                    : null) || "Unavailable"}
            </div>
            <details>
              <summary>Decision references</summary>
              <pre>{JSON.stringify(ds[idx], null, 2)}</pre>
            </details>
            {c.request_id && (
              <a className="back" href={"#review/" + c.claim_id}>
                View evidence <ArrowRight size={16} />
              </a>
            )}
          </>
        ) : (
          <>
            <div className="line">
              <h3>Next action</h3>
              {busy ? "Waiting for a decision" : c.next_step}
            </div>
            <div className="line">
              <h3>Supporting evidence</h3>No verified decision available.
            </div>
            <div className="line">
              <h3>Runtime checks</h3>Unavailable
            </div>
          </>
        )}
      </article>
    </div>
  );
}
export { Review } from "./review";
