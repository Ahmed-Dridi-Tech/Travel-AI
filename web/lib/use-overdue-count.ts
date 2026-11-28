"use client";

import { useEffect, useState } from "react";

import { looksSignedIn } from "@/lib/auth-client";
import { usageApi } from "@/lib/usage-api";

const REFRESH_MS = 60_000;

/** How many conversations are past their SLA, for the badge on the inbox. Refreshed every minute; 0 when `orgId` is null (no organization,
 * or a role that cannot read it) and the last count is kept when a poll fails. */
export function useOverdueCount(orgId: string | null): number {
  const [count, setCount] = useState(0);

  useEffect(() => {
    if (!orgId) return void setCount(0);
    let cancelled = false;
    const load = async () => {
      if (!looksSignedIn()) return void setCount(0);
      try {
        const { count: overdue } = await usageApi.overdue(orgId);
        if (!cancelled) setCount(overdue);
      } catch {
        /* a failed poll must not flicker the badge */
      }
    };
    load();
    const timer = setInterval(load, REFRESH_MS);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [orgId]);

  return count;
}
