"use server";

import { revalidatePath } from "next/cache";
import { canAnswerPhoto, parsePhotoReply } from "./cases";
import { q } from "./db";
import { cleanJpeg, type Jpeg } from "./photo";
import { parseMark } from "./photoLabel";
import { parseSiteDone, planSecret, verifySite } from "./plan";
import { getReportedPlaces } from "./queries";
import { parseReview, REPORT_ERROR } from "./report";
import { candidateSite, parseCandidateVerdict, placeSite } from "./sites";

// An officer approves or declines an action the policy engine proposed (route L1 or L2).
// Only proposed actions can be decided; everything else the engine set stays as it is.
export async function decideAction(form: FormData): Promise<void> {
  const id = Number(form.get("id"));
  const verdict = String(form.get("verdict"));
  if (!Number.isInteger(id) || !["approved", "declined"].includes(verdict)) return;
  await q(
    `update case_actions set status=$2, decided_by='ward officer', decided_at=now()
      where id=$1 and status='proposed' and route in ('L1', 'L2')`,
    [id, verdict],
  );
  revalidatePath("/cases");
}

// An officer records a site's reply to a photo request (D1): received, with the photo itself (shrunk in the browser
// and stripped here, as residents' photos are) and what it shows, or not received. Nothing is assumed: a received
// reply needs the photo, and not received escalates under D7 on the next run. A request is answered once, while it
// still waits (the engine expires it at the first run after its deadline). Returns an error to show, or null.
export async function answerPhotoRequest(form: FormData): Promise<string | null> {
  const parsed = parsePhotoReply(form);
  if (!parsed.ok) return parsed.error;
  const { id, reply } = parsed.value;
  const [request] = await q<{ action: string; phase: string; status: string; replied: boolean }>(
    `select a.action, a.phase, a.status, exists (select 1 from evidence_replies r where r.action_id = a.id) as replied
       from case_actions a where a.id = $1`, [id]);
  const refused = canAnswerPhoto(request);
  if (refused) return refused;
  let photo: Jpeg | null = null;
  if (reply !== "not_received") {
    const file = form.get("photo");
    if (!(file instanceof File) || file.size === 0) return "Attach the photo the site sent.";
    const checked = cleanJpeg(new Uint8Array(await file.arrayBuffer()));
    if (!checked.ok) return REPORT_ERROR[checked.error];
    photo = checked.value;
  }
  const rows = await q<{ action_id: string }>(
    `with a as (update case_actions a set status = case when $2 then 'answered' else a.status end
                 where a.id = $1 and a.action = 'REQUEST_SITE_PHOTO' and a.phase = 'final' and a.status = 'requested'
                   and not exists (select 1 from evidence_replies r where r.action_id = a.id) returning a.id)
     insert into evidence_replies (action_id, received, finding, jpeg, width, height, answered_by)
     select id, $2, $3, $4, $5, $6, 'ward officer' from a returning action_id`,
    [id, photo !== null, photo ? reply : null, photo ? Buffer.from(photo.bytes) : null, photo?.width ?? null, photo?.height ?? null]);
  if (!rows.length) return "This request was already answered, or it has expired.";
  revalidatePath("/cases");
  return null;
}

// A site manager accepts today's plan from their signed link. The token is checked again here.
export async function acceptPlan(form: FormData): Promise<void> {
  const siteId = String(form.get("site_id") ?? "");
  const token = String(form.get("t") ?? "");
  const secret = planSecret();
  if (!secret || !verifySite(siteId, token, secret)) return;
  await q(
    `insert into plan_acceptances (site_id, run_id, avoid_hours, accepted_by)
     select $1, r.id, (select count(*) from safe_windows w where w.run_id = r.id and w.site_id = $1 and w.status = 'avoid'
                                and w.ts <= r.issued_at + interval '24 hours'),
            'site manager'
       from latest_run r join sites s on s.ward_id = r.ward_id and s.id = $1`,
    [siteId],
  );
  revalidatePath(`/plan/${siteId}`);
}

// The site manager marks something the agent asked of the site as done (issue #101). Same signed link as the plan;
// only an action of this site's open case routed to the site, and only once.
export async function markSiteDone(form: FormData): Promise<void> {
  const parsed = parseSiteDone(form);
  if (!parsed.ok) return;
  const { siteId, token, actionId } = parsed.value;
  const secret = planSecret();
  if (!secret || !verifySite(siteId, token, secret)) return;
  await q(
    `insert into site_action_done (action_id)
     select a.id from case_actions a join cases c on c.id = a.case_id
      where a.id = $1 and c.site_id = $2 and c.closed_at is null and a.route = 'site' and a.phase = 'final'
     on conflict (action_id) do nothing`,
    [actionId, siteId],
  );
  revalidatePath(`/plan/${siteId}`);
  revalidatePath("/cases");
}

