import Link from "next/link";
import TopBar, { MODE } from "@/components/TopBar";
import NoRun from "@/components/Empty";
import { getLatestRun, getRunLog, getWard } from "@/lib/queries";
import { runSteps, type RunLogRow, type Step } from "@/lib/runLog";
import { caseId, dayHour, hhmm, STATE_LABEL } from "@/lib/format";

export const dynamic = "force-dynamic";

const TONE_WORD = { done: "Done", quiet: "Nothing to do", warn: "Look at this" } as const;

function Steps({ steps }: { steps: Step[] }) {
  return (
    <ol className="steps">
      {steps.map((s) => (
        <li key={s.key} className={`step ${s.tone}`}>
          <span className="step-dot" aria-label={TONE_WORD[s.tone]} title={TONE_WORD[s.tone]} />
          <b>{s.label}</b>
          <span className="muted">{s.detail}</span>
        </li>
      ))}
    </ol>
  );
}

function Detail({ r, wardId }: { r: RunLogRow; wardId: string }) {
  if (!r.changes.length && !r.phones.length && !r.notes.length) return null;
  return (
    <div className="run-detail small">
      {r.changes.length > 0 && (<>
        <p className="sub">Cases that changed</p>
        <ul>{r.changes.map((c, i) => (
          <li key={i}><Link href={`/cases?q=${c.case_id}`}>{caseId(c.case_id, wardId)}</Link> · {c.site_name} → <b>{STATE_LABEL[c.state] ?? c.state}</b>{c.reason ? <span className="muted">. {c.reason}</span> : null}</li>
        ))}</ul>
      </>)}
      {r.phones.length > 0 && (<>
        <p className="sub">Sent to phones</p>
        <ul>{r.phones.map((p, i) => (
          <li key={i}>{p.title} <span className="muted">· {p.channel.startsWith("ntfy") ? "ntfy" : "Telegram"}{p.ok ? "" : ", failed"}</span></li>
        ))}</ul>
      </>)}
      {r.notes.length > 0 && (<>
        <p className="sub">AI notes written</p>
        <ul>{r.notes.map((n, i) => (
          <li key={i}><Link href={`/cases?q=${n.case_id}`}>{caseId(n.case_id, wardId)}</Link> · {n.headline}</li>
        ))}</ul>
      </>)}
    </div>
  );
}

export default async function RunsPage() {
  const [ward, run] = await Promise.all([getWard(), getLatestRun()]);
  if (!ward || !run) return (<><TopBar ward={ward} run={run} /><main className="view"><NoRun /></main></>);
  const runs = await getRunLog(24);
  const [latest, ...earlier] = runs;
  const next = new Date(Date.parse(latest.created_at) + 3600_000).toISOString();

  return (
    <>
      <TopBar ward={ward} run={run} />
      <main className="view">
        <div>
          <h1>Run log</h1>
          <p className="lede">DustTrace runs by itself every hour on GitHub Actions. Each run fetches the air and the weather, forecasts 72 hours ahead, scores every site, updates the cases, sends alerts and writes notes. Below is what each run did, from what it left in the database; nobody pressed a button.</p>
        </div>
        <section className="panel">
          <div className="ph">
            <h2>Latest run, {dayHour(latest.created_at)} IST</h2>
            <span className="meta"><span className={`pill ${MODE[latest.data_mode as keyof typeof MODE]?.cls ?? ""}`}>{MODE[latest.data_mode as keyof typeof MODE]?.label ?? latest.data_mode}</span> · next run about {hhmm(next)} IST</span>
          </div>
          <div className="pb grid-case">
            <Steps steps={runSteps(latest)} />
            <Detail r={latest} wardId={ward.id} />
          </div>
        </section>
        {earlier.length > 0 && (
          <section className="panel">
            <div className="ph"><h2>Earlier runs</h2><span className="meta">The last {runs.length} runs for this ward · open one for its steps</span></div>
            <div className="pb">
              {earlier.map((r) => {
                const steps = runSteps(r);
                const did = steps.filter((s) => s.tone === "done" && !["readings", "weather", "forecast", "scores"].includes(s.key));
                const warn = steps.some((s) => s.tone === "warn");
                return (
                  <details key={r.id} className="run">
                    <summary>
                      <span className="tab">{dayHour(r.created_at)}</span>
                      <span className="muted">{did.length ? did.map((s) => s.detail).join(" · ") : "Forecast and scores updated; nothing else to do"}</span>
                      {warn && <span className="pill caution">Look at this</span>}
                    </summary>
                    <div className="grid-case" style={{ paddingTop: 10 }}>
                      <Steps steps={steps} />
                      <Detail r={r} wardId={ward.id} />
                    </div>
                  </details>
                );
              })}
            </div>
          </section>
        )}
      </main>
    </>
  );
}
