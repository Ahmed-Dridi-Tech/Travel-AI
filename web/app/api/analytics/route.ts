import { NextRequest } from "next/server";

import { forward } from "@/lib/agency-proxy";

export const dynamic = "force-dynamic";

export async function GET(request: NextRequest) {
  const days = Math.min(Math.max(Number(request.nextUrl.searchParams.get("days")) || 7, 1), 90);
  return forward(request, `/api/v1/analytics?days=${days}`);
}
