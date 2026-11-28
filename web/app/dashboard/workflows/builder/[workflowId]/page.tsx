import { notFound, redirect } from "next/navigation";

import { WorkflowBuilder } from "@/components/workflows/builder/workflow-builder";
import { getSession } from "@/lib/auth";

export const dynamic = "force-dynamic";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

// /dashboard/workflows/builder/<workflow id>, or /dashboard/workflows/builder/new. (Not /dashboard/workflows/<id>/builder: that folder
// already holds the execution page under a different parameter name, which Next.js does not allow.)
export default async function WorkflowBuilderPage({ params }: { params: { workflowId: string } }) {
  const session = await getSession();
  if (!session) redirect(`/auth/login?next=/dashboard/workflows/builder/${params.workflowId}`);
  if (params.workflowId !== "new" && !UUID.test(params.workflowId)) notFound();
  return <WorkflowBuilder orgId={session.activeOrganization.id} role={session.activeOrganization.role} workflowId={params.workflowId} />;
}
