import { redirect } from "next/navigation";

import { VersionForm } from "@/components/agents/version-form";
import { getSession } from "@/lib/auth";
import { atLeast } from "@/lib/roles";

export const dynamic = "force-dynamic";

export default async function NewVersionPage({ params }: { params: { agentId: string } }) {
  const session = await getSession();
  if (!session) redirect(`/auth/login?next=/dashboard/agents/${encodeURIComponent(params.agentId)}/versions/new`);
  const { id, role } = session.activeOrganization;
  if (!atLeast(role, "operator")) redirect(`/dashboard/agents/${encodeURIComponent(params.agentId)}`); // viewers read only
  return <VersionForm orgId={id} agentId={params.agentId} />;
}
