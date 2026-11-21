import { NextRequest } from "next/server";

import { forward, unauthorized } from "@/lib/agency-proxy";

export const dynamic = "force-dynamic";

const STATUSES = new Set(["pending", "pending_approval", "approved", "rejected", "handled", "closed"]);

export async function GET(request: NextRequest) {
  const denied = unauthorized(request);
  if (denied) return denied;
  const status = request.nextUrl.searchParams.get("status");
  const limit = Math.min(Math.max(Number(request.nextUrl.searchParams.get("limit")) || 20, 1), 100);
  const query = new URLSearchParams({ limit: String(limit) });
  if (status && STATUSES.has(status)) query.set("status", status);
  return forward(`/api/v1/inquiries?${query}`);
}
