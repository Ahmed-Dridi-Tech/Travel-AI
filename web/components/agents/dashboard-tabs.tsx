"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { cn } from "@/lib/utils";

const TABS = [
  { href: "/dashboard", label: "Aperçu", exact: true },
  { href: "/dashboard/agents", label: "Agents", exact: false },
  { href: "/dashboard/knowledge", label: "Connaissances", exact: false },
  { href: "/dashboard/inbox", label: "Boîte de réception", exact: false },
  { href: "/dashboard/tasks", label: "Tâches", exact: false },
  { href: "/dashboard/workflows", label: "Workflows", exact: false },
];

/** Overview / agents / knowledge / inbox / tasks / workflows, above every dashboard page. */
export function DashboardTabs() {
  const pathname = usePathname();
  return (
    <nav className="flex shrink-0 gap-1 border-b bg-white/90 px-4 md:px-8" aria-label="Sections du tableau de bord">
      {TABS.map((tab) => {
        const active = tab.exact ? pathname === tab.href : pathname.startsWith(tab.href);
        return (
          <Link
            key={tab.href}
            href={tab.href}
            aria-current={active ? "page" : undefined}
            className={cn(
              "border-b-2 px-3 py-2.5 text-sm font-medium transition-colors",
              active ? "border-primary text-foreground" : "border-transparent text-muted-foreground hover:text-foreground",
            )}
          >
            {tab.label}
          </Link>
        );
      })}
    </nav>
  );
}
