// Server components only (it reads the request's cookies). The client-side sign-out is in lib/auth-client.ts.
import { cookies } from "next/headers";

import { ACCESS_COOKIE, API_URL, ORG_COOKIE } from "@/lib/session-cookies";

export interface SessionOrganization {
  id: string;
  name: string;
  slug: string;
  industry: string;
  role: string;
}

export interface Session {
  user: { id: string; email: string; full_name: string | null };
  organizations: SessionOrganization[];
  /** The organization the dashboard works on: the one chosen with the switcher, else the first. */
  activeOrganization: SessionOrganization;
}

/** The signed-in user, from the access cookie and GET /api/v1/auth/me. Null when there is no valid session.
 *  (An expired access token is renewed by middleware.ts before a protected page gets here.) */
export async function getSession(): Promise<Session | null> {
  const store = cookies();
  const token = store.get(ACCESS_COOKIE)?.value;
  if (!token) return null;
  let response: Response;
  try {
    response = await fetch(`${API_URL}/api/v1/auth/me`, { headers: { Authorization: `Bearer ${token}` }, cache: "no-store" });
  } catch {
    return null; // API unreachable: treated as signed out rather than showing a broken page
  }
  if (!response.ok) return null;
  const me = (await response.json()) as {
    user: Session["user"];
    memberships: { role: string; organization: Omit<SessionOrganization, "role"> }[];
  };
  const organizations = me.memberships.map((m) => ({ ...m.organization, role: m.role }));
  if (organizations.length === 0) return null;
  const chosen = store.get(ORG_COOKIE)?.value;
  const activeOrganization = organizations.find((o) => o.id === chosen) ?? organizations[0];
  return { user: me.user, organizations, activeOrganization };
}
