import { useLayoutEffect, useState, useEffect, useRef } from "react";
import { createRoot } from "react-dom/client";
import {
  ArrowRight,
  ArrowLeft,
  Layers,
  FileText,
  FileSearch,
  Monitor,
  RefreshCw,
  CircleUserRound,
  Coins,
  CircleAlert,
  Search,
  ArrowUpDown,
  RotateCcw,
} from "lucide-react";
import { AgentHub } from "./hub";
import { Brand, Wave } from "./art";
import { Button } from "./button";
import {
  get,
  money,
  rank,
  Status,
  query,
  type Row,
  type Bundle,
  type Case,
  type Activity,
  type Evidence,
} from "./data";
import { Investigation, Review } from "./views";
import "./style.css";
function Welcome() {
  return (
    <div className="welcome">
      <div className="flex items-center justify-between">
        <Brand />
        Synthetic demo
      </div>
      <section>
        <Wave large />
        <div className="relative">
          <h1>
            Revenue Intelligence
            <br />
            <span>Workbench</span>
          </h1>
          <p>
            Investigate denied claims, follow the evidence and review proposed
            corrections. You decide what happens next.
          </p>
          <Button variant="hero" onClick={() => (location.hash = "claims")}>
            Explore <ArrowRight />
          </Button>
        </div>
      </section>
      <footer>
        {(
          [
            [
              Monitor,
              "Command Center",
              "Identify and prioritize denied claims.",
            ],
            [
              FileSearch,
              "Case Investigation",
              "Investigate claims and validate evidence.",
            ],
            [
              Layers,
              "Agent Activity",
              "Follow agent collaboration and execution.",
            ],
            [
              RefreshCw,
              "Recovery Review",
              "Review recommendations and simulated corrections.",
            ],
          ] as const
        ).map(([Icon, title, body]) => (
          <div key={title}>
            <Icon size={48} strokeWidth={1.5} />
            <h2>{title}</h2>
            {body}
          </div>
        ))}
      </footer>
    </div>
  );
}
const initial = { filter: 0, search: "", sort: "priority", sign: 1 };
type Filters = typeof initial;
function Queue({
  rows,
  f,
  set,
  reset,
}: {
  rows: Row[];
  f: Filters;
  set: (x: Filters) => void;
  reset: () => void;
}) {
  useLayoutEffect(() => {
    window.scrollTo(0, Number(sessionStorage.getItem("y")));
  }, []);
  const total = (
    k:
      | "expected_payment_cents"
      | "paid_amount_cents"
      | "outstanding_cents"
      | "billed_amount_cents",
  ) =>
    money(
      rows.reduce((v, r) => v + r[k], 0),
      0,
    );
  const filters = [
    "All",
    "Denied",
    "Paid",
    "Review",
    "On hold",
    "Not started",
    "Completed",
  ];
  const matches = (r: Row, n: number) =>
    !n ||
    (n < 3
      ? r.adjudication_status === filters[n].toUpperCase()
      : rank(r) === n - 3);
  const count = (n: number) => rows.filter((r) => matches(r, n)).length;
  const value = (r: Row) =>
    ({
      priority: rank(r),
      patient: r.patient_name,
      id: r.claim_id,
      payer: r.adjudication_status,
      amount: r.outstanding_cents,
    })[f.sort] ?? "";
  const shown = rows
    .filter(
      (r) =>
        matches(r, f.filter) &&
        (r.patient_name + " " + r.claim_id)
          .toLowerCase()
          .includes(f.search.toLowerCase().trim()),
    )
    .sort(
      (a, b) =>
        f.sign *
          String(value(a)).localeCompare(String(value(b)), "en", {
            numeric: true,
          }) || a.claim_id.localeCompare(b.claim_id),
    );
  return (
    <>
      <div className="cards">
        {(
          [
            [
              FileText,
              "Total claims",
              rows.length,
              count(1) + " denied · " + count(2) + " paid",
            ],
            [
              Layers,
              "Expected reimbursement",
              total("expected_payment_cents"),
              "Gross charges " + total("billed_amount_cents"),
            ],
            [
              Coins,
              "Payments received",
              total("paid_amount_cents"),
              count(2) + " paid claims",
            ],
            [
              CircleAlert,
              "Outstanding",
              total("outstanding_cents"),
              count(1) + " denied claims",
            ],
          ] as const
        ).map(([I, label, v, n]) => (
          <article key={label}>
            <I size={36} strokeWidth={1.35} />
            <div>
              <h3>{label}</h3>
              <div className="figure">{v}</div>
              {n}
            </div>
          </article>
        ))}
      </div>
      <article className="list">
        <div className="flex items-center flex-wrap gap-2 mb-4">
          <h2>Claims</h2>
          {filters.map((name, i) =>
            i < 3 || f.filter === i || (count(i) && count(5) !== count(1)) ? (
              <button
                key={name}
                className="pill"
                aria-pressed={i === f.filter}
                onClick={() => set({ ...f, filter: i })}
              >
                {name} {count(i)}
              </button>
            ) : null,
          )}
          <label className="search">
            <Search size={17} />
            <input
              type="search"
              aria-label="Search claims"
              placeholder="Search patient or claim"
              value={f.search}
              onChange={(e) => set({ ...f, search: e.target.value })}
            />
          </label>
        </div>
        <table>
          <thead>
            <tr>
              {[
                ["Patient", "patient"],
                ["Claim ID", "id"],
                ["Payer status", "payer"],
                ["Outstanding", "amount"],
                ["Investigation", "priority"],
              ].map(([l, k]) => (
                <th key={k}>
                  <button
                    onClick={() =>
                      set({ ...f, sort: k, sign: f.sort === k ? -f.sign : 1 })
                    }
                  >
                    {l}{" "}
                    {f.sort === k ? (
                      f.sign === 1 ? (
                        "↑"
                      ) : (
                        "↓"
                      )
                    ) : (
                      <ArrowUpDown size={12} />
                    )}
                  </button>
                </th>
              ))}
              <th>Action</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((r) => (
              <tr key={r.claim_id}>
                <td>{r.patient_name}</td>
                <td>{r.claim_id}</td>
                <td>
                  <Status s={r.adjudication_status} />
                </td>
                <td>{money(r.outstanding_cents, 0)}</td>
                <td>
                  <Status s={r.status} />
                </td>
                <td>
                  <a
                    href={
                      (rank(r) === 0 || rank(r) === 3 ? "#review/" : "#case/") +
                      r.claim_id
                    }
                    aria-label={"Open " + r.claim_id}
                    onClick={() => sessionStorage.setItem("y", String(scrollY))}
                  >
                    {rank(r) === 4
                      ? "View"
                      : rank(r) === 0
                        ? "Review"
                        : rank(r) === 3
                          ? "View result"
                          : "Open"}{" "}
                    <ArrowRight size={16} />
                  </a>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {!shown.length && (
          <p>No matching claims. Change your search or filter.</p>
        )}
        <div className="flex items-center justify-between mt-3 text-sm">
          <span>Simulations do not change payer status or payments.</span>
          <Button variant="quiet" onClick={reset}>
            <RotateCcw size={16} /> Reset Demo
          </Button>
        </div>
      </article>
    </>
  );
}
function App() {
  const [route, go] = useState(location.hash),
    [rows, list] = useState<Row[]>([]),
    [bundle, show] = useState<Bundle>(),
    [busy, work] = useState(""),
    [message, say] = useState(""),
    [f, set] = useState<Filters>(() => {
      try {
        return (
          JSON.parse(sessionStorage.getItem("filters") || "null") ?? initial
        );
      } catch {
        return initial;
      }
    }),
    [live, progress] = useState<Activity>();
  useEffect(() => sessionStorage.setItem("filters", JSON.stringify(f)), [f]);
  const returnPosition = useRef<{
    route: string;
    y: number;
    session: string;
  } | null>(null);
  useLayoutEffect(() => {
    const saved = returnPosition.current;
    if (
      saved &&
      route === saved.route &&
      bundle &&
      bundle.c.session_id === saved.session
    ) {
      window.scrollTo(0, saved.y);
      returnPosition.current = null;
    }
  }, [route, bundle]);
  const epoch = useRef(0),
    lock = useRef(false),
    modal = useRef<HTMLDialogElement>(null);
  const [screen, id] = route.slice(1).split("/"),
    hub = screen === "hub",
    c = bundle?.c,
    review = screen === "review" && !!c?.request_id;
  async function load(hash: string, note = "") {
    // A response from an earlier screen must never restore a cleared selection.
    const ticket = ++epoch.current;
    const key = hash.split("/")[1];
    go(hash);
    if (hash === "#hub") {
      say("");
      return;
    }
    list([]);
    show(undefined);
    say(note);
    progress(undefined);
    if (!hash) {
      list([]);
      return;
    }
    try {
      const all = await get<Row[]>("/cases");
      if (ticket !== epoch.current) return;
      const session = all[0].session_id;
      const old = sessionStorage.getItem("session");
      sessionStorage.setItem("session", session);
      list(all);
      if (old && old !== session) {
        set(initial);
        sessionStorage.removeItem("y");
        sessionStorage.removeItem("workflow");
        say(
          (note ? note + " " : "") +
            "Demo session changed. Previous selections cleared.",
        );
        history.replaceState(null, "", "#claims");
        go("#claims");
        window.scrollTo(0, 0);
        return;
      }
      if (!key) return;
      if (!all.some((r) => r.claim_id === key)) throw Error("Unknown claim.");
      const item = await get<Case>("/cases/" + key);
      if (item.session_id !== session)
        throw Error("Session changed. Reload claims.");
      let a, e;
      if (item.investigation_id) {
        const url = "/cases/" + key + "/";
        a = await get<Activity>(url + "activity" + query(item));
        if (item.status !== "held")
          e = await get<Evidence>(url + "evidence" + query(item));
      }
      if (ticket === epoch.current) show({ c: item, a, e });
    } catch (err) {
      if (ticket === epoch.current) {
        list([]);
        say(note + " " + String(err) + " Reload to check saved state.");
      }
    }
  }
  useEffect(() => {
    history.scrollRestoration = "manual";
    const change = () => {
      window.scrollTo(0, 0);
      void load(location.hash);
    };
    change();
    window.addEventListener("hashchange", change);
    return () => window.removeEventListener("hashchange", change);
  }, []);
  async function write(op: string, body?: object) {
    if (lock.current) return;
    lock.current = true;
    work(op);
    say("");
    const session = rows[0].session_id,
      reset = op === "reset",
      ticket = ++epoch.current;
    let note = "";
    async function poll() {
      if (ticket !== epoch.current) return;
      try {
        const row = (await get<Row[]>("/cases")).find(
          (x) => x.claim_id === id && x.session_id === session,
        );
        if (row?.investigation_id) {
          const a = await get<Activity>(
            "/cases/" + id + "/activity" + query(row),
          );
          if (ticket === epoch.current) progress(a);
        }
      } catch {
        /* The final read handles failures. */
      }
      if (ticket === epoch.current) setTimeout(poll, 1200);
    }
    if (op === "investigate") setTimeout(poll, 650);
    try {
      await get(reset ? "/demo/reset" : "/cases/" + id + "/" + op, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Demo-Session": session,
        },
        body: JSON.stringify(body),
      });
    } catch (err) {
      note =
        "Request unconfirmed. Check the current session before acting. " +
        String(err);
    }
    if (reset) {
      list([]);
      set(initial);
      sessionStorage.removeItem("y");
      sessionStorage.removeItem("workflow");
      history.replaceState(null, "", "#claims");
    }
    await load(location.hash, note);
    lock.current = false;
    work("");
  }
  if (!route) return <Welcome />;
  return (
    <>
      <header>
        <a href="#">
          <Brand />
        </a>
        <nav>
          {[
            ["claims", "Command Center"],
            ["case", "Investigation"],
            ["review", "Human Review"],
            ["hub", "Agent Hub"],
          ].map(([k, l]) => (
            <a
              key={k}
              aria-current={
                (hub ? "hub" : review ? "review" : id ? "case" : "claims") === k
                  ? "page"
                  : undefined
              }
              onClick={() => {
                if (k === "hub" && screen === "claims")
                  sessionStorage.setItem("y", String(scrollY));
                if (k === "hub" && id && c)
                  returnPosition.current = {
                    route,
                    y: scrollY,
                    session: c.session_id,
                  };
              }}
              href={
                k === "hub"
                  ? "#hub"
                  : k === "claims"
                    ? "#claims"
                    : c && (k === "case" || c.request_id)
                      ? "#" + k + "/" + c.claim_id
                      : undefined
              }
            >
              {l}
            </a>
          ))}
        </nav>
        <div className="flex items-center gap-3 text-sm">
          Synthetic demo <CircleUserRound /> Claims Analyst
        </div>
      </header>
      <div className="banner">
        <Wave />
        {hub ? (
          <div className="greeting">
            <h1>Agent Hub</h1>Meet the five agents that support your claims
            investigations.
          </div>
        ) : id ? (
          <>
            <h1>{review ? "Human Review" : "Investigation Workbench"}</h1>
            {c ? c.patient_name + " · " + id : id}
          </>
        ) : (
          <div className="greeting">
            <h3>Command Center</h3>
            <h1>Welcome Uma</h1>
            Review your backlog, investigate denials and prioritize claims that
            need your attention.
          </div>
        )}
      </div>
      <main>
        {hub ? (
          <AgentHub />
        ) : (
          <>
            {message && (
              <article role="alert">
                <span>{message}</span>{" "}
                <Button variant="quiet" onClick={() => load(location.hash)}>
                  Reload
                </Button>
              </article>
            )}
            {busy && busy !== "investigate" && (
              <p role="status">Checking the saved session…</p>
            )}
            <fieldset disabled={!!busy}>
              {(!rows.length || (id && !c)) && !message ? (
                <article role="status">Loading saved information…</article>
              ) : id && bundle && c ? (
                <>
                  <article className="summary">
                    <div>
                      <h3>Payer status</h3>
                      <Status s={c.adjudication_status} />
                    </div>
                    <div>
                      <h3>Expected reimbursement</h3>
                      {money(c.expected_payment_cents)}
                    </div>
                    <div>
                      <h3>Paid</h3>
                      {money(c.paid_amount_cents)}
                    </div>
                    <div>
                      <h3>Outstanding</h3>
                      {money(c.outstanding_cents)}
                    </div>
                  </article>
                  {review ? (
                    <Review
                      key={c.investigation_id}
                      {...bundle}
                      write={write}
                    />
                  ) : (
                    <Investigation
                      key={id}
                      {...bundle}
                      write={write}
                      busy={busy}
                    />
                  )}
                </>
              ) : !id && rows.length ? (
                <Queue
                  rows={rows}
                  f={f}
                  set={set}
                  reset={() => modal.current?.showModal()}
                />
              ) : null}
            </fieldset>
            {id && (
              <a className="back" href={review ? "#case/" + id : "#claims"}>
                <ArrowLeft size={18} /> Back to{" "}
                {review ? "investigation" : "claims"}
              </a>
            )}
            <dialog ref={modal}>
              <h2>Reset Demo?</h2>
              <p>
                Start a clean session with the ten original claims. Earlier
                investigations and decisions will stay in their previous
                session.
              </p>
              <Button variant="quiet" onClick={() => modal.current?.close()}>
                Cancel
              </Button>{" "}
              <Button
                onClick={() => {
                  modal.current?.close();
                  write("reset", {
                    session_id: rows[0].session_id,
                    confirm: true,
                  });
                }}
              >
                Confirm reset
              </Button>
            </dialog>
          </>
        )}
      </main>
    </>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
