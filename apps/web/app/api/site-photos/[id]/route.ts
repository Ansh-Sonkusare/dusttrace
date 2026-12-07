import { type NextRequest } from "next/server";
import { consoleRefusal } from "@/lib/auth";
import { getSitePhoto } from "@/lib/queries";

// The photo a site sent in reply to a photo request (F12), by the request's id. Behind the console password like
// residents' photos, and never cached by a shared cache.
export async function GET(request: NextRequest, { params }: { params: Promise<{ id: string }> }) {
  const refused = consoleRefusal(request);
  if (refused) return refused;
  const { id } = await params;
  const jpeg = /^\d{1,15}$/.test(id) ? await getSitePhoto(id) : null;
  if (!jpeg) return new Response("No photo", { status: 404 });
  return new Response(new Uint8Array(jpeg), {
    headers: { "Content-Type": "image/jpeg", "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
               "Content-Disposition": `inline; filename="site-photo-${id}.jpg"` },
  });
}
