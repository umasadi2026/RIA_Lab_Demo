import { useEffect, useRef, useState } from "react";
import {
  FileText,
  ChevronRight,
  Download,
  ArrowRight,
  CheckCircle2,
  LockKeyhole,
  TriangleAlert,
  CirclePause,
} from "lucide-react";
import { Button } from "./button";
import {
  query,
  Status,
  pretty,
  date,
  money,
  type Bundle,
  type Evidence,
  type Case,
  type Action,
  type Fields,
} from "./data";
type Props = { c: Case; e: Evidence };
const warning = "Simulation only · Not for submission";
const labels: Record<string, string> = {
  approve: "Approve simulation",
  reject: "Reject",
  clarify: "Request clarification",
  request_evidence: "Request evidence",
  escalate: "Escalate for review",
};
function value(k: string, v: Fields[string]) {
  if (v == null) return "Blank";
  return k.endsWith("_cents") ? money(Number(v)) : String(v);
}
function FieldsView({ data }: { data: Fields }) {
  return (
    <dl>
      {Object.entries(data).map(([k, v]) => (
        <div key={k} className="pair">
          <dt>{pretty(k.replace("_cents", ""))}</dt>
          <dd>{value(k, v)}</dd>
        </div>
      ))}
    </dl>
  );
}
function Sources({ c, e }: Props) {
  const modal = useRef<HTMLDialogElement>(null),
    [pdf, open] = useState(""),
    [problem, error] = useState("");
  const controller = useRef<AbortController | null>(null);
  useEffect(
    () => () => {
      controller.current?.abort();
    },
    [],
  );
  useEffect(
    () => () => {
      if (pdf) URL.revokeObjectURL(pdf);
    },
    [pdf],
  );
  async function view(key: string) {
    const ctrl = new AbortController();
    controller.current = ctrl;
    error("");
    modal.current?.showModal();
    try {
      const resp = await fetch(
        "/cases/" + c.claim_id + "/documents/" + key + query(c),
        { signal: ctrl.signal, cache: "no-store" },
      );
      if (!resp.ok || resp.headers.get("content-type") !== "application/pdf")
        throw Error();
      const blob = await resp.blob();
      if (!ctrl.signal.aborted) open(URL.createObjectURL(blob));
    } catch {
      if (!ctrl.signal.aborted)
        error(
          "Original unavailable. Reload the case to check its evidence binding.",
        );
    }
  }
  return (
    <>
      <h2>Supporting evidence</h2>
      <details>
        <summary>
          <FileText /> Original claim · {c.claim_id}
        </summary>
        <FieldsView data={c.original.claim} />
        <FieldsView data={c.original.remittance} />
      </details>
      {e.authorizations.map((r) => {
        const a = e.applicability.find(
          (x) => x.source.source_id === r.auth_record_id,
        );
        return (
          <details key={r.auth_record_id}>
            <summary>
              <FileText /> Authorization · {r.auth_record_id} ·{" "}
              {r.authorization_status}
            </summary>
            <FieldsView data={r} />
            <h3>Applicability · {a?.applicability ?? "Unavailable"}</h3>
            {a?.findings.map((x) => (
              <p key={x}>{x}</p>
            ))}
          </details>
        );
      })}
      {e.documents.map((doc) => {
        const ref = e.references.find(
          (x) => x.source_id === doc.document_id && x.page_number,
        );
        return (
          <div className="line" key={doc.document_id}>
            <button
              className="flex gap-2 items-center text-left w-full hover:underline"
              onClick={() => view(doc.document_id)}
            >
              <FileText />
              {doc.title} · {doc.document_id}
              {ref && " · Page " + ref.page_number}
              <ChevronRight className="ml-auto" />
            </button>
            {doc.verification_required && (
              <p>
                Human verification pending. Viewing this original cannot clear
                the hold.
              </p>
            )}
            {ref?.excerpt && (
              <details>
                <summary>Original excerpt</summary>
                <p className="whitespace-pre-wrap">{ref.excerpt}</p>
              </details>
            )}
          </div>
        );
      })}
      <dialog
        className="pdf"
        ref={modal}
        onClose={() => {
          controller.current?.abort();
          open("");
        }}
      >
        <Button onClick={() => modal.current?.close()}>Close original</Button>{" "}
        Viewing does not verify evidence.
        {pdf ? (
          <iframe src={pdf} title="Original PDF" />
        ) : (
          <p>{problem || "Opening original…"}</p>
        )}
      </dialog>
      <details>
        <summary>Business rules and checks</summary>
        {e.rules.map((r) => (
          <div className="line" key={r.id}>
            <h3>
              {r.id} · {r.name}
            </h3>
            {r.condition}
            <p>{r.action}</p>
          </div>
        ))}
        {e.validation_reason}
        {e.checks != null && <pre>{JSON.stringify(e.checks, null, 2)}</pre>}
      </details>
      <details>
        <summary>Source references and restrictions</summary>
        {e.restrictions.map((r) => (
          <p key={r}>{r}</p>
        ))}
        <pre>{JSON.stringify(e.references, null, 2)}</pre>
      </details>
      <p>
        <LockKeyhole size={16} /> Local review only. No submission or external
        message.
      </p>
    </>
  );
}
function Metadata({ c }: { c: Case }) {
  return (
    <>
      <h2>Decision recorded</h2>
      <p>
        {labels[c.decision] || pretty(c.decision)} · {c.reviewer}
      </p>
      <time dateTime={c.decision_time}>
        {new Date(c.decision_time).toLocaleString()}
      </time>
      <p>The saved reason is unavailable for display.</p>
      <details>
        <summary>Audit references</summary>
        <FieldsView
          data={{
            decision: c.decision_id,
            request: c.request_id,
            review_event: c.review_event_id,
            result: c.result_id,
            investigation: c.investigation_id,
            run: c.run_id,
            investigation_version: c.investigation_version,
            evidence_version: c.evidence_version,
          }}
        />
      </details>
    </>
  );
}
function Decide({ c, write }: { c: Case; write: Action }) {
  const [choice, choose] = useState(""),
    [reason, note] = useState(""),
    [checked, check] = useState(false);
  const binding = {
    investigation_id: c.investigation_id,
    investigation_version: c.investigation_version,
    evidence_version: c.evidence_version,
  };
  if (c.decision_id)
    return (
      <>
        <Metadata c={c} />
        <div className="notice">
          {c.next_step}
          <p>No simulation has been created.</p>
        </div>
        {c.allowed_actions.includes("resume") && (
          <Button
            className="w-full"
            onClick={() =>
              write("resume", { ...binding, decision_id: c.decision_id })
            }
          >
            Resume <ArrowRight size={17} />
          </Button>
        )}
      </>
    );
  const valid =
    c.allowed_actions.includes(choice) &&
    !!reason.trim() &&
    (!["approve", "clarify"].includes(choice) || checked);
  return (
    <>
      <h2>Your decision</h2>
      <Status s={c.status} />
      <form
        onSubmit={(ev) => {
          ev.preventDefault();
          if (valid)
            write("review", {
              ...binding,
              request_id: c.request_id,
              recommendation_version: c.recommendation_version,
              target: c.target,
              decision: choice,
              reason: reason.trim(),
              evidence_reviewed: checked,
            });
        }}
      >
        {c.allowed_actions
          .filter((a) => a in labels)
          .map((a) => (
            <label key={a}>
              <input
                type="radio"
                name="choice"
                value={a}
                checked={choice === a}
                onChange={() => choose(a)}
              />
              {labels[a]}
            </label>
          ))}
        <label>
          Reason for decision
          <textarea
            required
            maxLength={500}
            rows={4}
            value={reason}
            onChange={(ev) => note(ev.target.value)}
          />
        </label>
        <label>
          <input
            type="checkbox"
            checked={checked}
            onChange={(ev) => check(ev.target.checked)}
          />
          I reviewed the source evidence
        </label>
        <Button className="w-full" disabled={!valid}>
          Record decision
        </Button>
        <p>Recording a decision does not resume the investigation.</p>
      </form>
    </>
  );
}
function comparison(c: Case) {
  const original = c.original.claim,
    copy = c.simulation!.simulated_claim;
  return [
    ["Patient", c.patient_name, c.patient_name],
    ...Object.keys(original).map((k) => [
      pretty(k.replace("_cents", "")),
      value(k, original[k]),
      value(k, copy[k]),
    ]),
  ];
}
async function generate({ c, e }: Props) {
  const { PDFDocument, StandardFonts, rgb } = await import("pdf-lib");
  const doc = await PDFDocument.create(),
    page = doc.addPage([612, 792]);
  const regular = await doc.embedFont(StandardFonts.Helvetica),
    bold = await doc.embedFont(StandardFonts.HelveticaBold);
  function text(s: string, x: number, y: number, size = 10, heading = false) {
    page.drawText(s, { x, y, size, font: heading ? bold : regular });
  }
  function shade(y: number) {
    page.drawRectangle({
      x: 30,
      y: y - 6,
      width: 552,
      height: 21,
      color: rgb(0.91, 0.89, 1),
    });
  }
  text("SemantiQ Weave", 40, 755, 13, true);
  text("Claim correction preview", 40, 716, 23, true);
  shade(680);
  text(warning, 40, 680, 13, true);
  const rows = [
    ["Field", "Original claim", "Simulated correction"],
    ...comparison(c),
  ];
  rows.forEach((row, i) => {
    const y = 644 - i * 23;
    if (!i || row[1] !== row[2]) shade(y);
    row.forEach((s, j) => text(s, 40 + 181 * j, y, 10, !i));
  });
  text(
    "Payer status · " +
      c.adjudication_status +
      "      Paid · " +
      money(c.paid_amount_cents) +
      "      Outstanding · " +
      money(c.outstanding_cents),
    40,
    287,
  );
  text("Decision and supporting evidence", 40, 250, 14, true);
  const lines = [
    "Decision · " + c.decision + " by " + c.reviewer + " · " + c.decision_time,
    "Decision ID · " + c.decision_id,
    "Review request · " + c.request_id,
    "Assessment · " + c.result_id,
    "Approved change · " +
      c.simulation!.difference.field +
      " · " +
      c.simulation!.difference.source.source_id,
    "Sources · " +
      e.references
        .filter((r) => !e.rules.some((x) => x.id === r.source_id))
        .map((r) => r.source_id + (r.page_number ? " p. " + r.page_number : ""))
        .join(", "),
    "Rules · " + e.rules.map((r) => r.id).join(", "),
  ];
  lines.forEach((l, i) => text(l, 40, 222 - 20 * i, 10));
  text("Original unchanged. No submission or payment.", 40, 42, 11);
  return URL.createObjectURL(
    new Blob([new Uint8Array(await doc.save())], { type: "application/pdf" }),
  );
}
function Saved({ c, e }: Props) {
  const [pdf, set] = useState(""),
    [error, fail] = useState(false),
    modal = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    let active = true,
      url = "";
    generate({ c, e })
      .then((x) => {
        if (active) {
          url = x;
          set(x);
        } else URL.revokeObjectURL(x);
      })
      .catch(() => fail(true));
    return () => {
      active = false;
      if (url) URL.revokeObjectURL(url);
    };
  }, [c, e]);
  const download = (
    <Button asChild>
      <a href={pdf} download={c.claim_id + "-simulation.pdf"}>
        <Download size={17} /> Download PDF
      </a>
    </Button>
  );
  return (
    <article>
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <div>
          <h2>
            <CheckCircle2 /> Simulated correction prepared
          </h2>
          {warning}
        </div>
        {error ? (
          "PDF unavailable"
        ) : pdf ? (
          <div>
            {download}{" "}
            <Button variant="quiet" onClick={() => modal.current?.showModal()}>
              Preview PDF
            </Button>
          </div>
        ) : (
          "Preparing preview…"
        )}
      </div>
      <dialog ref={modal} className="pdf">
        <Button variant="quiet" onClick={() => modal.current?.close()}>
          Close preview
        </Button>{" "}
        {download}
        {pdf && <iframe title="Simulated correction PDF" src={pdf} />}
      </dialog>
      <table className="my-5">
        <thead>
          <tr>
            <th>Field</th>
            <th>Original claim</th>
            <th>Simulated corrected claim</th>
          </tr>
        </thead>
        <tbody>
          {comparison(c).map(([k, a, b]) => (
            <tr key={k} className={a !== b ? "changed" : ""}>
              <td>{k}</td>
              <td>{a}</td>
              <td>{b}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p>
        Approved difference · {c.simulation!.difference.field} · Source{" "}
        {c.simulation!.difference.source.source_id}. The original is unchanged.
      </p>
      <div className="review">
        <div>
          <Metadata c={c} />
        </div>
        <div>
          <Sources c={c} e={e} />
        </div>
      </div>
    </article>
  );
}
export function Review({ c, e, write }: Bundle & { write: Action }) {
  if (!e) return <article>Evidence unavailable. No action permitted.</article>;
  if (c.simulation) return <Saved c={c} e={e} />;
  const doc = c.pending_documents.length > 0,
    conflict = c.conflicts.length > 0,
    held = c.status === "clarification_held";
  return (
    <div className="review">
      <article>
        {held || c.status === "rejected" ? (
          <>
            <h2>
              <CirclePause />
              {held ? "Case remains on hold" : "Correction rejected"}
            </h2>
            <p>{c.next_step}</p>
          </>
        ) : null}
        {c.correction ? (
          <>
            <h2>
              <FileText />
              Proposed correction
            </h2>
            <p>Add the supported authorization reference.</p>
            <div className="compare">
              <div>
                <h3>Original claim</h3>Authorization reference
                <br />
                {c.correction.original_value ?? "Blank"}
              </div>
              <div>
                <h3>Proposed simulation</h3>Authorization reference
                <br />
                {c.correction.proposed_value}
              </div>
            </div>
            <details>
              <summary>Recovery rationale</summary>
              {c.recommendation}
            </details>
          </>
        ) : doc ? (
          <>
            <h2>
              <TriangleAlert />
              Document verification required
            </h2>
            <p>
              Check the patient, payer, service and authorization scope against
              the original for {date(c.service_date)}.
            </p>
          </>
        ) : conflict ? (
          <>
            <h2>
              <TriangleAlert />
              Conflicting evidence
            </h2>
            <p>Which status applied on {date(c.service_date)}?</p>
            <div className="compare">
              {e.authorizations.map((r) => (
                <div key={r.auth_record_id}>
                  <h3>Record {r.auth_record_id}</h3>
                  <span className="status">
                    <i
                      className={
                        r.authorization_status === "APPROVED" ? "green" : "red"
                      }
                    />
                    {pretty(String(r.authorization_status))}
                  </span>
                </div>
              ))}
            </div>
          </>
        ) : !c.decision_id ? (
          <p>{c.next_step}</p>
        ) : null}
        {(c.gaps.length > 0 || conflict) && (
          <details>
            <summary>Recorded gaps and conflicts</summary>
            {[...c.gaps, ...c.conflicts].map((x) => (
              <p key={x}>{x}</p>
            ))}
          </details>
        )}
        <div className="mt-5">
          <Sources c={c} e={e} />
        </div>
      </article>
      <article>
        <Decide c={c} write={write} />
      </article>
    </div>
  );
}
