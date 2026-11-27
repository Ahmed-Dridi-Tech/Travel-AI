"use client";

import { BarChart3, Info, MessageCircle, type LucideIcon } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";

import { TunisiaFlag } from "@/components/tunisia-flag";
import { usePendingCount } from "@/lib/use-pending-count";
import { cn } from "@/lib/utils";

const NAV: { href: string; label: string; icon: LucideIcon }[] = [
  { href: "/", label: "Chat", icon: MessageCircle },
  { href: "/dashboard", label: "Dashboard", icon: BarChart3 },
  { href: "/about", label: "À propos", icon: Info },
];

export function Logo({ className }: { className?: string }) {
  return (
    <div className={cn("flex items-center gap-2.5", className)}>
      <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-primary text-lg font-bold text-primary-foreground shadow-sm">
        R
      </div>
      <span className="flex items-center gap-2 text-lg font-semibold tracking-tight">
        Rihla <TunisiaFlag />
      </span>
    </div>
  );
}

function PendingBadge({ count, className }: { count: number; className?: string }) {
  if (count <= 0) return null;
  return (
    <span
      className={cn("inline-flex min-w-[1.25rem] items-center justify-center rounded-full bg-primary px-1.5 text-[11px] font-semibold leading-5 text-primary-foreground", className)}
      aria-label={`${count} demande(s) en attente`}
    >
      {count > 99 ? "99+" : count}
    </span>
  );
}

/** Sidebar on desktop, bottom tab bar on mobile. */
export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const pending = usePendingCount();
  const isActive = (href: string) => (href === "/" ? pathname === "/" : pathname.startsWith(href));
  if (pathname.startsWith("/auth")) return <>{children}</>; // sign-in and sign-up: no navigation around them

  return (
    <div className="flex h-dvh flex-col md:flex-row">
      <aside className="hidden w-60 shrink-0 flex-col border-r bg-sidebar p-4 md:flex">
        <Logo className="px-2 pb-6 pt-2" />
        <nav className="flex flex-col gap-1">
          {NAV.map(({ href, label, icon: Icon }) => (
            <Link
              key={href}
              href={href}
              className={cn(
                "flex items-center gap-3 rounded-lg px-3 py-2.5 text-sm font-medium transition-colors",
                isActive(href)
                  ? "bg-primary/10 text-primary"
                  : "text-muted-foreground hover:bg-accent hover:text-foreground",
              )}
            >
              <Icon className="h-[18px] w-[18px]" />
              {label}
              {href === "/dashboard" && <PendingBadge count={pending} className="ml-auto" />}
            </Link>
          ))}
        </nav>
        <p className="mt-auto px-2 text-xs text-muted-foreground">Assistant voyage pour agences tunisiennes</p>
      </aside>

      <main className="min-h-0 flex-1 overflow-hidden">{children}</main>

      <nav className="grid shrink-0 grid-cols-3 border-t bg-sidebar pb-safe md:hidden" aria-label="Navigation">
        {NAV.map(({ href, label, icon: Icon }) => (
          <Link
            key={href}
            href={href}
            className={cn(
              "flex flex-col items-center gap-0.5 py-2.5 text-[11px] font-medium",
              isActive(href) ? "text-primary" : "text-muted-foreground",
            )}
          >
            <span className="relative">
              <Icon className="h-5 w-5" />
              {href === "/dashboard" && <PendingBadge count={pending} className="absolute -right-3 -top-2 min-w-[1rem] px-1 text-[10px] leading-4" />}
            </span>
            {label}
          </Link>
        ))}
      </nav>
    </div>
  );
}
