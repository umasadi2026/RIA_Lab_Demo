import { useRef, useState } from "react";
import { flushSync } from "react-dom";
import {
  Network,
  FileSearch,
  ShieldCheck,
  Files,
  Coins,
  ArrowRight,
  X,
} from "lucide-react";
import { agentNames } from "./workflow";
import { Button } from "./button";

const profiles = [
  {
    id: "A01",
    Icon: Network,
    description:
      "Coordinates the investigation, selects the next specialist and identifies when a claim needs your judgment.",
    content: [
      "The Supervisor decides which check should come next. It can return to the same case several times as new findings arrive.",
      "The denial, the current investigation stage, specialist findings and any unresolved evidence gaps.",
      "A routing decision with a reason. The saved activity shows whether the selected specialist actually ran.",
      "CLM-008 · A conflicting authorization",
      "After A03 found two different statuses for the same authorization, the Supervisor requested clarification. It did not call A05.",
      "Review the conflicting records and decide whether to ask for clarification, request evidence or escalate.",
    ],
  },
  {
    id: "A02",
    Icon: FileSearch,
    description:
      "Checks why the payer denied the claim and calculates how much remains outstanding.",
    content: [
      "The Claims Investigator establishes what happened to the claim and whether it qualifies for further investigation.",
      "The original claim, the payer’s response, expected reimbursement, payments received and applicable review rules.",
      "A denial assessment and the amount still outstanding. That amount is not a prediction of what will be recovered.",
      "CLM-001 · An unpaid MRI claim",
      "The payer denied the claim for an authorization issue. The expected reimbursement was $800 and the payer paid $0, leaving $800 outstanding.",
      "Check the financial details and denial reason against the source records before relying on the finding.",
    ],
  },
  {
    id: "A03",
    Icon: ShieldCheck,
    description:
      "Checks whether an authorization covers the service and flags missing or conflicting records.",
    content: [
      "The Authorization Investigator checks whether the available authorization applies to the patient and service on the claim.",
      "The member, payer, service, facility, date range and authorization status. It also checks for relevant payer correspondence.",
      "A finding that explains whether the records support authorization, leave a gap or contradict one another.",
      "CLM-008 · Two records disagree",
      "AR-005 says approved and AR-006 says cancelled for AUTH-4608. Both carry the same timestamp, so the records cannot establish which status applied.",
      "Review both records and request clarification. A successful check can still reveal an unresolved conflict.",
    ],
  },
  {
    id: "A04",
    Icon: Files,
    description:
      "Supports human review of payer letters. In this demo, an analyst must verify the original document.",
    content: [
      "The Document Investigator is designed to interpret payer correspondence. Automated extraction is restricted in this demo. A letter listed in Human Review does not mean A04 ran.",
      "In the human review process, compare the original letter with the patient, payer, service, date and authorization scope on the claim.",
      "The workbench links the original letter for inspection. It leaves the authorization unverified until the evidence can be confirmed.",
      "CLM-002 · Payer correspondence",
      "The workbench links DOC-001 for Emily John’s MRI. Opening the letter alone does not establish coverage or release the hold.",
      "Inspect the source. If evidence is insufficient, record a clarification request, request evidence or escalate. The demo sends no external message.",
    ],
  },
  {
    id: "A05",
    Icon: Coins,
    description:
      "Recommends a correction when the evidence supports it and explains what you need to review.",
    content: [
      "The Revenue Recovery Agent evaluates whether a specific correction is justified and prepares a recommendation for human review.",
      "The denial, the original claim fields, the authorization finding, supporting references and applicable rules.",
      "A proposed change with supporting evidence. The agent cannot submit a claim or collect a payment.",
      "CLM-001 · A missing reference",
      "Record AR-001 supports adding AUTH-4601 to the blank authorization reference. The original claim remains unchanged.",
      "Review the evidence and approve or reject the proposal. After approval, select Resume to prepare a separate simulated copy.",
    ],
  },
];

export function AgentHub() {
  const dialog = useRef<HTMLDialogElement>(null),
    trigger = useRef<HTMLButtonElement | null>(null);
  const [profile, set] = useState(profiles[0]);
  const [role, checks, output, example, story, human] = profile.content;
  function heading({ id, Icon }: typeof profile) {
    return (
      <span className="agentHeading">
        <span className="agentSymbol">
          <Icon size={28} strokeWidth={1.6} />
        </span>
        <span>
          <small>{id}</small>
          <strong>{agentNames[id]}</strong>
        </span>
      </span>
    );
  }
  return (
    <section className="hub">
      {profiles.map((p) => (
        <button
          key={p.id}
          className="agentCard"
          aria-haspopup="dialog"
          onClick={(ev) => {
            trigger.current = ev.currentTarget;
            // showModal moves focus immediately. Commit the name and content first.
            flushSync(() => set(p));
            dialog.current!.showModal();
            dialog.current!.scrollTop = 0;
          }}
        >
          {heading(p)}
          <span className="description">{p.description}</span>
          <span className="explore">
            Explore role <ArrowRight size={16} />
          </span>
        </button>
      ))}
      <div className="col-span-full text-sm">
        Each claim can follow a different path. See Agent Workflow in
        Investigation to check which agents ran.
      </div>
      <dialog
        ref={dialog}
        aria-labelledby="profileTitle"
        onClose={() => trigger.current?.focus()}
      >
        <div className="agentTitle">
          <div id="profileTitle">{heading(profile)}</div>
          <button aria-label="Close" onClick={() => dialog.current?.close()}>
            <X size={19} />
          </button>
        </div>
        <div className="profile">
          <h3>What does this agent do?</h3>
          <p>{role}</p>
          <h3>What does it check?</h3>
          <p>{checks}</p>
          <h3>What does it provide?</h3>
          <p>{output}</p>
          <div className="notice">
            <h3>{example}</h3>
            <p>{story}</p>
          </div>
          <h3>Where do you come in?</h3>
          <p>{human}</p>
          <div className="text-right">
            <Button onClick={() => dialog.current?.close()}>
              Back to Agent Hub
            </Button>
          </div>
        </div>
      </dialog>
    </section>
  );
}
