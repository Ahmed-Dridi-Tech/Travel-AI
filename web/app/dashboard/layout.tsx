import { DashboardTabs } from "@/components/agents/dashboard-tabs";
import { LimitToast } from "@/components/billing/limit-toast";
import { getSession } from "@/lib/auth";
import { atLeast } from "@/lib/roles";

export const dynamic = "force-dynamic";

export default async function DashboardLayout({ children }: { children: React.ReactNode }) {
  const session = await getSession();
  const org = session?.activeOrganization;
  return (
    <div className="flex h-full flex-col">
      <DashboardTabs orgId={org && atLeast(org.role, "operator") ? org.id : null} />
      <div className="min-h-0 flex-1">{children}</div>
      <LimitToast />
    </div>
  );
}
