import { NextResponse } from "next/server";

import { clearSessionCookies } from "@/lib/session-cookies";

export const dynamic = "force-dynamic";

/** Forgets the session on this browser (the API's logout is stateless for now, so there is nothing to call). */
export async function POST() {
  const response = NextResponse.json({ detail: "Logged out" });
  clearSessionCookies(response);
  return response;
}
