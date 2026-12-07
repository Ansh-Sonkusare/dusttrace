import Logo from "@/components/Logo";
import PublicMap from "@/components/PublicMap";
import { getLatestRun, getScoredSites, getWard } from "@/lib/queries";
import { publicScores } from "@/lib/publicApi";
import { SCORE_BAND, dayShort, hhmm } from "@/lib/format";
import { WARDS } from "@/lib/wards";

export const dynamic = "force-dynamic";

// The public Dust Score map (PRD F8): no password, the ward from ?ward= only (proxy.ts). Only the public
// shape (publicScores) reaches the browser: nothing about receptors, people, notes or reports.
export default async function PublicMapPage() {
  const [ward, run] = await Promise.all([getWard(), getLatestRun()]);
  const sites = run ? publicScores(await getScoredSites(run.id)) : [];
  const demoSites = sites.some((s) => s.demo);
  const synthetic = run?.data_mode === "synthetic" || run?.data_mode === "mixed";

  return (
    <main className="public wide">
      <header className="pub-head"><Logo /><b>DustTrace</b><span className="muted small">Construction dust in Mumbai</span></header>
      <h1>Dust Scores in {ward?.name ?? "the ward"}</h1>
      <nav className="wards" aria-label="Ward">
        {WARDS.map((w) => <a key={w.id} href={`/map?ward=${w.id}`} aria-current={w.id === ward?.id ? "page" : undefined}>{w.name}</a>)}
      </nav>
      <p className="lede" style={{ margin: 0 }}>
        Every active construction site with a Dust Score, from 0 to 100. Higher is better: it rewards a trusted dust monitor, few dust spikes, following Safe-Work Windows, few verified complaints and a clean inspection record. Open a site to see its score, the air at the nearest station and how to report dust.
      </p>
      {(demoSites || synthetic) && (
        <div className="banner">
          {demoSites && "Demo sites, with a dashed ring, are placed and scored with simulated monitor data for the prototype. "}
          {synthetic && "This run's forecast is partly from synthetic station data. "}
          These scores are not official ratings.
        </div>
      )}
      {!ward || !run ? (
        <section className="panel"><div className="pb"><p className="small muted" style={{ margin: 0 }}>No Dust Scores for this ward yet.</p></div></section>
      ) : sites.length === 0 ? (
        <section className="panel"><div className="pb"><p className="small muted" style={{ margin: 0 }}>No site in this ward has a Dust Score yet.</p></div></section>
      ) : (
        <>
          <section className="panel">
            <PublicMap center={[ward.center_lon, ward.center_lat]} boundary={ward.boundary} sites={sites} />
            <p className="small muted legend">
              {Object.values(SCORE_BAND).map((b) => <span key={b.label}><i className={`dot ${b.tone}`} /> {b.label}</span>)}
              <span>Scores from {hhmm(run.issued_at)} IST, {dayShort(run.issued_at)}</span>
            </p>
          </section>
          <section className="panel">
            <div className="ph"><h2>{sites.length} {sites.length === 1 ? "site" : "sites"}</h2><span className="meta">Lowest score first</span></div>
            <div className="pb">
              <div className="scroll-x"><table className="tbl">
                <thead><tr><th>Site</th><th>Dust Score</th></tr></thead>
                <tbody>
                  {[...sites].sort((a, b) => a.score - b.score || a.name.localeCompare(b.name)).map((s) => {
                    const band = SCORE_BAND[s.band as keyof typeof SCORE_BAND];
                    return (
                      <tr key={s.site_id}>
                        <td><a href={`/s/${encodeURIComponent(s.site_id)}`}>{s.name}</a>{s.demo && <> <span className="pill">Demo</span></>}</td>
                        <td><span className="tab">{s.score}</span> <span className={`pill ${band?.tone ?? ""}`}>{band?.label ?? s.band}</span></td>
                      </tr>
                    );
                  })}
                </tbody>
              </table></div>
            </div>
          </section>
        </>
      )}
      <footer className="small muted">DustTrace · Team ARA IGNITE</footer>
    </main>
  );
}
