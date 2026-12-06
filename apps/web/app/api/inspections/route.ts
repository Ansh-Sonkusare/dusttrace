import { NextResponse, type NextRequest } from "next/server";
import { checkAuth, refusal } from "@/lib/auth";
import { q } from "@/lib/db";
import { parseOutcome } from "@/lib/officer";
import { cleanJpeg, PHOTO_MAX_BYTES, type Jpeg } from "@/lib/photo";
import { getSite } from "@/lib/queries";

const MAX_BODY = PHOTO_MAX_BYTES + 64 * 1024; // the photo plus a few short fields
const PHOTO_ERROR: Record<string, string> = {
  too_big: "The photo is too large.",
  not_jpeg: "The photo could not be read as a JPEG.",
};

// An officer's outcome from /officer, sent from the phone's outbox when it has a connection, maybe hours after the
// tap. The phone's id makes a resend harmless: the first copy is kept and the answer says so (200, not 201). A
// photo is checked and stripped like a resident's. A site of another ward than the one on screen is accepted: the
// row names the site, so it belongs to the site's own ward. An unknown site, a bad photo or a tap dated outside
// the last 30 days (lib/officer.ts) is refused with a message the phone keeps showing. The outcome links to the site's open case and answers any spot
// check the agent asked for, so D7 won't escalate it; the engine reads outcomes on its next run.
export async function POST(request: NextRequest) {
  const refused = refusal(checkAuth(request.nextUrl.pathname, request.headers.get("authorization"),
    process.env.DUSTTRACE_PASSWORD, process.env.NODE_ENV === "production"));
  if (refused) return refused;
  const refuse = (message: string, status = 400) => NextResponse.json({ message }, { status });
  if (Number(request.headers.get("content-length") ?? 0) > MAX_BODY) return refuse(PHOTO_ERROR.too_big, 413);
  const form = await request.formData().catch(() => null);
  if (!form) return refuse("The outcome could not be read.");
  const parsed = parseOutcome(form);
  if (!parsed.ok) return refuse(parsed.error);
  const o = parsed.value;
  if (!(await getSite(o.site_id))) return refuse("This site is not in DustTrace any more.", 404);

  const file = form.get("photo");
  let photo: Jpeg | null = null;
  if (file instanceof File && file.size > 0) {
    const checked = cleanJpeg(new Uint8Array(await file.arrayBuffer()));
    if (!checked.ok) return refuse(PHOTO_ERROR[checked.error] ?? PHOTO_ERROR.not_jpeg);
    photo = checked.value;
  }

  const [row] = await q<{ id: string }>(
    `with i as (insert into inspections (site_id, case_id, outcome, note, officer, at, client_id)
                values ($1, (select id from cases where site_id=$1 and closed_at is null), $2, nullif($3, ''), 'ward officer', $4, $5)
                on conflict (client_id) do nothing returning id),
          p as (insert into inspection_photos (inspection_id, jpeg, width, height)
                select id, $6, $7, $8 from i where $6::bytea is not null)
     select id from i`,
    [o.site_id, o.outcome, o.note, o.at, o.client_id,
     photo ? Buffer.from(photo.bytes) : null, photo?.width ?? null, photo?.height ?? null]);
  if (!row) return NextResponse.json({ duplicate: true }, { status: 200 });

  await q(
    `update case_actions set status='answered' where status='requested' and action='REQUEST_SPOT_CHECK'
        and case_id = (select id from cases where site_id=$1 and closed_at is null)`,
    [o.site_id],
  );
  return NextResponse.json({ id: Number(row.id), photo: photo !== null }, { status: 201 });
}
