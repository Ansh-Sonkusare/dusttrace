import TopBar, { MODE } from "@/components/TopBar";
import NoRun from "@/components/Empty";
import PrintButton from "@/components/PrintButton";
import { dueStops, OUTCOMES } from "@/lib/officer";
import { getLatestRun, getOfficerActions, getRanking, getWard } from "@/lib/queries";
import { ACTION_LABEL, dayShort, hhmm } from "@/lib/format";
import { siteLabel } from "@/lib/sites";

export const dynamic = "force-dynamic";

// The day's list for the ward office (PRD: "exports the daily list as ward-office PDF"): the same stops as /officer,
// in visiting order, each with its top two reasons, boxes for the outcome and lines for the officer's note. Prints
// to A4 from the browser.
export default async function OfficerPrintPage() {
  const [ward, run] = await Promise.all([getWard(), getLatestRun()]);
  if (!ward || !run) return (<><TopBar ward={ward} run={run} /><main className="view"><NoRun /></main></>);
  const [ranking, todo] = await Promise.all([getRanking(run.id), getOfficerActions()]);
  const stops = dueStops({ lat: ward.center_lat, lon: ward.center_lon }, ranking, todo);
  const today = new Date().toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long", year: "numeric", timeZone: "Asia/Kolkata" });

  return (
    <>
      <TopBar ward={ward} run={run} />
      <main className="view sheet">
        <div>
          <h1>Today&apos;s visits, {ward.name}</h1>
          <p className="lede">{today}. {stops.length} {stops.length === 1 ? "site" : "sites"} in visiting order from the middle of the ward. From the forecast issued {dayShort(run.issued_at)}, {hhmm(run.issued_at)} IST. Data: {MODE[run.data_mode].label}.</p>
          <p className="small no-print" style={{ margin: "10px 0 0" }}><PrintButton label="Print or save as PDF" /></p>
        </div>
        {stops.length === 0 ? <p className="lede">Nothing needs a visit in this forecast.</p> : (
          <ol className="visits">
            {stops.map((r, i) => {
              const open = todo.filter((t) => t.site_id === r.site_id);
              return (
                <li key={r.site_id} className="visit">
                  <div className="hd">
                    <b className="tab">{i + 1}.</b>
                    <b>{siteLabel(r.site_id, r.name)}</b>
                    {r.demo && <span>(demo site, approximate position)</span>}
                    <span className="meta tab">rank {r.rank} · {Math.round(r.score)} points · {r.lat.toFixed(4)}, {r.lon.toFixed(4)}</span>
                  </div>
                  <ul className="why">{r.reasons.slice(0, 2).map((x) => <li key={x}>{x}</li>)}</ul>
                  {open.length > 0 && <p className="why">Open: {open.map((t) => `${ACTION_LABEL[t.action] ?? t.action} (${t.rule})`).join(", ")}</p>}
                  <div className="found">
                    <span>Found:</span>
                    {Object.values(OUTCOMES).map((label) => <span key={label}><i className="box" /> {label}</span>)}
                    <span>Time: ________</span>
                  </div>
                  <div className="write">Officer&apos;s note<span /><span /></div>
                </li>
              );
            })}
          </ol>
        )}
        <p className="sign">Officer: ______________________ &nbsp; Signature: ______________________</p>
      </main>
    </>
  );
}
