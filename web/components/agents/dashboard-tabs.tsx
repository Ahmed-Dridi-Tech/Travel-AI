"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { useOverdueCount } from "@/lib/use-overdue-count";
import { cn } from "@/lib/utils";

const TABS = [
  { href: "/dashboard", label: "Aperçu", exact: true },
  { href: "/dashboard/agents", label: "Agents", exact: false },
  { href: "/dashboard/knowledge", label: "Connaissances", exact: false },
  { href: "/dashboard/inbox", label: "Boîte de réception", exact: false },
  { href: "/dashboard/tasks", label: "Tâches", exact: false },
  { href: "/dashboard/workflows", label: "Workflows", exact: false },
  { href: "/dashboard/billing", label: "Facturation", exact: false },
  { href: "/dashboard/settings", label: "Paramètres", exact: false },
];

/** Overview / agents / knowledge / inbox / tasks / workflows, above every dashboard page. `orgId` (null for a role that cannot read the
 * inbox) is what the red badge on the inbox counts overdue conversations for. */
export function DashboardTabs({ orgId = null }: { orgId?: string | null }) {
  const pathname = usePathname();
  const overdue = useOverdueCount(orgId);
  return (
    <nav className="flex shrink-0 gap-1 overflow-x-auto border-b bg-white/90 px-4 md:px-8" aria-label="Sections du tableau de bord">
      {TABS.map((tab) => {
        const active = tab.exact ? pathname === tab.href : pathname.startsWith(tab.href);
        return (
          <Link
            key={tab.href}
            href={tab.href}
            aria-current={active ? "page" : undefined}
            className={cn(
              "shrink-0 whitespace-nowrap border-b-2 px-3 py-2.5 text-sm font-medium transition-colors",
              active ? "border-primary text-foreground" : "border-transparent text-muted-foreground hover:text-foreground",
            )}
          >
            {tab.label}
            {tab.href === "/dashboard/inbox" && overdue > 0 && (
              <span
                data-testid="sla-badge"
                className="ml-1.5 inline-flex min-w-[1.25rem] items-center justify-center rounded-full bg-red-600 px-1.5 text-[11px] font-semibold leading-5 text-white"
                aria-label={`${overdue} conversation(s) en retard`}
                title="Conversations qui ont dépassé leur délai de réponse"
              >
                {overdue > 99 ? "99+" : overdue}
              </span>
            )}
          </Link>
        );
      })}
    </nav>
  );
}
