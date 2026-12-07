import Link from "next/link";
import { siteLabel } from "@/lib/sites";
import TopBar from "@/components/TopBar";
import NoRun from "@/components/Empty";
import OfficerApp from "@/components/OfficerApp";
import { dueStops, offlineStop, OUTCOMES, type Stop } from "@/lib/officer";
import { getLatestRun, getLoggedToday, getOfficerActions, getRanking, getRecentInspections, getWard } from "@/lib/queries";
import { ACTION_LABEL, dayHour } from "@/lib/format";

export const dynamic = "force-dynamic";

// The officer app (PRD F6) on a phone: today's stops on a map and in visiting order, one tap per outcome with an
// optional photo, kept on the phone while there is no signal. The next forecast run re-ranks the list and counts
// confirmed violations. `?shell=1` renders the copy the phone keeps for no signal: public names and places only,
// because anyone holding the phone can open that copy without the password.
export default async function OfficerPage({ searchParams }: { searchParams: Promise<{ shell?: string }> }) {
  const shell = (await searchParams).shell === "1";
  const [ward, run] = await Promise.all([getWard(), getLatestRun()]);
  if (!ward || !run) return (<><TopBar ward={ward} run={run} /><main className="view"><NoRun /></main></>);
  const [ranking, todo, recent, logged] = await Promise.all([getRanking(run.id), getOfficerActions(),
    shell ? [] : getRecentInspections(), shell ? {} : getLoggedToday()]);
  const start = { lat: ward.center_lat, lon: ward.center_lon };
  const full: Stop[] = dueStops(start, ranking, todo).map((r) => ({
    site_id: r.site_id, label: siteLabel(r.site_id, r.name), lat: r.lat, lon: r.lon, demo: r.demo,
    detail: { rank: r.rank, score: Math.round(r.score), reasons: r.reasons.slice(0, 2),
      open: todo.filter((t) => t.site_id === r.site_id).map((t) => `${ACTION_LABEL[t.action] ?? t.action} (${t.rule})`) },
  }));
  const stops = shell ? full.map(offlineStop) : full;

  return (
    <>
      <TopBar ward={ward} run={run} />
      <main className="view officer">
        <div>
          <h1>Today&apos;s visits</h1>
          <p className="lede">{stops.length} {stops.length === 1 ? "site" : "sites"} in visiting order from the middle of the ward. A site whose Dust Score is below 40 is always on the list; one at 80 or more gets no routine visit, only one for an open action. Tap what you find: it is logged at once, kept on this phone until there is signal, and counted by the next forecast run.</p>
          {stops.length > 0 && <p className="small" style={{ margin: "8px 0 0" }}><Link href="/officer/print">Print today&apos;s list for the ward office</Link></p>}
        </div>
        <OfficerApp ward={ward.id} stops={stops} start={start} boundary={ward.boundary ?? null} logged={logged} shell={shell} />
        {!shell && <section className="panel">
          <div className="ph"><h2>Logged recently</h2></div>
          <div className="pb">
            {recent.length === 0 ? <p className="small muted">No outcomes logged yet.</p> : (
              <div className="scroll-x"><table className="tbl"><thead><tr><th>When</th><th>Site</th><th>Outcome</th><th>Photo</th><th>Note</th></tr></thead>
                <tbody>{recent.map((x) => (
                  <tr key={x.id}><td>{dayHour(x.at)}</td><td>{siteLabel(x.site_id, x.site_name)}</td>
                    <td>{OUTCOMES[x.outcome as keyof typeof OUTCOMES] ?? x.outcome}</td>
                    <td>{x.photo ? <a href={`/api/inspection-photos/${x.id}`} target="_blank" rel="noreferrer">Photo</a> : <span className="muted">None</span>}</td>
                    <td className="muted">{x.note}</td></tr>
                ))}</tbody></table></div>
            )}
          </div>
        </section>}
      </main>
    </>
  );
}
