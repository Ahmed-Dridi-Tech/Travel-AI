import { NextRequest } from "next/server";

import { forward } from "@/lib/agency-proxy";

export const dynamic = "force-dynamic";

export async function GET(request: NextRequest) {
  return forward(request, "/api/v1/inquiries/pending-count");
}
