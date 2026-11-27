import { NextRequest, NextResponse } from "next/server";

import { ACCESS_COOKIE, API_URL, ORG_COOKIE } from "@/lib/session-cookies";

// Server-side only. The browser holds no token it can read: the session is in httpOnly cookies, and these routes turn it into
// the `Authorization` header FastAPI expects. middleware.ts has already renewed an expired access token.

/** Calls the FastAPI agency endpoints as the signed-in user and relays the status and JSON body. */
export async function forward(
  request: NextRequest,
  path: string,
  init: { method?: string; body?: unknown } = {},
): Promise<NextResponse> {
  const token = request.cookies.get(ACCESS_COOKIE)?.value;
  if (!token) return NextResponse.json({ detail: "Not authenticated" }, { status: 401 });
  const organization = request.cookies.get(ORG_COOKIE)?.value;
  try {
    const res = await fetch(`${API_URL}${path}`, {
      method: init.method ?? "GET",
      headers: {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
        ...(organization ? { "X-Org-Id": organization } : {}),
      },
      body: init.body === undefined ? undefined : JSON.stringify(init.body),
      cache: "no-store",
    });
    const payload = await res.json().catch(() => ({ detail: "Invalid response" }));
    return NextResponse.json(payload, { status: res.status });
  } catch {
    return NextResponse.json({ detail: "API unreachable" }, { status: 502 });
  }
}
