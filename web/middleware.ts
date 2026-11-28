import { NextRequest, NextResponse } from "next/server";

import {
  ACCESS_COOKIE,
  API_URL,
  REFRESH_COOKIE,
  clearSessionCookies,
  expiresSoon,
  setAccessCookie,
} from "@/lib/session-cookies";

// Protects the dashboard and the routes behind it. The chat ("/") stays open: without a login it is the demo organization.
export const config = { matcher: ["/dashboard/:path*", "/api/analytics", "/api/inquiries/:path*", "/api/org/:path*", "/api/events/:path*"] };

/** The Cookie header with one cookie set to a new value (the forwarded request must see the renewed access token). */
function withCookie(header: string | null, name: string, value: string): string {
  const others = (header ?? "").split("; ").filter((c) => c && !c.startsWith(`${name}=`));
  return [...others, `${name}=${value}`].join("; ");
}

export async function middleware(request: NextRequest) {
  const access = request.cookies.get(ACCESS_COOKIE)?.value;
  if (access && !expiresSoon(access)) return NextResponse.next();

  // The access token is missing or about to expire: renew it with the refresh token.
  const refresh = request.cookies.get(REFRESH_COOKIE)?.value;
  if (refresh) {
    try {
      const upstream = await fetch(`${API_URL}/api/v1/auth/refresh`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: refresh }),
        cache: "no-store",
      });
      if (upstream.ok) {
        const { access_token } = (await upstream.json()) as { access_token: string };
        const headers = new Headers(request.headers);
        headers.set("cookie", withCookie(request.headers.get("cookie"), ACCESS_COOKIE, access_token));
        const response = NextResponse.next({ request: { headers } });
        setAccessCookie(response, access_token);
        return response;
      }
    } catch {
      /* API unreachable: fall through to "not signed in" */
    }
  }

  const { pathname, search } = request.nextUrl;
  if (pathname.startsWith("/api/")) {
    const response = NextResponse.json({ detail: "Not authenticated" }, { status: 401 });
    clearSessionCookies(response);
    return response;
  }
  const login = request.nextUrl.clone();
  login.pathname = "/auth/login";
  login.search = "";
  login.searchParams.set("next", pathname + search);
  const response = NextResponse.redirect(login);
  clearSessionCookies(response);
  return response;
}
