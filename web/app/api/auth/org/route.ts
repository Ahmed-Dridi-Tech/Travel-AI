import { NextRequest, NextResponse } from "next/server";

import { ACCESS_COOKIE, API_URL, ORG_COOKIE, cookieOptions } from "@/lib/session-cookies";

export const dynamic = "force-dynamic";

/** Switches the organization the dashboard works on. Only an organization the user belongs to is accepted. */
export async function POST(request: NextRequest) {
  const token = request.cookies.get(ACCESS_COOKIE)?.value;
  const body = (await request.json().catch(() => null)) as { org_id?: unknown } | null;
  if (!token) return NextResponse.json({ detail: "Not authenticated" }, { status: 401 });
  if (typeof body?.org_id !== "string") return NextResponse.json({ detail: "org_id required" }, { status: 400 });
  let upstream: Response;
  try {
    upstream = await fetch(`${API_URL}/api/v1/auth/me`, { headers: { Authorization: `Bearer ${token}` }, cache: "no-store" });
  } catch {
    return NextResponse.json({ detail: "API unreachable" }, { status: 502 });
  }
  if (!upstream.ok) return NextResponse.json({ detail: "Not authenticated" }, { status: 401 });
  const me = (await upstream.json()) as { memberships: { organization: { id: string } }[] };
  if (!me.memberships.some((m) => m.organization.id === body.org_id)) {
    return NextResponse.json({ detail: "You do not belong to this organization" }, { status: 403 });
  }
  const response = NextResponse.json({ org_id: body.org_id });
  response.cookies.set(ORG_COOKIE, body.org_id, cookieOptions(7 * 24 * 60 * 60));
  return response;
}
