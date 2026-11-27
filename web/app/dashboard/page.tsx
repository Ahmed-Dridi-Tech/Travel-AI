import { redirect } from "next/navigation";

import { DashboardView } from "@/components/dashboard/dashboard-view";
import { getSession } from "@/lib/auth";

export const dynamic = "force-dynamic"; // depends on the visitor's cookies

export default async function DashboardPage() {
  const session = await getSession();
  if (!session) redirect("/auth/login?next=/dashboard"); // middleware already sends visitors without a session; this covers a revoked one
  return (
    <DashboardView
      organization={session.activeOrganization}
      organizations={session.organizations}
      userName={session.user.full_name || session.user.email}
    />
  );
}
