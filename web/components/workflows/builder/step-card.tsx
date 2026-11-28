"use client";

import { Handle, Position, type NodeProps } from "@xyflow/react";
import { CalendarPlus, Flag, GitBranch, Play, Timer, UserCheck, Zap, type LucideIcon } from "lucide-react";

import { Card } from "@/components/ui/card";
import { NODE_HEIGHT, NODE_WIDTH, SOURCE_HANDLES, type NodeKind, type StepNode } from "@/lib/workflow-graph";
import { cn } from "@/lib/utils";

/** How each kind of node looks: the colour of its left border, its icon, and its name in the palette. */
export const KIND_META: Record<NodeKind, { label: string; border: string; tint: string; icon: LucideIcon; hint: string }> = {
  trigger: { label: "Déclencheur", border: "border-l-emerald-500", tint: "bg-emerald-100 text-emerald-700", icon: Play, hint: "Ce qui lance le workflow" },
  condition: { label: "Condition", border: "border-l-yellow-400", tint: "bg-yellow-100 text-yellow-700", icon: GitBranch, hint: "Deux chemins : vrai ou faux" },
  action: { label: "Action", border: "border-l-blue-500", tint: "bg-blue-100 text-blue-700", icon: Zap, hint: "WhatsApp, statut, tâche, webhook…" },
  human_approval: { label: "Approbation humaine", border: "border-l-orange-500", tint: "bg-orange-100 text-orange-700", icon: UserCheck, hint: "Attend la décision d'une personne" },
  delay: { label: "Attente", border: "border-l-slate-400", tint: "bg-slate-100 text-slate-600", icon: Timer, hint: "Patiente avant la suite" },
  calendar: { label: "Événement d'agenda", border: "border-l-purple-500", tint: "bg-purple-100 text-purple-700", icon: CalendarPlus, hint: "Réserve un créneau" },
  end: { label: "Fin", border: "border-l-red-500", tint: "bg-red-100 text-red-700", icon: Flag, hint: "Termine le workflow" },
};

const HANDLE_CLASS = "!h-3 !w-3 !border-2 !border-white !bg-slate-500";

/** A step of the workflow on the canvas: 180 x 80, its kind's colour on the left, a way in on the left and the ways out on the right. */
export function StepCard({ data, selected }: NodeProps<StepNode>) {
  const meta = KIND_META[data.kind];
  const Icon = meta.icon;
  const outs = SOURCE_HANDLES[data.kind];
  return (
    <Card
      style={{ width: NODE_WIDTH, height: NODE_HEIGHT }}
      className={cn("relative flex items-center gap-2 border-l-4 px-3 py-2 shadow-sm", meta.border, selected && "ring-2 ring-primary ring-offset-1")}
      data-testid={`step-${data.kind}`}
    >
      {data.kind !== "trigger" && <Handle type="target" position={Position.Left} className={HANDLE_CLASS} />}
      <span className={cn("flex h-8 w-8 shrink-0 items-center justify-center rounded-lg", meta.tint)}>
        <Icon className="h-4 w-4" aria-hidden />
      </span>
      <span className="min-w-0">
        <span className="block text-[10px] font-medium uppercase tracking-wide text-muted-foreground">{meta.label}</span>
        <span className="block truncate text-sm font-semibold leading-tight">{data.label || meta.label}</span>
      </span>
      {outs.map((handle, index) => (
        <Handle
          key={handle.id}
          id={handle.id}
          type="source"
          position={Position.Right}
          title={handle.label}
          className={HANDLE_CLASS}
          style={outs.length > 1 ? { top: `${((index + 1) * 100) / (outs.length + 1)}%` } : undefined}
        />
      ))}
    </Card>
  );
}
