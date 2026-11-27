"use client";

import { Bot, Plus } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ApiError } from "@/lib/api";
import { agentsApi, problemOf, type Agent } from "@/lib/agents-api";
import { atLeast } from "@/lib/roles";

const INDUSTRIES = [
  { value: "travel", label: "Voyage" },
  { value: "medical", label: "Médical" },
  { value: "realestate", label: "Immobilier" },
];

const STATUS: Record<Agent["status"], { label: string; className: string }> = {
  draft: { label: "Brouillon", className: "border-amber-200 bg-amber-100 text-amber-800 hover:bg-amber-100" },
  active: { label: "Actif", className: "border-emerald-200 bg-emerald-100 text-emerald-800 hover:bg-emerald-100" },
  archived: { label: "Archivé", className: "border-slate-200 bg-slate-100 text-slate-700 hover:bg-slate-100" },
};

export function AgentsList({ orgId, role }: { orgId: string; role: string }) {
  const [agents, setAgents] = useState<Agent[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [industry, setIndustry] = useState("travel");
  const [busy, setBusy] = useState(false);
  const canCreate = atLeast(role, "operator");

  const load = useCallback(async () => {
    try {
      setAgents(await agentsApi.listAgents(orgId));
      setError(null);
    } catch (err) {
      if (err instanceof ApiError && err.kind === "unauthorized") return void (window.location.href = "/auth/login?next=/dashboard/agents");
      setError("Impossible de charger les agents.");
    }
  }, [orgId]);

  useEffect(() => {
    load();
  }, [load]);

  const create = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    try {
      const agent = await agentsApi.createAgent(orgId, { name: name.trim(), industry });
      window.location.href = `/dashboard/agents/${agent.id}`; // straight to its first version
    } catch (err) {
      setError(problemOf(err, "Création impossible : vérifiez le nom."));
      setBusy(false);
    }
  };

  return (
    <div className="h-full overflow-y-auto px-4 py-6 md:px-8">
      <div className="mx-auto max-w-4xl space-y-5">
        <div className="flex items-center justify-between gap-3">
          <div>
            <h1 className="text-2xl font-semibold tracking-tight">Agents</h1>
            <p className="text-sm text-muted-foreground">Chaque agent a des versions : on modifie en créant un brouillon, puis on le publie.</p>
          </div>
          {canCreate && (
            <Button onClick={() => setCreating((v) => !v)} className="gap-1.5">
              <Plus className="h-4 w-4" /> Nouvel agent
            </Button>
          )}
        </div>

        {creating && (
          <Card>
            <CardContent className="p-4">
              <form onSubmit={create} className="flex flex-col gap-3 sm:flex-row">
                <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="Nom de l'agent (ex. Dawa)" aria-label="Nom de l'agent" maxLength={100} required autoFocus />
                <select value={industry} onChange={(e) => setIndustry(e.target.value)} aria-label="Secteur" className="h-10 rounded-md border bg-background px-3 text-sm">
                  {INDUSTRIES.map((i) => (
                    <option key={i.value} value={i.value}>
                      {i.label}
                    </option>
                  ))}
                </select>
                <Button type="submit" disabled={busy || !name.trim()}>
                  {busy ? "Création..." : "Créer"}
                </Button>
              </form>
            </CardContent>
          </Card>
        )}

        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
        {agents === null && !error && <p className="py-8 text-center text-sm text-muted-foreground">Chargement...</p>}
        {agents?.length === 0 && <p className="py-8 text-center text-sm text-muted-foreground">Aucun agent pour le moment.{canCreate ? " Créez le premier." : ""}</p>}

        <div className="grid gap-3">
          {agents?.map((agent) => (
            <Link key={agent.id} href={`/dashboard/agents/${agent.id}`} className="block rounded-xl focus:outline-none focus-visible:ring-2 focus-visible:ring-primary">
              <Card className="transition-shadow hover:shadow-md">
                <CardContent className="flex items-center gap-4 p-4">
                  <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-primary/10 text-primary">
                    <Bot className="h-5 w-5" />
                  </div>
                  <div className="min-w-0 flex-1">
                    <p className="truncate font-medium">{agent.name}</p>
                    <p className="truncate text-sm text-muted-foreground">
                      {INDUSTRIES.find((i) => i.value === agent.industry)?.label ?? agent.industry} · {agent.version_count} version{agent.version_count > 1 ? "s" : ""}
                      {agent.active_version ? ` · v${agent.active_version} en ligne` : ""}
                    </p>
                  </div>
                  <Badge className={STATUS[agent.status].className}>{STATUS[agent.status].label}</Badge>
                </CardContent>
              </Card>
            </Link>
          ))}
        </div>
      </div>
    </div>
  );
}
