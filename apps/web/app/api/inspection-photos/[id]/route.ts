import { type NextRequest } from "next/server";
import { servePhoto } from "@/lib/photoRoute";
import { getInspectionPhoto } from "@/lib/queries";

// The photo an officer took at an inspection: evidence, shown on the site's page in the console.
export async function GET(request: NextRequest, { params }: { params: Promise<{ id: string }> }) {
  return servePhoto(request, (await params).id, getInspectionPhoto, "inspection");
}
