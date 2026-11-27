import { NextRequest, NextResponse } from "next/server";

import { API_URL, detailOf, setSessionCookies } from "@/lib/session-cookies";

export const dynamic = "force-dynamic";

/** Creates the account and its organization, then keeps the tokens in httpOnly cookies. */
export async function POST(request: NextRequest) {
  const body = (await request.json().catch(() => null)) as Record<string, unknown> | null;
  if (!body || typeof body.email !== "string" || typeof body.password !== "string" || typeof body.org_name !== "string") {
    return NextResponse.json({ detail: "Champs requis manquants" }, { status: 400 });
  }
  let upstream: Response;
  try {
    upstream = await fetch(`${API_URL}/api/v1/auth/register`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        email: body.email,
        password: body.password,
        full_name: typeof body.full_name === "string" ? body.full_name : null,
        org_name: body.org_name,
        industry: typeof body.industry === "string" ? body.industry : "travel",
      }),
      cache: "no-store",
    });
  } catch {
    return NextResponse.json({ detail: "API unreachable" }, { status: 502 });
  }
  const data = await upstream.json().catch(() => null);
  if (!upstream.ok) {
    // 422 = a rule of the form (e-mail shape, password length...): one friendly message, the form checks the details itself
    const detail = upstream.status === 422 ? "Vérifiez les champs : e-mail valide, mot de passe de 8 caractères minimum." : detailOf(data, "Inscription impossible");
    return NextResponse.json({ detail }, { status: upstream.status === 422 ? 400 : upstream.status });
  }
  const response = NextResponse.json(
    { user: data.user, organizations: [{ ...data.organization, role: "owner" }] },
    { status: 201 },
  );
  setSessionCookies(response, data);
  return response;
}