// An officer confirms or rejects a satellite candidate (F2). A confirmed one becomes a real site
// (not demo) whose monitor feed isn't connected; the next engine run plans its Safe-Work Windows.
export async function decideCandidate(form: FormData): Promise<void> {
  const parsed = parseCandidateVerdict(form);
  if (!parsed.ok) return;
  const { id, verdict } = parsed.value;
  const rows = await q<{ id: number; ward_id: string; lat: number; lon: number; area_m2: number }>(
    "select id, ward_id, lat, lon, area_m2 from site_candidates where id=$1 and status='unverified' and site_id is null", [id]);
  const c = rows[0];
  if (!c) return;
  if (verdict === "confirmed") {
    const s = candidateSite(c);
    await q(
      `insert into sites (id, name, activity, lat, lon, ward_id, area_m2, sensor_status, demo, source)
       values ($1, $2, $3, $4, $5, $6, $7, 'not_connected', false, 'satellite') on conflict (id) do nothing`,
      [s.id, s.name, s.activity, s.lat, s.lon, c.ward_id, s.area_m2],
    );
    await q("update site_candidates set status='confirmed', site_id=$2 where id=$1", [id, s.id]);
  } else {
    await q("update site_candidates set status='rejected' where id=$1", [id]);
  }
  revalidatePath("/inspect");
  revalidatePath("/sites");
}

// An officer verifies or rejects a resident's report. On the next run a verified report counts toward its
// site's Dust Score, and a rejected one stops counting toward the inspection priority. The officer may also
// mark the photo model's label right or wrong.
export async function reviewReport(form: FormData): Promise<void> {
  const parsed = parseReview(form);
  const mark = parseMark(form);
  if (!parsed.ok || !mark.ok) return;
  await q("update citizen_reports set status=$2, reviewed_at=now() where id=$1 and status='new'", [parsed.value.id, parsed.value.verdict]);
  if (mark.value) await saveMark(mark.value);
  revalidatePath("/resident-reports");
  revalidatePath("/inspect");
}

// A mark on a label from a report already checked (the model may have labelled it after the check).
export async function markLabel(form: FormData): Promise<void> {
  const mark = parseMark(form);
  if (!mark.ok || !mark.value) return;
  await saveMark(mark.value);
  revalidatePath("/resident-reports");
}

// One mark per photo, the first stands. It keeps the label, model and confidence the officer judged, and only
// if that is still the label the officer was shown.
async function saveMark(m: { id: number; label: string; correct: boolean }): Promise<void> {
  await q(
    `insert into photo_label_marks (report_id, label, label_model, label_confidence, correct)
     select report_id, label, label_model, label_confidence, $3 from report_photos where report_id=$1 and label=$2
     on conflict (report_id) do nothing`,
    [m.id, m.label, m.correct],
  );
}

// An officer confirms a place residents reported (F2) into a real site, as with a satellite candidate, or
// rejects it. The page posts one of the place's reports; the place is grouped again from the reports as they
// stand, so one that arrived after the page loaded goes with it. Confirming moves its reports to the new site;
// rejecting rejects only the reports nobody has checked yet.
export async function decidePlace(form: FormData): Promise<void> {
  const parsed = parseCandidateVerdict(form);
  if (!parsed.ok) return;
  const { id, verdict } = parsed.value;
  const [r] = await q<{ ward_id: string }>("select ward_id from citizen_reports where id=$1 and site_id is null", [id]);
  const place = r && (await getReportedPlaces(r.ward_id)).find((p) => p.ids.includes(id));
  if (!place) return;
  if (verdict === "confirmed") {
    const [near] = await q<{ name: string }>(
      `select name from receptors where source='osm' and kind in ('school', 'hospital')
          and st_dwithin(geom, st_setsrid(st_makepoint($2, $1), 4326)::geography, 500)
        order by geom <-> st_setsrid(st_makepoint($2, $1), 4326)::geography limit 1`, [place.lat, place.lon]);
    const s = placeSite(place, near?.name ?? null);
    await q(
      `insert into sites (id, name, activity, lat, lon, ward_id, sensor_status, demo, source)
       values ($1, $2, $3, $4, $5, $6, 'not_connected', false, 'citizen') on conflict (id) do nothing`,
      [s.id, s.name, s.activity, s.lat, s.lon, r.ward_id],
    );
    await q("update citizen_reports set site_id=$2 where id = any($1) and site_id is null", [place.ids, s.id]);
  } else {
    await q("update citizen_reports set status='rejected', reviewed_at=now() where id = any($1) and site_id is null and status='new'",
      [place.ids]);
  }
  revalidatePath("/inspect");
  revalidatePath("/sites");
  revalidatePath("/resident-reports");
}
