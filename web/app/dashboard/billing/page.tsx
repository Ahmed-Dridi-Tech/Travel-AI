import { redirect } from "next/navigation";

import { BillingView } from "@/components/billing/billing-view";
import { getSession } from "@/lib/auth";

export const dynamic = "force-dynamic";

export default async function BillingPage() {
  const session = await getSession();
  if (!session) redirect("/auth/login?next=/dashboard/billing");
  const org = session.activeOrganization;
  return <BillingView orgId={org.id} orgName={org.name} role={org.role} />;
}
