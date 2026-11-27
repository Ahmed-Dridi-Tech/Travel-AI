"use client";

import { ArrowLeft, Plus, Rocket } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { ApiError } from "@/lib/api";
import { agentsApi, problemOf, type Agent, type AgentVersion } from "@/lib/agents-api";
import { formatDateTime } from "@/lib/labels";
import { atLeast } from "@/lib/roles";

export function AgentDetail({ orgId, agentId, role }: { orgId: string; agentId: string; role: string }) {
  const [agent, setAgent] = useState<Agent | null | undefined>(undefined); // undefined = loading, null = not found
  const [versions, setVersions] = useState<AgentVersion[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [publishing, setPublishing] = useState<string | null>(null);
  const canDraft = atLeast(role, "operator");
  const canPublish = atLeast(role, "admin");

  const load = useCallback(async () => {
    try {
      const [agents, list] = await Promise.all([agentsApi.listAgents(orgId), agentsApi.listVersions(orgId, agentId).catch(() => [] as AgentVersion[])]);
      setAgent(agents.find((a) => a.id === agentId) ?? null);
      setVersions(list);
    } catch (err) {
      if (err instanceof ApiError && err.kind === "unauthorized") return void (window.location.href = "/auth/login?next=/dashboard/agents");
      setError("Impossible de charger l'agent.");
    }
  }, [orgId, agentId]);

  useEffect(() => {
    load();
  }, [load]);

  const publish = async (version: AgentVersion) => {
    if (!window.confirm(`Publier la version ${version.version_number} ? Elle devient la version en ligne et ne pourra plus être modifiée.`)) return;
    setPublishing(version.id);
    try {
      await agentsApi.publishVersion(orgId, agentId, version.id);
      setError(null);
      await load();
    } catch (err) {
      setError(problemOf(err, "Publication impossible."));
    } finally {
      setPublishing(null);
    }
  };

  const live = versions.find((v) => v.is_published); // newest first: the first published one is the live one

  return (
    <div className="h-full overflow-y-auto px-4 py-6 md:px-8">
      <div className="mx-auto max-w-4xl space-y-5">
        <Link href="/dashboard/agents" className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
          <ArrowLeft className="h-4 w-4" /> Agents
        </Link>
        {agent === undefined && !error && <p className="py-8 text-center text-sm text-muted-foreground">Chargement...</p>}
        {agent === null && <p className="py-8 text-center text-sm text-muted-foreground">Agent introuvable.</p>}
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
        {agent && (
          <>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h1 className="text-2xl font-semibold tracking-tight">{agent.name}</h1>
                <p className="text-sm text-muted-foreground">
                  {live ? `Version ${live.version_number} en ligne` : "Aucune version publiée : les clients voient le comportement par défaut."}
                </p>
              </div>
              {canDraft && (
                <Button asChild className="gap-1.5">
                  <Link href={`/dashboard/agents/${agentId}/versions/new`}>
                    <Plus className="h-4 w-4" /> Nouvelle version
                  </Link>
                </Button>
              )}
            </div>

            <h2 className="text-base font-semibold">Historique des versions</h2>
            {versions.length === 0 && <p className="text-sm text-muted-foreground">Aucune version. Créez le premier brouillon.</p>}
            <div className="grid gap-3">
              {versions.map((v) => (
                <Card key={v.id}>
                  <CardContent className="space-y-2 p-4">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-medium">Version {v.version_number}</span>
                      {v.is_published ? (
                        <Badge className="border-emerald-200 bg-emerald-100 text-emerald-800 hover:bg-emerald-100">
                          Publiée{v.id === live?.id ? " · en ligne" : ""}
                        </Badge>
                      ) : (
                        <Badge className="border-amber-200 bg-amber-100 text-amber-800 hover:bg-amber-100">Brouillon</Badge>
                      )}
                      <span className="text-xs text-muted-foreground">
                        {v.is_published && v.published_at ? `publiée le ${formatDateTime(v.published_at)}` : `créée le ${formatDateTime(v.created_at)}`}
                      </span>
                      {!v.is_published && canPublish && (
                        <Button size="sm" className="ml-auto gap-1.5" onClick={() => publish(v)} disabled={publishing === v.id}>
                          <Rocket className="h-4 w-4" /> {publishing === v.id ? "Publication..." : "Publier"}
                        </Button>
                      )}
                    </div>
                    <p className="line-clamp-2 text-sm text-muted-foreground">{v.instructions}</p>
                    <p className="text-xs text-muted-foreground">
                      Outils : {v.tool_config.enabled_tools?.length ? v.tool_config.enabled_tools.join(", ") : "tous"} · Langue : {v.language_config.primary ?? "fr"} ·
                      Connaissances : {v.knowledge_base_ids.length}
                    </p>
                  </CardContent>
                </Card>
              ))}
            </div>
          </>
        )}
      </div>
    </div>
  );
}
