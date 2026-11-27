"use client";

import { useEffect, useState } from "react";

import { rihlaApi } from "@/lib/api";
import { looksSignedIn } from "@/lib/auth-client";
import { PENDING_CHANGED } from "@/lib/pending-events";

const REFRESH_MS = 15_000;

/** Number of inquiries waiting for approval, for the nav badge. 0 when nobody is signed in (no request is made then). */
export function usePendingCount(): number {
  const [count, setCount] = useState(0);

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      if (!looksSignedIn()) return void setCount(0);
      try {
        const { pending_approvals } = await rihlaApi.pendingCount();
        if (!cancelled) setCount(pending_approvals);
      } catch {
        /* keep the last count: a failed poll must not flicker the badge */
      }
    };
    load();
    const timer = setInterval(load, REFRESH_MS);
    window.addEventListener(PENDING_CHANGED, load);
    return () => {
      cancelled = true;
      clearInterval(timer);
      window.removeEventListener(PENDING_CHANGED, load);
    };
  }, []);

  return count;
}
