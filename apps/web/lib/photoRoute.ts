import type { NextRequest } from "next/server";
import { consoleRefusal } from "./auth";

// A stored photo (a resident's report or an officer's inspection). Photos may show people, so they sit behind the
// console password (checked by proxy.ts and again here) and are never kept by a shared cache.
export async function servePhoto(request: NextRequest, id: string, load: (id: string) => Promise<Buffer | null>, name: string): Promise<Response> {
  const refused = consoleRefusal(request);
  if (refused) return refused;
  const jpeg = /^\d{1,15}$/.test(id) ? await load(id) : null;
  if (!jpeg) return new Response("No photo", { status: 404 });
  return new Response(new Uint8Array(jpeg), {
    headers: { "Content-Type": "image/jpeg", "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
               "Content-Disposition": `inline; filename="${name}-${id}.jpg"` },
  });
}
