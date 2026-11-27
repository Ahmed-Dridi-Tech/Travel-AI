"use client";

import { ArrowLeft, Plus, X } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ApiError } from "@/lib/api";
import { inboxApi, inboxProblem, type Assignee, type Team } from "@/lib/inbox-api";
import { atLeast } from "@/lib/roles";

const COLORS = ["#6366f1", "#0ea5e9", "#10b981", "#f59e0b", "#ef4444", "#8b5cf6"];

export function TeamsManager({ orgId, role }: { orgId: string; role: string }) {
  const canRead = atLeast(role, "operator");
  const canManage = atLeast(role, "admin");
  const [teams, setTeams] = useState<Team[] | null>(null);
  const [people, setPeople] = useState<Assignee[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [color, setColor] = useState(COLORS[0]!);
  const [busy, setBusy] = useState(false);

  const fail = useCallback((err: unknown, fallback: string) => {
    if (err instanceof ApiError && err.kind === "unauthorized") return void (window.location.href = "/auth/login?next=/dashboard/inbox/teams");
    setError(inboxProblem(err, fallback));
  }, []);

  const load = useCallback(async () => {
    try {
      const [t, p] = await Promise.all([inboxApi.listTeams(orgId), inboxApi.assignees(orgId)]);
      setTeams(t);
      setPeople(p);
      setError(null);
    } catch (err) {
      fail(err, "Impossible de charger les équipes.");
    }
  }, [orgId, fail]);

  useEffect(() => {
    if (canRead) void load();
  }, [canRead, load]);

  const run = async (action: () => Promise<unknown>, fallback: string) => {
    setBusy(true);
    setError(null);
    try {
      await action();
      await load();
    } catch (err) {
      fail(err, fallback);
    } finally {
      setBusy(false);
    }
  };

  const create = async (event: React.FormEvent) => {
    event.preventDefault();
    await run(async () => {
      await inboxApi.createTeam(orgId, { name: name.trim(), description: description.trim() || undefined, color });
      setName("");
      setDescription("");
    }, "Création impossible : ce nom existe peut-être déjà.");
  };

  return (
    <div className="h-full overflow-y-auto px-4 py-6 md:px-8">
      <div className="mx-auto max-w-4xl space-y-5">
        <Link href="/dashboard/inbox" className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
          <ArrowLeft className="h-4 w-4" /> Boîte de réception
        </Link>
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Équipes</h1>
          <p className="text-sm text-muted-foreground">Des groupes de personnes à qui l&apos;on peut assigner une conversation.</p>
        </div>
        {!canRead && <p className="rounded-lg border bg-white p-4 text-sm text-muted-foreground">Cette section est réservée aux opérateurs et aux administrateurs.</p>}
        {error && (
          <p role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800">
            {error}
          </p>
        )}

        {canManage && (
          <Card>
            <CardContent className="p-4">
              <form onSubmit={create} className="space-y-3">
                <div className="flex flex-col gap-2 sm:flex-row">
                  <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="Nom de l'équipe (ex. Réservations)" aria-label="Nom de l'équipe" maxLength={100} required />
                  <Input value={description} onChange={(e) => setDescription(e.target.value)} placeholder="Description (facultatif)" aria-label="Description" maxLength={1000} />
                </div>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5" role="radiogroup" aria-label="Couleur">
                    {COLORS.map((c) => (
                      <button
                        key={c}
                        type="button"
                        role="radio"
                        aria-checked={color === c}
                        aria-label={c}
                        onClick={() => setColor(c)}
                        style={{ backgroundColor: c }}
                        className={`h-6 w-6 rounded-full ring-offset-2 ${color === c ? "ring-2 ring-slate-900" : ""}`}
                      />
                    ))}
                  </div>
                  <Button type="submit" size="sm" className="gap-1.5" disabled={busy || !name.trim()}>
                    <Plus className="h-4 w-4" /> Créer l&apos;équipe
                  </Button>
                </div>
              </form>
            </CardContent>
          </Card>
        )}

        {canRead && teams === null && <p className="text-sm text-muted-foreground">Chargement…</p>}
        {canRead && teams?.length === 0 && <p className="text-sm text-muted-foreground">Aucune équipe pour le moment.</p>}
        <div className="grid gap-3 md:grid-cols-2">
          {teams?.map((team) => {
            const inTeam = new Set(team.members.map((m) => m.id));
            const candidates = people.filter((p) => !inTeam.has(p.id));
            return (
              <Card key={team.id} className={team.is_active ? "" : "opacity-60"} data-testid="team-card">
                <CardContent className="space-y-3 p-4">
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex min-w-0 items-center gap-2">
                      <span className="h-3 w-3 shrink-0 rounded-full" style={{ backgroundColor: team.color }} aria-hidden />
                      <h2 className="truncate font-semibold">{team.name}</h2>
                      {!team.is_active && <Badge variant="outline">Désactivée</Badge>}
                    </div>
                    {canManage && (
                      <Button size="sm" variant="ghost" disabled={busy} onClick={() => run(() => inboxApi.updateTeam(orgId, team.id, { is_active: !team.is_active }), "Modification impossible.")}>
                        {team.is_active ? "Désactiver" : "Réactiver"}
                      </Button>
                    )}
                  </div>
                  {team.description && <p className="text-sm text-muted-foreground">{team.description}</p>}
                  <ul className="flex flex-wrap gap-1.5" aria-label="Membres">
                    {team.members.length === 0 && <li className="text-sm text-muted-foreground">Aucun membre.</li>}
                    {team.members.map((m) => (
                      <li key={m.id} className="flex items-center gap-1 rounded-full border bg-slate-50 py-0.5 pl-2.5 pr-1 text-xs">
                        {m.full_name || m.email}
                        {canManage && (
                          <button
                            onClick={() => run(() => inboxApi.removeTeamMember(orgId, team.id, m.id), "Retrait impossible.")}
                            aria-label={`Retirer ${m.full_name || m.email}`}
                            disabled={busy}
                            className="rounded-full p-0.5 text-muted-foreground hover:bg-slate-200 hover:text-foreground"
                          >
                            <X className="h-3 w-3" />
                          </button>
                        )}
                      </li>
                    ))}
                  </ul>
                  {canManage && candidates.length > 0 && (
                    <select
                      value=""
                      onChange={(e) => e.target.value && run(() => inboxApi.addTeamMember(orgId, team.id, e.target.value), "Ajout impossible.")}
                      disabled={busy}
                      aria-label={`Ajouter un membre à ${team.name}`}
                      className="h-9 w-full rounded-md border bg-background px-2 text-sm"
                    >
                      <option value="">+ Ajouter un membre…</option>
                      {candidates.map((p) => (
                        <option key={p.id} value={p.id}>
                          {p.full_name || p.email}
                        </option>
                      ))}
                    </select>
                  )}
                </CardContent>
              </Card>
            );
          })}
        </div>
      </div>
    </div>
  );
}
