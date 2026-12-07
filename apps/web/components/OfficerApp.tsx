"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import StopMap from "./StopMap";
import { hhmm } from "@/lib/format";
import { canSend, OUTCOMES, type Outcome, type Point, type Stop } from "@/lib/officer";
import { answer, newId, outbox, toForm, type Sent, type Waiting } from "@/lib/outbox";
import { phoneOutbox } from "@/lib/outboxDb";
import { shrink } from "@/lib/shrink";

type Logged = Record<string, { outcome: string; at: string }>;

const OFFLINE_CACHE = "dusttrace-officer-2";   // the cache public/officer-sw.js answers from
const outcomeLabel = (o: string) => OUTCOMES[o as Outcome] ?? o;

async function send(w: Waiting): Promise<Sent> {
  const res = await fetch("/api/inspections", { method: "POST", body: toForm(w), headers: { Accept: "application/json" },
    signal: AbortSignal.timeout(60_000) });
  const body = await res.json().catch(() => null);
  return answer(res.status, body?.message);
}

const flush = outbox(phoneOutbox, send);

// Keep the copy of this ward's page for no signal (public facts only: /officer?shell=1, see lib/officer.ts offlineStop)
// and the build files it runs on where the service worker finds them, and drop the files an earlier build used. The
// copy is kept per ward, and under /officer for the ward seen last (the ward a plain /officer opens).
async function keepForOffline(ward: string) {
  const files = new Set(performance.getEntriesByType("resource").map((e) => new URL(e.name))
    .filter((u) => u.origin === location.origin && u.pathname.startsWith("/_next/static/")).map((u) => u.pathname + u.search));
  const cache = await caches.open(OFFLINE_CACHE);
  const kept = new Set<string>();
  for (const r of await cache.keys()) {
    const u = new URL(r.url);
    if (!u.pathname.startsWith("/_next/static/") || files.has(u.pathname + u.search)) kept.add(u.pathname + u.search);
    else await cache.delete(r);
  }
  await cache.addAll(["/maplibre/maplibre-gl-worker.mjs", ...files].filter((p) => !kept.has(p)));
  const shell = await fetch(`/officer?ward=${encodeURIComponent(ward)}&shell=1`);
  if (!shell.ok) return;
  await cache.put(`/officer?ward=${encodeURIComponent(ward)}`, shell.clone());
  await cache.put("/officer", shell);
}

