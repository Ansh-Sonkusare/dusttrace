import Link from "next/link";
import TopBar from "@/components/TopBar";
import { markLabel, reviewReport } from "@/lib/actions";
import { dayShort, hhmm } from "@/lib/format";
import { labelName, MIN_MARKS, precisionByLabel, precisionText, sure, type Precision } from "@/lib/photoLabel";
import { getLabelMarks, getLatestRun, getReports, getWard, type CitizenReport } from "@/lib/queries";
import { REPORT_KINDS } from "@/lib/report";
import { siteLabel } from "@/lib/sites";

export const dynamic = "force-dynamic";

const when = (ts: string) => `${dayShort(ts)}, ${hhmm(ts)} IST`;
const kind = (k: string) => REPORT_KINDS[k as keyof typeof REPORT_KINDS] ?? k;

function Place({ r }: { r: CitizenReport }) {
  const spot = r.lat !== null && r.lon !== null && (
    <a href={`https://www.google.com/maps/search/?api=1&query=${r.lat},${r.lon}`} target="_blank" rel="noreferrer" className="tab">
      {r.lat.toFixed(5)}, {r.lon.toFixed(5)}{r.accuracy_m !== null && ` (within ${Math.round(r.accuracy_m)} m)`}
    </a>
  );
  if (r.site_id) return <><Link href={`/sites/${r.site_id}`}>{siteLabel(r.site_id, r.site_name ?? r.site_id)}</Link>{spot && <> · resident at {spot}</>}</>;
  return <>No registered site · {spot}</>;
}

// The photo model's label (issue #74), with how often officers have found that label right so far.
function Label({ r, precision }: { r: CitizenReport; precision: Precision[] }) {
  const p = r.photo;
  if (!p) return null;
  if (!p.label || p.confidence === null)
    return <p className="small muted">{p.tried ? "The photo model could not read this photo." : "The photo model has not labelled this photo yet."}</p>;
  const record = precision.find((x) => x.label === p.label);
  return (
    <p className="label-line">
      <span className="pill">Photo model: {labelName(p.label)}, {sure(p.confidence)} sure</span>
      {record && <span className="small muted">{precisionText(record)}.</span>}
    </p>
  );
}

function Mark({ r }: { r: CitizenReport }) {
  const p = r.photo;
  if (!p?.label) return <span className="muted">{p?.tried ? "Could not be read" : "Not labelled yet"}</span>;
  const head = <>{labelName(p.label)}, <span className="tab">{sure(p.confidence ?? 0)}</span></>;
  if (p.correct !== null) return <>{head}<span className="muted"> · marked {p.correct ? "right" : "wrong"}</span></>;
  return (
    <form action={markLabel} className="decide inline">
      {head}
      <input type="hidden" name="id" value={r.id} />
      <input type="hidden" name="label" value={p.label} />
      <button className="btn" name="label_mark" value="right">Right</button>
      <button className="btn" name="label_mark" value="wrong">Wrong</button>
    </form>
  );
}

