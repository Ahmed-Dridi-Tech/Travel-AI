import { Badge } from "@/components/ui/badge";
import type { ExecutionStatus, Step } from "@/lib/workflows-api";

const EXECUTION: Record<ExecutionStatus, { label: string; className: string }> = {
  running: { label: "En cours", className: "border-sky-200 bg-sky-100 text-sky-800 hover:bg-sky-100" },
  waiting_human: { label: "Attend une décision", className: "border-amber-200 bg-amber-100 text-amber-800 hover:bg-amber-100" },
  completed: { label: "Terminé", className: "border-emerald-200 bg-emerald-100 text-emerald-800 hover:bg-emerald-100" },
  failed: { label: "Échec", className: "border-red-200 bg-red-100 text-red-800 hover:bg-red-100" },
  cancelled: { label: "Annulé", className: "border-slate-200 bg-slate-100 text-slate-700 hover:bg-slate-100" },
};

const STEP: Record<Step["status"], { label: string; className: string }> = {
  pending: { label: "En attente", className: "border-slate-200 bg-slate-100 text-slate-700 hover:bg-slate-100" },
  running: { label: "En cours", className: "border-sky-200 bg-sky-100 text-sky-800 hover:bg-sky-100" },
  completed: { label: "Terminé", className: "border-emerald-200 bg-emerald-100 text-emerald-800 hover:bg-emerald-100" },
  failed: { label: "Échec", className: "border-red-200 bg-red-100 text-red-800 hover:bg-red-100" },
  skipped: { label: "Ignoré", className: "border-slate-200 bg-slate-100 text-slate-700 hover:bg-slate-100" },
};

export function ExecutionBadge({ status }: { status: ExecutionStatus }) {
  const s = EXECUTION[status] ?? EXECUTION.cancelled;
  return <Badge className={s.className}>{s.label}</Badge>;
}

export function StepBadge({ status }: { status: Step["status"] }) {
  const s = STEP[status] ?? STEP.pending;
  return <Badge className={s.className}>{s.label}</Badge>;
}

export const NODE_TYPES: Record<string, string> = {
  trigger: "Déclencheur",
  condition: "Condition",
  action: "Action",
  human_approval: "Approbation humaine",
  delay: "Délai",
  end: "Fin",
};

export function formatDateTime(iso: string | null): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString("fr-FR", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}

export function formatDuration(ms: number | null): string {
  if (ms === null) return "—";
  if (ms < 1000) return `${ms} ms`;
  const seconds = ms / 1000;
  return seconds < 60 ? `${seconds.toFixed(1)} s` : `${Math.round(seconds / 60)} min`;
}

export const shortId = (id: string) => `${id.slice(0, 8)}…`;
