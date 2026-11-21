"use client";

import { useEffect, useState } from "react";

import { rihlaApi } from "@/lib/api";
import { PENDING_CHANGED } from "@/lib/pending-events";

export const PASSWORD_KEY = "rihla_dashboard_pw";
const REFRESH_MS = 15_000;

/** Number of inquiries waiting for approval, for the nav badge. 0 until the dashboard password is known. */
export function usePendingCount(): number {
  const [count, setCount] = useState(0);

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      let password = "";
      try {
        password = localStorage.getItem(PASSWORD_KEY) ?? "";
      } catch {
        /* storage blocked */
      }
      if (!password) return void setCount(0);
      try {
        const { pending_approvals } = await rihlaApi.pendingCount(password);
        if (!cancelled) setCount(pending_approvals);
      } catch {
        /* keep the last count: a failed poll must not flicker the badge */
      }
    };
    load();
    const timer = setInterval(load, REFRESH_MS);
    window.addEventListener(PENDING_CHANGED, load);
    window.addEventListener("storage", load); // password entered/removed in another tab
    return () => {
      cancelled = true;
      clearInterval(timer);
      window.removeEventListener(PENDING_CHANGED, load);
      window.removeEventListener("storage", load);
    };
  }, []);

  return count;
}
