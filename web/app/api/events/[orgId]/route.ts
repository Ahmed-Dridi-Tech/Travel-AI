import { NextRequest, NextResponse } from "next/server";

import { ACCESS_COOKIE, API_URL } from "@/lib/session-cookies";

export const dynamic = "force-dynamic";
export const runtime = "nodejs"; // a stream that stays open: not the edge runtime
export const maxDuration = 300; // seconds a host (Vercel) lets the stream live; the browser reconnects by itself when it is cut

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

// The live inbox feed. A browser EventSource cannot send an Authorization header, and the session is in an httpOnly cookie that no script
// can read, so the browser opens THIS route (same origin, cookie sent) and the server opens the FastAPI stream with the Bearer token. The
// token never reaches the page and never appears in a URL. FastAPI decides who may listen (a member of that organization, operator or more).
export async function GET(request: NextRequest, { params }: { params: { orgId: string } }) {
  if (!UUID.test(params.orgId)) return NextResponse.json({ detail: "Not found" }, { status: 404 });
  const token = request.cookies.get(ACCESS_COOKIE)?.value;
  if (!token) return NextResponse.json({ detail: "Not authenticated" }, { status: 401 });
  let upstream: Response;
  try {
    upstream = await fetch(`${API_URL}/api/v1/organizations/${params.orgId}/events/stream`, {
      headers: { Authorization: `Bearer ${token}`, Accept: "text/event-stream" },
      cache: "no-store",
      signal: request.signal, // the browser left: close the upstream stream too
    });
  } catch {
    return NextResponse.json({ detail: "API unreachable" }, { status: 502 });
  }
  if (!upstream.ok || !upstream.body) return NextResponse.json({ detail: "Stream refused" }, { status: upstream.status === 200 ? 502 : upstream.status });
  return new Response(upstream.body, {
    status: 200,
    headers: { "Content-Type": "text/event-stream", "Cache-Control": "no-cache, no-transform", Connection: "keep-alive", "X-Accel-Buffering": "no" },
  });
}
