import { NextRequest } from "next/server";

import { forward, unauthorized } from "@/lib/agency-proxy";

export const dynamic = "force-dynamic";

export async function GET(request: NextRequest) {
  const denied = unauthorized(request);
  if (denied) return denied;
  const days = Math.min(Math.max(Number(request.nextUrl.searchParams.get("days")) || 7, 1), 90);
  return forward(`/api/v1/analytics?days=${days}`);
}
