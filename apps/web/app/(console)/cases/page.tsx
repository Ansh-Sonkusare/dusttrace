import Link from "next/link";
import TopBar from "@/components/TopBar";
import NoRun from "@/components/Empty";
import PhotoReply from "@/components/PhotoReply";
import { decideAction } from "@/lib/actions";
import { caseHaystack, caseSite, explanationParts, fixTable, matchesQuery, searchWords, splitActions, triggerLabel, type FixCell } from "@/lib/cases";
import { getLatestRun, getOpenCases, getVerifications, getWard, type CaseAction } from "@/lib/queries";
import { ACTION_LABEL, CAUSE_LABEL, caseId, dayHour, ROUTE_LABEL, STATE_LABEL, STATUS_WORD } from "@/lib/format";

export const dynamic = "force-dynamic";

const VERDICT = { drop: ["go", "Dropped"], no_drop: ["caution", "No drop"], insufficient: ["", "Not enough data"] } as const;
const TONE: Record<string, string> = { proposed: "dust", approved: "go", declined: "", expired: "avoid", requested: "caution" };
const FINDING = { problem: "shows a dust problem", in_order: "shows the site in order" } as const;
const pct = (v: number) => `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v)}%`;

function SiteName({ c, href }: { c: Parameters<typeof caseSite>[0]; href?: string }) {
  const { label, tag } = caseSite(c);
  return <>{href ? <Link href={href}>{label}</Link> : label}{tag && <> <span className="pill">{tag}</span></>}</>;
}

// The site's reply to a photo request (D1): the officer answers it here; nothing is assumed either way.
function Reply({ a }: { a: CaseAction }) {
  const r = a.reply;
  if (!r) return a.status === "requested" ? <PhotoReply id={a.id} /> : null;
  if (!r.received) return <p>Marked not received {dayHour(r.answered_at)}. {a.status === "requested" ? "The next run escalates it under D7" : "D7 escalated it"}; nothing is assumed.</p>;
  return (
    <div className="report-body" style={{ marginTop: 8 }}>
      <a href={`/api/site-photos/${a.id}`} target="_blank" rel="noreferrer">
        <img src={`/api/site-photos/${a.id}`} width={r.width ?? undefined} height={r.height ?? undefined} alt={`Photo the site sent for request ${a.id}`} className="thumb" />
      </a>
      <p>Received {dayHour(r.answered_at)}: the officer found it {FINDING[r.finding!]}. {r.finding === "problem" ? "It counts as a line of evidence from the next run." : "Enforcement that rests on one signal stays held back."}</p>
    </div>
  );
}

function ActionRow({ a }: { a: CaseAction }) {
  return (
    <li className="item">
      <span className="bar" style={{ background: a.status === "proposed" ? "var(--dust)" : "var(--line-2)" }} />
      <div>
        <div className="hd">
          <b>{ACTION_LABEL[a.action] ?? a.action}</b>
          <span>{a.rule} · {ROUTE_LABEL[a.route]}</span>
          <span className={`pill ${TONE[a.status] ?? ""}`} style={{ marginLeft: "auto" }}>{STATUS_WORD[a.status] ?? a.status}</span>
        </div>
        <p>{a.reason}{a.deadline && a.status === "requested" ? ` Reply by ${dayHour(a.deadline)}.` : ""}</p>
        {a.action === "REQUEST_SITE_PHOTO" && <Reply a={a} />}
        {a.status === "proposed" && (
          <form action={decideAction} className="decide">
            <input type="hidden" name="id" value={a.id} />
            <button className="btn primary" name="verdict" value="approved">Approve</button>
            <button className="btn" name="verdict" value="declined">Decline</button>
          </form>
        )}
      </div>
    </li>
  );
}

// One line per action already taken or sent: the record, folded away under the decisions.
function DoneRow({ a }: { a: CaseAction }) {
  return (
    <li>
      <span className="dn-what"><b>{ACTION_LABEL[a.action] ?? a.action}</b> <span className="muted">{a.rule} · {ROUTE_LABEL[a.route]}</span></span>
      {a.site_done_at ? <span className="pill go">Done by site</span> : <span className={`pill ${TONE[a.status] ?? ""}`}>{STATUS_WORD[a.status] ?? a.status}</span>}
      <span className="dn-why muted">{a.reason}{a.site_done_at ? ` The site marked it done ${dayHour(a.site_done_at)}.` : ""}</span>
    </li>
  );
}

