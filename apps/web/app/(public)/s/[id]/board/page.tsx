import { headers } from "next/headers";
import { notFound } from "next/navigation";
import Logo from "@/components/Logo";
import NearbyPm from "@/components/NearbyPm";
import { getDustScores, getLatestRun, getSite, getStationPm, getWard } from "@/lib/queries";
import { SCORE_BAND, dayShort, hhmm } from "@/lib/format";
import { siteQrSvg } from "@/lib/qr";
import { stationPm } from "@/lib/stationPm";

export const dynamic = "force-dynamic";

// Board view of the public site page, for a screen at the site gate (PRD F8): the Dust Score, PM10 at
// the nearest station and the QR code, readable from across the road. Reloads itself every 5 minutes.
export default async function SiteBoardPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const site = await getSite(id);
  if (!site) notFound();
  const [run, ward, pmRows, h] = await Promise.all([getLatestRun(site.ward_id), getWard(site.ward_id), getStationPm(id), headers()]);
  const s = run ? (await getDustScores(run.id, id))[0] : undefined;
  const band = s ? SCORE_BAND[s.band] : null;
  const qr = await siteQrSvg(process.env.PUBLIC_BASE_URL ?? `${h.get("x-forwarded-proto") ?? "http"}://${h.get("host")}`, id);
  const now = new Date();

  return (
    <main className="board">
      <meta httpEquiv="refresh" content="300" />
      <header className="pub-head"><Logo size={44} /><b>DustTrace</b><span className="muted">Construction dust in {ward?.name ?? "the ward"}</span></header>
      <h1>{site.name}</h1>
      {(site.demo || run?.data_mode !== "live") && (
        <div className="banner">Demo site for the DustTrace prototype. The score uses simulated monitor data and is not an official rating.</div>
      )}
      <section className="board-grid">
        <div className="panel">
          <h2>Dust Score</h2>
          {s && band ? (
            <>
              <div className="score-v"><span className="tab">{Math.round(s.score)}</span><small>/100</small></div>
              <p><span className={`pill ${band.tone}`}>{band.label}</span> {band.meaning}</p>
            </>
          ) : <p className="muted">No score yet.</p>}
        </div>
        <div className="panel">
          <h2>PM10 at the nearest station</h2>
          <NearbyPm pm={stationPm(pmRows, now)} />
        </div>
        <div className="panel board-qr">
          <div className="qr" dangerouslySetInnerHTML={{ __html: qr }} />
          <p>Scan for this site&apos;s Safe-Work Windows, or to report dust.</p>
        </div>
      </section>
      <footer className="muted">Shown at {hhmm(now.toISOString())} IST, {dayShort(now.toISOString())} · DustTrace · Team ARA IGNITE</footer>
    </main>
  );
}
