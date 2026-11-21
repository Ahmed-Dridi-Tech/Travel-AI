import { NextRequest } from "next/server";

import { forward, unauthorized } from "@/lib/agency-proxy";

export const dynamic = "force-dynamic";

export async function GET(request: NextRequest) {
  const denied = unauthorized(request);
  if (denied) return denied;
  return forward("/api/v1/inquiries/pending-count");
}
