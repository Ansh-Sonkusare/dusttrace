import { type NextRequest } from "next/server";
import { consoleRefusal } from "@/lib/auth";
import { getCaseFile } from "@/lib/queries";

// The case file (PRD F12) as a JSON download: the same file as `dusttrace case-file <id>`.
export async function GET(request: NextRequest, { params }: { params: Promise<{ id: string }> }) {
  const refused = consoleRefusal(request);
  if (refused) return refused;
  const { id } = await params;
  const doc = /^\d{1,15}$/.test(id) ? await getCaseFile(Number(id)) : null;
  if (!doc) return new Response("No such case", { status: 404 });
  return new Response(JSON.stringify(doc, null, 2), {
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "private, no-store",
               "Content-Disposition": `attachment; filename="${doc.case_id}.json"` },
  });
}
