"use client";

import { Pencil, Plus, Workflow } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ApprovalCard } from "@/components/workflows/approval-card";
import { ExecutionBadge, formatDateTime, shortId } from "@/components/workflows/workflow-ui";
import { ApiError } from "@/lib/api";
import { atLeast } from "@/lib/roles";
import { cn } from "@/lib/utils";
import { workflowsApi, type Execution, type PendingApproval, type WorkflowDefinition } from "@/lib/workflows-api";

type Tab = "definitions" | "executions" | "approvals";
const TABS: { id: Tab; label: string }[] = [
  { id: "definitions", label: "Définitions" },
  { id: "executions", label: "Exécutions" },
  { id: "approvals", label: "Approbations en attente" },
];

const DEFINITION_STATUS: Record<WorkflowDefinition["status"], { label: string; className: string }> = {
  draft: { label: "Brouillon", className: "border-amber-200 bg-amber-100 text-amber-800 hover:bg-amber-100" },
  active: { label: "Actif", className: "border-emerald-200 bg-emerald-100 text-emerald-800 hover:bg-emerald-100" },
  archived: { label: "Archivé", className: "border-slate-200 bg-slate-100 text-slate-700 hover:bg-slate-100" },
};

export function WorkflowsView({ orgId, role }: { orgId: string; role: string }) {
  const [tab, setTab] = useState<Tab>("approvals");
  const [definitions, setDefinitions] = useState<WorkflowDefinition[] | null>(null);
  const [executions, setExecutions] = useState<Execution[] | null>(null);
  const [approvals, setApprovals] = useState<PendingApproval[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const allowed = atLeast(role, "operator");

  const load = useCallback(async () => {
    if (!allowed) return;
    try {
      const [d, e, a] = await Promise.all([
        workflowsApi.listDefinitions(orgId),
        workflowsApi.listExecutions(orgId),
        workflowsApi.listPendingApprovals(orgId),
      ]);
      setDefinitions(d);
      setExecutions(e);
      setApprovals(a);
      setError(null);
    } catch (err) {
      if (err instanceof ApiError && err.kind === "unauthorized") return void (window.location.href = "/auth/login?next=/dashboard/workflows");
      setError("Impossible de charger les workflows.");
    }
  }, [orgId, allowed]);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <div className="h-full overflow-y-auto px-4 py-6 md:px-8">
      <div className="mx-auto max-w-5xl space-y-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="flex items-center gap-2 text-2xl font-semibold tracking-tight">
              <Workflow className="h-6 w-6 text-primary" /> Workflows
            </h1>
            <p className="text-sm text-muted-foreground">Les parcours automatiques de l&apos;agence : ce qui s&apos;est passé, et ce qui attend une décision.</p>
          </div>
          {allowed && atLeast(role, "admin") && (
            <Link href="/dashboard/workflows/builder/new" className="inline-flex h-9 items-center gap-1.5 rounded-md bg-primary px-3 text-sm font-medium text-primary-foreground hover:bg-primary/90">
              <Plus className="h-4 w-4" /> Nouveau workflow
            </Link>
          )}
        </div>

        {!allowed && (
          <p className="rounded-lg border bg-white p-4 text-sm text-muted-foreground">Cette section est réservée aux opérateurs et aux administrateurs.</p>
        )}
        {error && (
          <p role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800">
            {error}
          </p>
        )}

        {allowed && (
          <>
            <div role="tablist" aria-label="Workflows" className="flex gap-1 border-b">
              {TABS.map((t) => (
                <button
                  key={t.id}
                  role="tab"
                  aria-selected={tab === t.id}
                  onClick={() => setTab(t.id)}
                  className={cn(
                    "flex items-center gap-1.5 border-b-2 px-3 py-2 text-sm font-medium transition-colors",
                    tab === t.id ? "border-primary text-foreground" : "border-transparent text-muted-foreground hover:text-foreground",
                  )}
                >
                  {t.label}
                  {t.id === "approvals" && approvals && approvals.length > 0 && <Badge className="bg-primary px-1.5 hover:bg-primary">{approvals.length}</Badge>}
                </button>
              ))}
            </div>

            {tab === "definitions" && (
              <div className="grid gap-3 sm:grid-cols-2" role="tabpanel">
                {definitions === null && <p className="text-sm text-muted-foreground">Chargement…</p>}
                {definitions?.length === 0 && <p className="text-sm text-muted-foreground">Aucun workflow défini.</p>}
                {definitions?.map((d) => {
                  const status = DEFINITION_STATUS[d.status] ?? DEFINITION_STATUS.draft;
                  return (
                    <Card key={d.id}>
                      <CardContent className="space-y-1.5 p-4">
                        <div className="flex items-start justify-between gap-2">
                          <p className="font-semibold leading-snug">{d.name}</p>
                          <Badge className={status.className}>{status.label}</Badge>
                        </div>
                        {d.description && <p className="text-sm text-muted-foreground">{d.description}</p>}
                        <p className="text-xs text-muted-foreground">
                          Déclencheur : <span className="font-medium text-foreground">{d.trigger_type}</span> · version {d.version}
                        </p>
                        <Link
                          href={`/dashboard/workflows/builder/${d.id}`}
                          className="inline-flex items-center gap-1.5 pt-1 text-sm font-medium text-primary hover:underline"
                          data-testid="visual-builder-link"
                        >
                          <Pencil className="h-3.5 w-3.5" /> Éditeur visuel
                        </Link>
                      </CardContent>
                    </Card>
                  );
                })}
              </div>
            )}

            {tab === "executions" && (
              <div role="tabpanel">
                {executions === null && <p className="text-sm text-muted-foreground">Chargement…</p>}
                {executions?.length === 0 && <p className="text-sm text-muted-foreground">Aucune exécution pour le moment.</p>}
                {executions && executions.length > 0 && (
                  <Card>
                    <Table>
                      <TableHeader>
                        <TableRow>
                          <TableHead>Exécution</TableHead>
                          <TableHead>Workflow</TableHead>
                          <TableHead>Statut</TableHead>
                          <TableHead>Étape</TableHead>
                          <TableHead>Démarrée</TableHead>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {executions.map((e) => (
                          <TableRow key={e.id}>
                            <TableCell>
                              <Link href={`/dashboard/workflows/${e.id}`} className="font-mono text-xs text-primary underline-offset-2 hover:underline">
                                {shortId(e.id)}
                              </Link>
                            </TableCell>
                            <TableCell className="text-sm">{e.workflow_name}</TableCell>
                            <TableCell>
                              <ExecutionBadge status={e.status} />
                            </TableCell>
                            <TableCell className="font-mono text-xs">{e.current_node_id ?? "—"}</TableCell>
                            <TableCell className="text-xs text-muted-foreground">{formatDateTime(e.started_at)}</TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  </Card>
                )}
              </div>
            )}

            {tab === "approvals" && (
              <div className="grid gap-3 lg:grid-cols-2" role="tabpanel">
                {approvals === null && <p className="text-sm text-muted-foreground">Chargement…</p>}
                {approvals?.length === 0 && <p className="text-sm text-muted-foreground">Aucune approbation en attente.</p>}
                {approvals?.map((a) => (
                  <ApprovalCard key={a.id} orgId={orgId} approval={a} onDecided={load} />
                ))}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
