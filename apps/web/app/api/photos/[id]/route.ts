import { type NextRequest } from "next/server";
import { servePhoto } from "@/lib/photoRoute";
import { getPhoto } from "@/lib/queries";

// A resident's photo for the officer reviewing it.
export async function GET(request: NextRequest, { params }: { params: Promise<{ id: string }> }) {
  return servePhoto(request, (await params).id, getPhoto, "report");
}
