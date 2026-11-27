import { redirect } from "next/navigation";

import { AgentsList } from "@/components/agents/agents-list";
import { getSession } from "@/lib/auth";

export const dynamic = "force-dynamic";

export default async function AgentsPage() {
  const session = await getSession();
  if (!session) redirect("/auth/login?next=/dashboard/agents");
  return <AgentsList orgId={session.activeOrganization.id} role={session.activeOrganization.role} />;
}
