"use client";

import { Gauge } from "lucide-react";
import { useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiError } from "@/lib/api";
import { atLeast } from "@/lib/roles";
import { cn } from "@/lib/utils";
import { compact, usageApi, usageTone, type UsageLine, type UsageReport } from "@/lib/usage-api";

const LABELS: Record<string, string> = {
  llm_tokens_input: "Tokens en entrée",
  llm_tokens_output: "Tokens en sortie",
  api_call: "Appels API",
  whatsapp_message: "Messages WhatsApp",
  workflow_execution: "Exécutions de workflow",
};
const RESOURCE_LABELS: Record<string, string> = { agents: "Agents", knowledge_bases: "Bases de connaissances", team_members: "Membres de l'équipe" };
const PLAN_LABELS: Record<string, string> = { free: "Gratuit", starter: "Starter", pro: "Pro" };

const BAR: Record<ReturnType<typeof usageTone>, string> = { green: "bg-emerald-500", yellow: "bg-amber-500", red: "bg-red-500" };
const TEXT: Record<ReturnType<typeof usageTone>, string> = { green: "text-muted-foreground", yellow: "text-amber-700", red: "text-red-700" };

function Row({ label, line }: { label: string; line: UsageLine }) {
  const unlimited = line.limit < 0;
  const tone = usageTone(line.pct);
  return (
    <li className="space-y-1" data-testid={`usage-${label}`}>
      <div className="flex items-baseline justify-between gap-2 text-sm">
        <span className="font-medium">{label}</span>
        <span className={cn("tabular-nums", TEXT[tone])}>
          {compact(line.used)} / {unlimited ? "illimité" : compact(line.limit)}
          {!unlimited && ` (${line.pct}%)`}
        </span>
      </div>
      <div
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={unlimited ? 0 : Math.min(line.pct, 100)}
        className="h-2 overflow-hidden rounded-full bg-slate-100"
      >
        <div className={cn("h-full rounded-full transition-all", BAR[tone])} style={{ width: `${unlimited ? 0 : Math.min(line.pct, 100)}%` }} />
      </div>
    </li>
  );
}

/** The month's usage against the organization's plan. Operators and above (the API says the same); nothing is shown to a viewer. */
export function UsageWidget({ orgId, role }: { orgId: string; role: string }) {
  const [report, setReport] = useState<UsageReport | null>(null);
  const [failed, setFailed] = useState(false);
  const allowed = atLeast(role, "operator");

  useEffect(() => {
    if (!allowed) return;
    let cancelled = false;
    usageApi
      .report(orgId)
      .then((r) => !cancelled && setReport(r))
      .catch((err) => !cancelled && !(err instanceof ApiError && err.kind === "unauthorized") && setFailed(true));
    return () => {
      cancelled = true;
    };
  }, [orgId, allowed]);

  if (!allowed) return null;
  return (
    <Card data-testid="usage-widget">
      <CardHeader className="flex-row items-center justify-between space-y-0 pb-3">
        <CardTitle className="flex items-center gap-2 text-base">
          <Gauge className="h-4 w-4 text-primary" /> Utilisation du mois
        </CardTitle>
        {report && (
          <span className="flex items-center gap-2 text-xs text-muted-foreground">
            {report.period}
            <Badge variant="secondary">Forfait {PLAN_LABELS[report.plan] ?? report.plan}</Badge>
          </span>
        )}
      </CardHeader>
      <CardContent>
        {failed && <p className="text-sm text-muted-foreground">L&apos;utilisation n&apos;a pas pu être chargée.</p>}
        {!report && !failed && <p className="text-sm text-muted-foreground">Chargement…</p>}
        {report && (
          <div className="grid gap-x-8 gap-y-3 md:grid-cols-2">
            <ul className="space-y-3">
              {Object.entries(LABELS).map(([key, label]) => report.usage[key] && <Row key={key} label={label} line={report.usage[key]} />)}
            </ul>
            <ul className="space-y-3">
              {Object.entries(RESOURCE_LABELS).map(([key, label]) => report.resources[key] && <Row key={key} label={label} line={report.resources[key]} />)}
            </ul>
          </div>
        )}
        {report && <p className="mt-3 text-xs text-muted-foreground">Les limites sont affichées à titre indicatif : rien n&apos;est bloqué pour le moment.</p>}
      </CardContent>
    </Card>
  );
}