// Residents' reports (F2, F8): the officer checks each one. Verified reports count toward the site's Dust
// Score on the next run; rejected ones stop counting toward the inspection list.
export default async function ResidentReportsPage() {
  const [ward, run, fresh, decided, marks] = await Promise.all([
    getWard(), getLatestRun(), getReports("new"), getReports("reviewed", 12), getLabelMarks()]);
  const precision = precisionByLabel(marks.counts);
  return (
    <>
      <TopBar ward={ward} run={run} />
      <main className="view">
        <div>
          <h1>Resident reports</h1>
          <p className="lede">Dust reported from a site&apos;s QR page, or from a place with no site at <a href="/report-dust">/report-dust</a>. Check each one. A verified report counts against the site&apos;s Dust Score from the next run; a rejected one stops counting toward the inspection list. Photos may show people: keep them inside the office.</p>
        </div>
        <section className="panel">
          <div className="ph"><h2>Waiting for a check</h2><span className="meta">{fresh.length} new</span></div>
          <div className="pb">
            {fresh.length === 0 ? <p className="small muted">No new reports.</p> : (
              <ul className="list">
                {fresh.map((r) => (
                  <li key={r.id} className="item">
                    <span className="bar" style={{ background: "var(--line-2)" }} />
                    <div className="report-body">
                      {r.photo ? (
                        <a href={`/api/photos/${r.id}`} target="_blank" rel="noreferrer">
                          <img src={`/api/photos/${r.id}`} width={r.photo.width} height={r.photo.height} alt={`Photo sent with report ${r.id}`} className="thumb" />
                        </a>
                      ) : <div className="thumb none small muted">No photo</div>}
                      <div>
                        <div className="hd"><b>{kind(r.kind)}</b><span>{when(r.at)}</span></div>
                        {r.note && <p>&ldquo;{r.note}&rdquo;</p>}
                        <p><Place r={r} /></p>
                        <Label r={r} precision={precision} />
                        <form action={reviewReport} className="review">
                          <input type="hidden" name="id" value={r.id} />
                          {r.photo?.label && (
                            <fieldset className="mark">
                              <legend className="small muted">Is the photo label right? Optional; it goes in with your check.</legend>
                              <input type="hidden" name="label" value={r.photo.label} />
                              <label><input type="radio" name="label_mark" value="right" /> Right</label>
                              <label><input type="radio" name="label_mark" value="wrong" /> Wrong</label>
                            </fieldset>
                          )}
                          <div className="decide">
                            <button className="btn" name="verdict" value="verified" title="It checks out: counts against the site's Dust Score">Verify</button>
                            <button className="btn" name="verdict" value="rejected" title="Not real or not construction dust: stops counting">Reject</button>
                          </div>
                        </form>
                      </div>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </section>
        <section className="panel">
          <div className="ph"><h2>Checked recently</h2></div>
          <div className="pb">
            {decided.length === 0 ? <p className="small muted">No reports checked yet.</p> : (
              <div className="scroll-x"><table className="tbl">
                <thead><tr><th>Sent</th><th>What</th><th>Where</th><th>Verdict</th><th>Photo label</th></tr></thead>
                <tbody>{decided.map((r) => (
                  <tr key={r.id}>
                    <td>{when(r.at)}</td><td>{kind(r.kind)}</td><td><Place r={r} /></td>
                    <td>{r.status === "verified" ? "Verified" : "Rejected"}{r.reviewed_at && <span className="muted">, {when(r.reviewed_at)}</span>}</td>
                    <td>{r.photo ? <Mark r={r} /> : <span className="muted">No photo</span>}</td>
                  </tr>
                ))}</tbody>
              </table></div>
            )}
          </div>
        </section>
        <section className="panel">
          <div className="ph"><h2>How often the photo label is right</h2><span className="meta">From officers&apos; marks, both wards</span></div>
          <div className="pb">
            <p className="small muted">A general image model (CLIP) labels each photo; it was never trained on Mumbai sites, so its labels are unevaluated until officers mark them. A label&apos;s precision shows once it has {MIN_MARKS} marks. The label never decides enforcement: only a verified report whose photo is labelled at 70% or more shifts the likely cause on its site&apos;s case, and a rejected report&apos;s label counts for nothing.</p>
            {marks.model === null ? <p className="small muted">No photo has been labelled yet.</p> : (
              <>
                <div className="scroll-x"><table className="tbl">
                  <thead><tr><th>Label</th><th>Marks</th><th>Right</th><th>Precision</th></tr></thead>
                  <tbody>{precision.map((p) => (
                    <tr key={p.label}>
                      <td>{labelName(p.label)}</td><td className="tab">{p.marks}</td><td className="tab">{p.right}</td>
                      <td className={p.precision === null ? "muted" : "tab"}>{p.precision === null ? "Not enough marks yet" : `${Math.round(p.precision * 100)}%`}</td>
                    </tr>
                  ))}</tbody>
                </table></div>
                <p className="small muted">Model: {marks.model}. Marks on an earlier model or prompt set are not counted here.</p>
              </>
            )}
          </div>
        </section>
      </main>
    </>
  );
}
