import { redirect } from "next/navigation";

import { WorkflowsView } from "@/components/workflows/workflows-view";
import { getSession } from "@/lib/auth";

export const dynamic = "force-dynamic";

export default async function WorkflowsPage() {
  const session = await getSession();
  if (!session) redirect("/auth/login?next=/dashboard/workflows");
  return <WorkflowsView orgId={session.activeOrganization.id} role={session.activeOrganization.role} />;
}
