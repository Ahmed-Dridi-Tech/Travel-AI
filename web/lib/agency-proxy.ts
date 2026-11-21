import { timingSafeEqual } from "crypto";
import { NextRequest, NextResponse } from "next/server";

// Server-side only. The dashboard password and the API key never reach the browser bundle:
// the browser talks to these routes, these routes talk to FastAPI with the key.
const API_URL = process.env.API_URL || process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function passwordMatches(given: string, expected: string): boolean {
  const a = Buffer.from(given);
  const b = Buffer.from(expected);
  return a.length === b.length && timingSafeEqual(a, b);
}

/** A 401 response when the dashboard password is missing or wrong (also when none is configured: fails closed). */
export function unauthorized(request: NextRequest): NextResponse | null {
  const expected = process.env.DASHBOARD_PASSWORD ?? "";
  const given = request.headers.get("x-dashboard-password") ?? "";
  if (!expected || !passwordMatches(given, expected)) {
    return NextResponse.json({ detail: "Unauthorized" }, { status: 401 });
  }
  return null;
}

/** Calls the FastAPI agency endpoints with the server-side key and relays the status and JSON body. */
export async function forward(path: string, init: { method?: string; body?: unknown } = {}): Promise<NextResponse> {
  try {
    const res = await fetch(`${API_URL}${path}`, {
      method: init.method ?? "GET",
      headers: { "X-API-Key": process.env.ANALYTICS_API_KEY ?? "", "Content-Type": "application/json" },
      body: init.body === undefined ? undefined : JSON.stringify(init.body),
      cache: "no-store",
    });
    const payload = await res.json().catch(() => ({ detail: "Invalid response" }));
    return NextResponse.json(payload, { status: res.status === 401 ? 502 : res.status }); // a bad server key is our fault, not the user's
  } catch {
    return NextResponse.json({ detail: "API unreachable" }, { status: 502 });
  }
}
