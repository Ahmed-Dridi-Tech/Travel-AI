import { notFound, redirect } from "next/navigation";

import { ExecutionDetailView } from "@/components/workflows/execution-detail";
import { getSession } from "@/lib/auth";

export const dynamic = "force-dynamic";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export default async function ExecutionPage({ params }: { params: { executionId: string } }) {
  const session = await getSession();
  if (!session) redirect(`/auth/login?next=/dashboard/workflows/${params.executionId}`);
  if (!UUID.test(params.executionId)) notFound();
  return <ExecutionDetailView orgId={session.activeOrganization.id} executionId={params.executionId} />;
}
