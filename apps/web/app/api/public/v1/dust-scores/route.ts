import type { NextRequest } from "next/server";
import { NextResponse } from "next/server";
import { getLatestRun, getScoredSites } from "@/lib/queries";
import { publicScores } from "@/lib/publicApi";
import { guard, ok } from "@/lib/publicGuard";

export const dynamic = "force-dynamic";

/** Each active site's Dust Score (0-100), band and position from the latest run. */
export async function GET(request: NextRequest) {
  const limited = await guard(request);
  if (limited) return limited;
  const run = await getLatestRun();
  if (!run) return NextResponse.json({ error: "No forecast yet." }, { status: 404 });
  return ok({ run_id: run.id, issued_at: run.issued_at, sites: publicScores(await getScoredSites(run.id)) });
}
