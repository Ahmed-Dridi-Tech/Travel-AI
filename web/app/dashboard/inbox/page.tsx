import { redirect } from "next/navigation";

import { InboxView } from "@/components/inbox/inbox-view";
import { getSession } from "@/lib/auth";

export const dynamic = "force-dynamic";

export default async function InboxPage() {
  const session = await getSession();
  if (!session) redirect("/auth/login?next=/dashboard/inbox");
  return <InboxView orgId={session.activeOrganization.id} role={session.activeOrganization.role} />;
}
