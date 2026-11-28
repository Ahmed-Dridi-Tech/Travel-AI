// Browser client for the plan usage and the overdue conversations. Goes through this app's /api/org proxy (the session cookie becomes a
// Bearer token on the server).
import { request } from "@/lib/api";

export interface UsageLine {
  used: number;
  limit: number; // -1 = unlimited
  pct: number;
}

export interface UsageReport {
  plan: string;
  period: string; // YYYY-MM
  usage: Record<string, UsageLine>;
  resources: Record<string, UsageLine>;
}

export interface OverdueConversation {
  id: string;
  subject: string | null;
  customer_name: string | null;
  priority: string;
  status: string;
  sla_due_at: string | null;
}

export interface Overdue {
  count: number;
  conversations: OverdueConversation[];
}

export const usageApi = {
  report: (orgId: string) => request<UsageReport>(`/api/org/${orgId}/usage`),
  overdue: (orgId: string) => request<Overdue>(`/api/org/${orgId}/sla/overdue?limit=1`), // the badge only needs the count
};

/** 120000 -> "120K", 5000000 -> "5M", 950 -> "950". */
export function compact(value: number): string {
  if (value >= 1_000_000) return `${+(value / 1_000_000).toFixed(1)}M`;
  if (value >= 1_000) return `${+(value / 1_000).toFixed(1)}K`;
  return String(value);
}

/** The colour of a usage bar: green under 70 %, yellow from 70 to 90 %, red above 90 %. */
export function usageTone(pct: number): "green" | "yellow" | "red" {
  return pct > 90 ? "red" : pct >= 70 ? "yellow" : "green";
}
