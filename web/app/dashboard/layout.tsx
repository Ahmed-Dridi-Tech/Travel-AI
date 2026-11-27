import { DashboardTabs } from "@/components/agents/dashboard-tabs";

export default function DashboardLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex h-full flex-col">
      <DashboardTabs />
      <div className="min-h-0 flex-1">{children}</div>
    </div>
  );
}
