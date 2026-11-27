// Server-side only (route handlers, middleware, server components). The tokens live in httpOnly cookies, so no script on
// the page can read them; the browser only talks to this app's own /api/* routes, which talk to FastAPI.
import type { NextResponse } from "next/server";

export const ACCESS_COOKIE = "rihla_access";
export const REFRESH_COOKIE = "rihla_refresh";
export const ORG_COOKIE = "rihla_org"; // the organization the user is working in (when they belong to several)
/** Not httpOnly and not a secret: it only tells the page whether to poll for the pending-approvals badge. */
export const SIGNED_IN_COOKIE = "rihla_signed_in";

export const API_URL = process.env.API_URL || process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

const WEEK_SECONDS = 7 * 24 * 60 * 60;
const DEFAULT_ACCESS_SECONDS = 60 * 60;

export function cookieOptions(maxAge: number, httpOnly = true) {
  return { httpOnly, sameSite: "lax" as const, secure: process.env.NODE_ENV === "production", path: "/", maxAge };
}

/** `exp` (seconds since 1970) of a JWT, read without verifying it (FastAPI is the one that verifies). */
export function jwtExpiry(token: string): number | null {
  try {
    const payload = token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
    const exp = JSON.parse(atob(payload.padEnd(Math.ceil(payload.length / 4) * 4, "="))).exp;
    return typeof exp === "number" ? exp : null;
  } catch {
    return null;
  }
}

/** True when the token is missing the expiry, past it, or within `marginSeconds` of it. */
export function expiresSoon(token: string, marginSeconds = 15): boolean {
  const exp = jwtExpiry(token);
  return exp === null || exp - marginSeconds <= Date.now() / 1000;
}

export function setAccessCookie(response: NextResponse, accessToken: string) {
  const exp = jwtExpiry(accessToken);
  const maxAge = exp ? Math.max(exp - Math.floor(Date.now() / 1000), 1) : DEFAULT_ACCESS_SECONDS;
  response.cookies.set(ACCESS_COOKIE, accessToken, cookieOptions(maxAge));
}

export function setSessionCookies(response: NextResponse, tokens: { access_token: string; refresh_token?: string }) {
  setAccessCookie(response, tokens.access_token);
  if (tokens.refresh_token) response.cookies.set(REFRESH_COOKIE, tokens.refresh_token, cookieOptions(WEEK_SECONDS));
  response.cookies.set(SIGNED_IN_COOKIE, "1", cookieOptions(WEEK_SECONDS, false));
}

export function clearSessionCookies(response: NextResponse) {
  for (const name of [ACCESS_COOKIE, REFRESH_COOKIE, ORG_COOKIE, SIGNED_IN_COOKIE]) {
    response.cookies.set(name, "", { path: "/", maxAge: 0 });
  }
}

/** The next URL after signing in: only a path on this site (never "//evil.example" or "https://..."). */
export function safeNext(value: string | string[] | undefined | null, fallback = "/"): string {
  const raw = Array.isArray(value) ? value[0] : value;
  return raw && raw.startsWith("/") && !raw.startsWith("//") && !raw.includes("\\") ? raw : fallback;
}

/** What an upstream error body says, as a short message (FastAPI's validation errors are lists: they get a generic text). */
export function detailOf(body: unknown, fallback: string): string {
  const detail = (body as { detail?: unknown } | null)?.detail;
  return typeof detail === "string" ? detail : fallback;
}
