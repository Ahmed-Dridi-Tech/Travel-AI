import { redirect } from "next/navigation";

import { AgentDetail } from "@/components/agents/agent-detail";
import { getSession } from "@/lib/auth";

export const dynamic = "force-dynamic";

export default async function AgentPage({ params }: { params: { agentId: string } }) {
  const session = await getSession();
  if (!session) redirect(`/auth/login?next=/dashboard/agents/${encodeURIComponent(params.agentId)}`);
  return <AgentDetail orgId={session.activeOrganization.id} agentId={params.agentId} role={session.activeOrganization.role} />;
}