// The officer's day on a phone: the outbox status, the map and one card per stop. A tap on an outcome logs it at once
// (with the photo, if one is attached): it is kept on the phone first and sent when there is a connection. `shell` is
// the copy the phone keeps for no signal: public names and places only.
export default function OfficerApp({ ward, stops, start, boundary, logged, shell }: {
  ward: string;
  stops: Stop[];
  start: Point;
  boundary: { type: "Polygon"; coordinates: number[][][] } | null;
  logged: Logged;
  shell: boolean;
}) {
  const router = useRouter();
  const [waiting, setWaiting] = useState<Waiting[]>([]);
  const [online, setOnline] = useState(true);
  const [sent, setSent] = useState<Logged>({});
  const [alert, setAlert] = useState<string | null>(null);

  const sync = useCallback(async () => {
    try {
      const before = await phoneOutbox.all();
      const r = await flush();
      const after = await phoneOutbox.all();
      setWaiting(after);
      const gone = before.filter((b) => !after.some((a) => a.client_id === b.client_id));
      if (gone.length) {
        setSent((s) => ({ ...s, ...Object.fromEntries(gone.map((w) => [w.site_id, { outcome: w.outcome, at: w.at }])) }));
        router.refresh();
      }
    } catch {
      setAlert("This browser could not open the phone's outbox. Outcomes are sent only while there is signal.");
    }
  }, [router]);

  useEffect(() => {
    setOnline(canSend(navigator.onLine, location.hostname));
    void sync();
    const up = () => { setOnline(true); void sync(); };
    const down = () => setOnline(canSend(false, location.hostname));
    const back = () => { if (document.visibilityState === "visible") void sync(); };
    addEventListener("online", up);
    addEventListener("offline", down);
    document.addEventListener("visibilitychange", back);
    if ("serviceWorker" in navigator) {
      const keep = () => navigator.serviceWorker.register("/officer-sw.js")
        .then(() => keepForOffline(ward)).catch(() => {});
      if (document.readyState === "complete") void keep();
      else addEventListener("load", () => void keep(), { once: true });
    }
    return () => {
      removeEventListener("online", up);
      removeEventListener("offline", down);
      document.removeEventListener("visibilitychange", back);
    };
  }, [sync, ward]);

  const pending = waiting.filter((w) => !w.refused);
  const refused = waiting.filter((w) => w.refused);

  // A connection can come back without an "online" event (weak signal): try again every 30 s while anything waits.
  useEffect(() => {
    if (!pending.length) return;
    const t = setInterval(() => { if (canSend(navigator.onLine, location.hostname)) void sync(); }, 30_000);
    return () => clearInterval(t);
  }, [pending.length, sync]);

  async function discard(w: Waiting) {
    await phoneOutbox.remove(w.client_id);
    setWaiting(await phoneOutbox.all());
  }

  async function log(stop: Stop, outcome: Outcome, note: string, photo: Blob | null) {
    const w: Waiting = { client_id: newId(), site_id: stop.site_id, site_name: stop.label, outcome, note: note.trim(),
      at: new Date().toISOString(), photo: photo ? await photo.arrayBuffer() : null };
    setAlert(null);
    try {
      await phoneOutbox.add(w);
    } catch {
      const r = await send(w).catch((): Sent => "retry");
      if (r === "sent") { setSent((s) => ({ ...s, [w.site_id]: { outcome, at: w.at } })); router.refresh(); }
      else setAlert(`Not logged: this browser can't keep outcomes on the phone${r === "retry" ? " and there is no connection" : `, and the server said: ${r.refused}`}. Try again where there is signal.`);
      return;
    }
    setWaiting(await phoneOutbox.all());
    if (canSend(navigator.onLine, location.hostname)) void sync();
  }

  const n = pending.length;
  const done = [...new Set([...Object.keys(logged), ...Object.keys(sent), ...pending.map((w) => w.site_id)])];

  return (
    <>
      <div className={online ? "sync" : "sync banner"} role="status">
        <b className="tab">{n} waiting to send</b>
        <span>{online
          ? (n ? "Sending as soon as DustTrace answers." : "Everything logged on this phone is sent.")
          : "Offline. Outcomes stay on this phone until the connection returns."}</span>
      </div>
      {alert && <div className="banner" role="alert">{alert}</div>}
      {refused.length > 0 && (
        <section className="panel" aria-labelledby="refused-h">
          <div className="ph"><h2 id="refused-h">Not accepted: {refused.length} {refused.length === 1 ? "outcome needs" : "outcomes need"} you</h2></div>
          <div className="pb">
            <ul className="list">
              {refused.map((w) => (
                <li key={w.client_id} className="item">
                  <span className="bar" style={{ background: "var(--dust)" }} />
                  <div>
                    <div className="hd"><b>{w.site_name}</b><span>{outcomeLabel(w.outcome)}, {hhmm(w.at)}{w.photo ? ", with photo" : ""}</span></div>
                    <p>{w.refused} It stays on this phone until you remove it.</p>
                    <div className="decide"><button type="button" className="btn" onClick={() => discard(w)}>Remove from this phone</button></div>
                  </div>
                </li>
              ))}
            </ul>
          </div>
        </section>
      )}
      {shell && <div className="banner">The copy kept on this phone for no signal: site names and places only. Reasons, scores and logged outcomes load with signal.</div>}
      {stops.length === 0 ? (
        <section className="panel empty"><p><b>Nothing needs a visit in this forecast.</b></p>
          <p className="small">No site scores 5 points or more, and no open case asks for a visit.</p></section>
      ) : (
        <>
          <section className="panel">
            <StopMap start={start} stops={stops} boundary={boundary} done={done} />
            <p className="small muted map-key">Numbers follow the list below. Grey: logged today. The line starts from the middle of the ward.</p>
          </section>
          <ol className="list">
            {stops.map((s, i) => (
              <StopCard key={s.site_id} n={i + 1} stop={s} onLog={log}
                waiting={pending.filter((w) => w.site_id === s.site_id)} logged={sent[s.site_id] ?? logged[s.site_id]} />
            ))}
          </ol>
        </>
      )}
    </>
  );
}

