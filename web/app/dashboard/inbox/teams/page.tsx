import { redirect } from "next/navigation";

import { TeamsManager } from "@/components/inbox/teams-manager";
import { getSession } from "@/lib/auth";

export const dynamic = "force-dynamic";

export default async function TeamsPage() {
  const session = await getSession();
  if (!session) redirect("/auth/login?next=/dashboard/inbox/teams");
  return <TeamsManager orgId={session.activeOrganization.id} role={session.activeOrganization.role} />;
}
