import { NextRequest, NextResponse } from "next/server";

import { API_URL, detailOf, setSessionCookies } from "@/lib/session-cookies";

export const dynamic = "force-dynamic";

/** Signs in against FastAPI and keeps the tokens in httpOnly cookies: the browser never receives them. */
export async function POST(request: NextRequest) {
  const body = (await request.json().catch(() => null)) as { email?: unknown; password?: unknown } | null;
  if (typeof body?.email !== "string" || typeof body?.password !== "string") {
    return NextResponse.json({ detail: "E-mail et mot de passe requis" }, { status: 400 });
  }
  let upstream: Response;
  try {
    upstream = await fetch(`${API_URL}/api/v1/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email: body.email, password: body.password }),
      cache: "no-store",
    });
  } catch {
    return NextResponse.json({ detail: "API unreachable" }, { status: 502 });
  }
  const data = await upstream.json().catch(() => null);
  if (!upstream.ok) {
    return NextResponse.json({ detail: detailOf(data, "Connexion impossible") }, { status: upstream.status === 422 ? 400 : upstream.status });
  }
  const response = NextResponse.json({
    user: data.user,
    organizations: (data.organization as { organization: object; role: string }[]).map((m) => ({ ...m.organization, role: m.role })),
  });
  setSessionCookies(response, data);
  return response;
}
