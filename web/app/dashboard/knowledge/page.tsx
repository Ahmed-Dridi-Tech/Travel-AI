import { redirect } from "next/navigation";

import { KnowledgeManager } from "@/components/agents/knowledge-manager";
import { getSession } from "@/lib/auth";

export const dynamic = "force-dynamic";

export default async function KnowledgePage() {
  const session = await getSession();
  if (!session) redirect("/auth/login?next=/dashboard/knowledge");
  return <KnowledgeManager orgId={session.activeOrganization.id} role={session.activeOrganization.role} />;
}