function StopCard({ n, stop, waiting, logged, onLog }: {
  n: number; stop: Stop; waiting: Waiting[]; logged?: { outcome: string; at: string };
  onLog: (stop: Stop, outcome: Outcome, note: string, photo: Blob | null) => Promise<void>;
}) {
  const [note, setNote] = useState("");
  const [photo, setPhoto] = useState<{ blob: Blob; url: string } | null>(null);
  const [preparing, setPreparing] = useState(false);
  const [photoError, setPhotoError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const file = useRef<HTMLInputElement>(null);
  const lastTap = useRef(0);

  const clearPhoto = () => {
    setPhoto((p) => { if (p) URL.revokeObjectURL(p.url); return null; });
    if (file.current) file.current.value = "";
  };

  async function pick(e: React.ChangeEvent<HTMLInputElement>) {
    const f = e.target.files?.[0];
    if (!f) return;
    setPreparing(true);
    setPhotoError(null);
    try {
      const blob = await shrink(f);
      setPhoto((p) => { if (p) URL.revokeObjectURL(p.url); return { blob, url: URL.createObjectURL(blob) }; });
    } catch {
      clearPhoto();
      setPhotoError("That photo could not be read. Please take it again.");
    } finally {
      setPreparing(false);
    }
  }

  async function tap(outcome: Outcome) {
    if (Date.now() - lastTap.current < 2000) return;   // a double tap logs once
    lastTap.current = Date.now();
    setBusy(true);
    try {
      await onLog(stop, outcome, note, photo?.blob ?? null);
      setNote("");
      clearPhoto();
    } finally {
      setBusy(false);
    }
  }

  const last = waiting.at(-1);
  return (
    <li id={`stop-${stop.site_id}`} className="panel stop">
      <div className="ph">
        <h2><span className="stop-no tab">{n}</span> {stop.label}</h2>
        {stop.demo && <span className="pill">Demo</span>}
        {stop.detail && <span className="meta">rank {stop.detail.rank} · {stop.detail.score} points</span>}
      </div>
      <div className="pb">
        {stop.detail?.reasons.map((x) => <p key={x} className="small" style={{ margin: "0 0 4px" }}>{x}</p>)}
        {stop.detail && stop.detail.open.length > 0 && <p className="small muted" style={{ margin: "6px 0 0" }}>Open: {stop.detail.open.join(", ")}</p>}
        <p className="small" style={{ margin: "8px 0 12px" }}>
          <a href={`https://www.google.com/maps/dir/?api=1&destination=${stop.lat},${stop.lon}`} target="_blank" rel="noreferrer">Directions</a>
          {" · "}<Link href={`/sites/${stop.site_id}`} prefetch={false}>Site page</Link>
        </p>
        <div className="outcome">
          <div className="photo-row">
            <label className="btn photo-btn">
              {photo ? "Take it again" : "Take a photo"}
              <input ref={file} type="file" accept="image/*" capture="environment" onChange={pick} aria-label={`Photo for stop ${n}`} />
            </label>
            {photo ? (
              <>
                <img src={photo.url} alt={`Photo for stop ${n}`} className="thumb" />
                <button type="button" className="btn" onClick={clearPhoto}>Remove</button>
              </>
            ) : <span className="small muted">{preparing ? "Preparing the photo…" : "Optional: take it before you tap what you found."}</span>}
          </div>
          {photoError && <p className="small" role="alert">{photoError}</p>}
          <textarea value={note} onChange={(e) => setNote(e.target.value)} rows={2} maxLength={1000}
            placeholder="Note (optional): what you saw, what you asked for" aria-label={`Note for stop ${n}`} />
          <div className="outcomes" role="group" aria-label={`What did you find at stop ${n}?`}>
            {(Object.entries(OUTCOMES) as [Outcome, string][]).map(([k, label]) => (
              <button key={k} type="button" className="btn" disabled={busy || preparing} onClick={() => tap(k)}>{label}</button>
            ))}
          </div>
          {last ? (
            <p className="small logged" role="status">Kept on this phone, waiting to send: {outcomeLabel(last.outcome)} at {hhmm(last.at)}{last.photo ? ", with photo" : ""}{waiting.length > 1 ? ` (${waiting.length} outcomes for this site)` : ""}.</p>
          ) : logged ? (
            <p className="small logged" role="status">Logged today at {hhmm(logged.at)}: {outcomeLabel(logged.outcome)}.</p>
          ) : null}
        </div>
      </div>
    </li>
  );
}
