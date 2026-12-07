import { type NextRequest } from "next/server";
import { servePhoto } from "@/lib/photoRoute";
import { getSitePhoto } from "@/lib/queries";

// The photo a site sent in reply to a photo request (F12), by the request's id.
export async function GET(request: NextRequest, { params }: { params: Promise<{ id: string }> }) {
  return servePhoto(request, (await params).id, getSitePhoto, "site-photo");
}
