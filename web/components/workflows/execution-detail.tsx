"use client";

import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { Card, CardContent } from "@/components/ui/card";
import { ApprovalCard } from "@/components/workflows/approval-card";
import { ExecutionBadge, NODE_TYPES, StepBadge, formatDateTime, formatDuration, shortId } from "@/components/workflows/workflow-ui";
import { ApiError } from "@/lib/api";
import { workflowProblem, workflowsApi, type ExecutionDetail as Detail } from "@/lib/workflows-api";

export function ExecutionDetailView({ orgId, executionId }: { orgId: string; executionId: string }) {
  const [detail, setDetail] = useState<Detail | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setDetail(await workflowsApi.getExecution(orgId, executionId));
      setError(null);
    } catch (err) {
      if (err instanceof ApiError && err.kind === "unauthorized") return void (window.location.href = `/auth/login?next=/dashboard/workflows/${executionId}`);
      setError(workflowProblem(err, "Impossible de charger cette exécution."));
    }
  }, [orgId, executionId]);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <div className="h-full overflow-y-auto px-4 py-6 md:px-8">
      <div className="mx-auto max-w-3xl space-y-5">
        <Link href="/dashboard/workflows" className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
          <ArrowLeft className="h-4 w-4" /> Workflows
        </Link>
        {error && (
          <p role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800">
            {error}
          </p>
        )}
        {!detail && !error && <p className="text-sm text-muted-foreground">Chargement…</p>}
        {detail && (
          <>
            <div className="space-y-1">
              <h1 className="flex flex-wrap items-center gap-2 text-2xl font-semibold tracking-tight">
                {detail.workflow_name} <ExecutionBadge status={detail.status} />
              </h1>
              <p className="text-xs text-muted-foreground">
                <span className="font-mono">{shortId(detail.id)}</span> · démarrée {formatDateTime(detail.started_at)}
                {detail.completed_at && ` · terminée ${formatDateTime(detail.completed_at)}`}
              </p>
              {detail.error_message && (
                <p role="alert" className="text-sm text-red-700">
                  {detail.error_message}
                </p>
              )}
            </div>

            {detail.status === "waiting_human" && detail.pending_approval && (
              <ApprovalCard orgId={orgId} approval={detail.pending_approval} onDecided={load} />
            )}

            <section aria-label="Étapes">
              <h2 className="mb-3 text-base font-semibold">Déroulement</h2>
              {detail.steps.length === 0 && <p className="text-sm text-muted-foreground">Aucune étape pour le moment.</p>}
              <ol className="space-y-2 border-l-2 border-slate-200 pl-4">
                {detail.steps.map((step) => (
                  <li key={step.id} className="relative">
                    <span className="absolute -left-[22px] top-3 h-2.5 w-2.5 rounded-full border-2 border-white bg-slate-400" aria-hidden />
                    <Card>
                      <CardContent className="space-y-1 p-3">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <p className="text-sm font-medium">
                            <span className="font-mono">{step.node_id}</span>{" "}
                            <span className="text-xs text-muted-foreground">· {NODE_TYPES[step.node_type] ?? step.node_type}</span>
                          </p>
                          <div className="flex items-center gap-2">
                            <span className="text-xs text-muted-foreground">{formatDuration(step.duration_ms)}</span>
                            <StepBadge status={step.status} />
                          </div>
                        </div>
                        {step.error_message && <p className="text-xs text-red-700">{step.error_message}</p>}
                      </CardContent>
                    </Card>
                  </li>
                ))}
              </ol>
            </section>
          </>
        )}
      </div>
    </div>
  );
}