function Fix({ c }: { c: FixCell }) {
  const extra = `${c.sent} sent${c.unmeasured ? `, ${c.unmeasured} without enough readings` : ""}`;
  if (c.mean === null) return <td className="muted" title={extra}>Not enough checks{c.sent ? <span className="small"> ({extra})</span> : null}</td>;
  return <td className="tab" title={extra}>{pct(c.mean)} <span className="small muted">{c.n} {c.n === 1 ? "check" : "checks"}</span></td>;
}

export default async function CasesPage({ searchParams }: { searchParams: Promise<{ q?: string | string[] }> }) {
  const [ward, run, params] = await Promise.all([getWard(), getLatestRun(), searchParams]);
  const query = (Array.isArray(params.q) ? params.q[0] : params.q ?? "").slice(0, 200).trim();
  if (!ward || !run) return (<><TopBar ward={ward} run={run} /><main className="view"><NoRun /></main></>);
  const [cases, checks] = await Promise.all([getOpenCases(), getVerifications()]);
  const fixes = fixTable(checks.fixes);
  const words = searchWords(query);
  const shown = cases.filter((c) => matchesQuery(caseHaystack(c), words));
  const needYou = shown.reduce((n, c) => n + splitActions(c.actions.filter((a) => a.phase === "final")).decide.length, 0);

  return (
    <>
      <TopBar ward={ward} run={run} />
      <main className="view">
        <div>
          <h1>Cases</h1>
          <p className="lede">Every trigger opens a case. The Dust Response Agent weighs the likely cause and picks actions under dust rules D1–D10, each with who has to approve it. It never takes enforcement on one signal alone, never assumes a reply, and a stop-work order is only ever a recommendation. Alerts go to phones over free channels (ntfy, Telegram) when they are set up; otherwise they are logged, not sent.</p>
        </div>
        {cases.length > 0 && (
          <form method="get" className="search" role="search">
            <input type="search" name="q" defaultValue={query} placeholder="Search: site, case number, trigger, rule" aria-label="Search cases" />
            <button className="btn">Search</button>
            {query && <span className="small muted">{shown.length} of {cases.length} open cases · <Link href="/cases">Clear</Link></span>}
          </form>
        )}
        {cases.length === 0 ? <section className="panel"><div className="pb"><p className="small muted">No open cases. Nothing triggered in the latest run.</p></div></section>
          : shown.length === 0 ? <section className="panel"><div className="pb"><p className="small muted">No open case matches “{query}”. Try a site name, a case number such as 176, or a trigger such as resident report.</p></div></section>
          : (
          <section className="panel">
            <div className="ph"><h2>Open cases</h2><span className="meta">{needYou} waiting on you · the ones with decisions come first</span></div>
            <div className="scroll-x"><table className="tbl case-index">
              <thead><tr><th>Case</th><th>Site</th><th>Why it opened</th><th>State</th><th>Needs you</th></tr></thead>
              <tbody>
                {shown.map((c) => {
                  const n = splitActions(c.actions.filter((a) => a.phase === "final")).decide.length;
                  return (
                    <tr key={c.id}>
                      <td className="tab"><a href={`#case-${c.id}`}>{caseId(c.id, c.ward_id)}</a></td>
                      <td><SiteName c={c} /></td>
                      <td><span className="chips">{c.triggers.map((t) => <span key={t} className="pill">{triggerLabel(t)}</span>)}</span></td>
                      <td className="muted">{STATE_LABEL[c.state] ?? c.state}</td>
                      <td>{n ? <span className="pill dust">{n} to decide</span> : <span className="muted">–</span>}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table></div>
          </section>
        )}
        {shown.map((c) => {
          const { decide, done } = splitActions(c.actions.filter((a) => a.phase === "final"));
          const [top, second] = c.hypotheses;
          return (
            <section key={c.id} id={`case-${c.id}`} className="panel case">
              <div className="ph">
                <h2><SiteName c={c} href={`/sites/${c.site_id}`} /></h2>
                <span className="meta">{caseId(c.id, c.ward_id)} · opened {dayHour(c.opened_at)} · <span className="pill">{STATE_LABEL[c.state] ?? c.state}</span> · <a href={`/api/cases/${c.id}`} download>Case file (JSON)</a></span>
              </div>
              <div className="pb">
                <div className="chips" style={{ marginBottom: 14 }}>
                  <span className="small muted">Why it opened</span>
                  {c.triggers.map((t) => <span key={t} className="pill">{triggerLabel(t)}</span>)}
                  <span className="small muted">· Evidence: {c.signals.join(", ") || "none yet"}</span>
                </div>
                {c.explanation && (
                  <div className="note">
                    <p className="note-hd">{c.explanation.text.headline}</p>
                    <dl>{explanationParts(c.explanation.text).map(([label, text]) => <div key={label}><dt>{label}</dt><dd>{text}</dd></div>)}</dl>
                    <p className="small muted" style={{ margin: "10px 0 0" }}>Written by AI ({c.explanation.model}) from this case file, {dayHour(c.explanation.at)}. The actions below are the record; check against them.</p>
                  </div>
                )}
              </div>
              <div className="pb grid-case">
                <div>
                  <p className="sub">{decide.length ? `Needs your decision (${decide.length})` : "Nothing waits on you"}</p>
                  {decide.length > 0 && <ul className="list">{decide.map((a) => <ActionRow key={a.id} a={a} />)}</ul>}
                  {done.length > 0 && (
                    <details className="done">
                      <summary>Already done or sent to the site ({done.length})</summary>
                      <ul>{done.map((a) => <DoneRow key={a.id} a={a} />)}</ul>
                    </details>
                  )}
                </div>
                <div className="small side">
                  <p className="sub">Likely cause</p>
                  <p className="big">{top ? `${CAUSE_LABEL[top[0]] ?? top[0]} ${Math.round(top[1] * 100)}%` : "–"}</p>
                  {second && <p className="muted" style={{ margin: "0 0 14px" }}>then {CAUSE_LABEL[second[0]] ?? second[0]} {Math.round(second[1] * 100)}%</p>}
                  <p className="sub">What changed</p>
                  <p className="muted">{c.what_changed}</p>
                  <p className="sub">Next</p>
                  <p className="muted">{c.stop_reason}</p>
                  <p className="sub">History</p>
                  <ol className="muted" style={{ margin: 0, paddingLeft: 18 }}>{c.history.map((h, i) => <li key={i}>{STATE_LABEL[h.state] ?? h.state}, <span className="tab">{dayHour(h.at)}</span></li>)}</ol>
                </div>
              </div>
            </section>
          );
        })}
        <section className="panel">
          <div className="ph"><h2>Did the fixes work?</h2><span className="meta">PM10 at the nearest real station or node downwind, against earlier days with the same wind</span></div>
          <div className="pb">
            {checks.recent.length === 0 ? (
              <p className="small muted" style={{ marginTop: 0 }}>No action has been checked yet. Six hours after an action, the agent compares PM10 downwind of the site with the same hours on earlier days with the same wind; a drop of 10% or more closes the case.</p>
            ) : (
              <div className="scroll-x"><table className="tbl">
                <thead><tr><th>Site</th><th>Action</th><th>From</th><th>PM10 then</th><th>Comparable days</th><th>Result</th></tr></thead>
                <tbody>
                  {checks.recent.map((v) => (
                    <tr key={v.id} title={v.note ?? undefined}>
                      <td><SiteName c={v} /></td>
                      <td>{ACTION_LABEL[v.action] ?? v.action}</td>
                      <td>{dayHour(v.window_start)}</td>
                      <td className="tab">{v.during !== null ? `${Math.round(v.during)} µg/m³` : "–"}</td>
                      <td className="tab">{v.baseline !== null ? `${Math.round(v.baseline)} µg/m³ (${v.days} days)` : "–"}</td>
                      <td><span className={`pill ${VERDICT[v.verdict][0]}`}>{VERDICT[v.verdict][1]}{v.change_pct !== null ? ` ${v.change_pct > 0 ? "+" : ""}${Math.round(v.change_pct)}%` : ""}</span></td>
                    </tr>
                  ))}
                </tbody>
              </table></div>
            )}
            {fixes.rows.length > 0 && (
              <>
                <p className="small" style={{ margin: "16px 0 6px" }}><b>Which fix works for which cause</b></p>
                <div className="scroll-x">
                  <table className="tbl">
                    <thead><tr><th>Fix</th><th>All causes</th>{fixes.causes.map((k) => <th key={k}>Top cause: {CAUSE_LABEL[k] ?? "not known"}</th>)}</tr></thead>
                    <tbody>
                      {fixes.rows.map((r) => (
                        <tr key={r.action}>
                          <td>{ACTION_LABEL[r.action] ?? r.action}</td>
                          <Fix c={r.all} />
                          {fixes.causes.map((k) => <Fix key={k} c={r.byCause[k]} />)}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <p className="small muted" style={{ marginBottom: 0 }}>Average change in PM10 after each fix the agent sent, by the top cause its case held when the fix was checked (or holds now, if not yet checked), over the checks that reached a verdict. A check without enough readings is left out of the average; a cell with no verdict yet says not enough checks.</p>
              </>
            )}
          </div>
        </section>
      </main>
    </>
  );
}
