"use client";

import { X } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { LIMIT_REACHED_EVENT } from "@/lib/api";

/** Shown whenever a dashboard request is refused because the plan's limit is reached (the API answers 429 usage_limit_exceeded). */
export function LimitToast() {
  const [open, setOpen] = useState(false);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const show = () => {
      setOpen(true);
      clearTimeout(timer);
      timer = setTimeout(() => setOpen(false), 12_000);
    };
    window.addEventListener(LIMIT_REACHED_EVENT, show);
    return () => {
      window.removeEventListener(LIMIT_REACHED_EVENT, show);
      clearTimeout(timer);
    };
  }, []);

  if (!open) return null;
  return (
    <div role="alert" data-testid="limit-toast" className="fixed right-4 top-16 z-50 flex w-80 max-w-[calc(100vw-2rem)] items-start gap-3 rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-950 shadow-lg">
      <div className="min-w-0 flex-1">
        <p className="font-semibold">Limite atteinte — Mettez à niveau votre plan</p>
        <Link href="/dashboard/billing" className="mt-1 inline-block font-medium underline underline-offset-2" onClick={() => setOpen(false)}>
          Voir la facturation
        </Link>
      </div>
      <button type="button" onClick={() => setOpen(false)} aria-label="Fermer" className="text-amber-800 hover:text-amber-950">
        <X className="h-4 w-4" />
      </button>
    </div>
  );
}
