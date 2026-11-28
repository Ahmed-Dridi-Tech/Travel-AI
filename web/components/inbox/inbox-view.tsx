"use client";

import { ArrowLeft, Bot, CheckCheck, Hand, Loader2, Search, UserPlus, Users } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { Compose, Thread } from "@/components/inbox/conversation-thread";
import { ChannelIcon, PriorityBadge, PRIORITY_LABEL, displayName, formatDate, timeAgo } from "@/components/inbox/inbox-ui";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { ApiError } from "@/lib/api";
import {
  inboxApi,
  inboxProblem,
  type Assignee,
  type Conversation,
  type ConversationDetail,
  type ConversationStatus,
  type Priority,
  type Team,
} from "@/lib/inbox-api";
import { atLeast } from "@/lib/roles";
import { useOrgEvents, type OrgEvent } from "@/lib/use-org-events";
import { useOverdueCount } from "@/lib/use-overdue-count";
import { cn } from "@/lib/utils";

const TABS: { id: ConversationStatus; label: string }[] = [
  { id: "open", label: "Ouvert" },
  { id: "assigned", label: "Assigné" },
  { id: "resolved", label: "Résolu" },
];
const POLL_MS = 10_000; // no push yet: the lists refresh by themselves

export function InboxView({ orgId, role }: { orgId: string; role: string }) {
  const allowed = atLeast(role, "operator");
  const overdue = useOverdueCount(allowed ? orgId : null);
  const [tab, setTab] = useState<ConversationStatus>("open");
  const [search, setSearch] = useState("");
  const [items, setItems] = useState<Conversation[] | null>(null);
  const [total, setTotal] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ConversationDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [assignOpen, setAssignOpen] = useState(false);
  const [assignees, setAssignees] = useState<Assignee[]>([]);
  const [teams, setTeams] = useState<Team[]>([]);
  const selected = useRef<string | null>(null);
  selected.current = selectedId;

  const fail = useCallback((err: unknown, fallback: string) => {
    if (err instanceof ApiError && err.kind === "unauthorized") return void (window.location.href = "/auth/login?next=/dashboard/inbox");
    setError(inboxProblem(err, fallback));
  }, []);

  const loadList = useCallback(async () => {
    try {
      const page = await inboxApi.listConversations(orgId, tab, search);
      setItems(page.items);
      setTotal(page.total);
    } catch (err) {
      fail(err, "Impossible de charger les conversations.");
    }
  }, [orgId, tab, search, fail]);

  const loadDetail = useCallback(
    async (id: string) => {
      try {
        const next = await inboxApi.getConversation(orgId, id);
        if (selected.current === id) setDetail(next);
      } catch (err) {
        fail(err, "Impossible de charger la conversation.");
      }
    },
    [orgId, fail],
  );

  useEffect(() => {
    if (!allowed) return;
    void loadList();
    const timer = setInterval(() => void loadList(), POLL_MS);
    return () => clearInterval(timer);
  }, [allowed, loadList]);

  useEffect(() => {
    if (!allowed || !selectedId) return setDetail(null);
    void loadDetail(selectedId);
    const timer = setInterval(() => void loadDetail(selectedId), POLL_MS);
    return () => clearInterval(timer);
  }, [allowed, selectedId, loadDetail]);

  // live events: what happened is on screen at once; the polling above stays as the safety net
  const [notice, setNotice] = useState<string | null>(null);
  const refresh = useRef<ReturnType<typeof setTimeout>>();
  const refreshSoon = useCallback(() => {
    clearTimeout(refresh.current); // a burst of events is one reload, a moment later (the server has committed by then)
    refresh.current = setTimeout(() => {
      void loadList();
      if (selected.current) void loadDetail(selected.current);
    }, 400);
  }, [loadList, loadDetail]);
  useEffect(() => () => clearTimeout(refresh.current), []);
  useOrgEvents(allowed ? orgId : null, (event: OrgEvent) => {
    if (event.type === "conversation.created") {
      const who = typeof event.data.customer_name === "string" && event.data.customer_name ? event.data.customer_name : "un client";
      setNotice(`Nouvelle conversation de ${who}`);
      setTimeout(() => setNotice(null), 6000);
    }
    if (event.type.startsWith("conversation.") || event.type === "message.received") refreshSoon();
  });

  useEffect(() => {
    if (!allowed) return;
    inboxApi.assignees(orgId).then(setAssignees, () => undefined);
    inboxApi.listTeams(orgId).then((t) => setTeams(t.filter((x) => x.is_active)), () => undefined);
  }, [allowed, orgId]);

  /** Runs an action on the open conversation, then reloads it and the list. */
  const act = async (action: () => Promise<unknown>, fallback: string) => {
    if (!selectedId) return;
    setBusy(true);
    setError(null);
    try {
      await action();
      await Promise.all([loadDetail(selectedId), loadList()]);
    } catch (err) {
      fail(err, fallback);
    } finally {
      setBusy(false);
    }
  };

  if (!allowed) {
    return (
      <div className="px-4 py-6 md:px-8">
        <p className="rounded-lg border bg-white p-4 text-sm text-muted-foreground">La boîte de réception est réservée aux opérateurs et aux administrateurs.</p>
      </div>
    );
  }

  const closed = detail ? detail.status === "resolved" || detail.status === "closed" : false;

  return (
    <div className="flex h-full min-h-0 flex-col">
      {notice && (
        <div role="status" data-testid="inbox-toast" className="fixed right-4 top-16 z-50 rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-sm font-medium text-emerald-900 shadow-lg">
          {notice}
        </div>
      )}
      <div className="flex items-center justify-between gap-3 border-b bg-white px-4 py-3 md:px-6">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
            Boîte de réception
            {overdue > 0 && (
              <span data-testid="sla-header-badge" className="rounded-full bg-red-600 px-2 py-0.5 text-xs font-semibold text-white" title="Conversations qui ont dépassé leur délai de réponse">
                {overdue} en retard
              </span>
            )}
          </h1>
          <p className="text-xs text-muted-foreground">Les conversations qui demandent une personne : prendre en charge, répondre, résoudre.</p>
        </div>
        <Link href="/dashboard/inbox/teams" className="flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground">
          <Users className="h-4 w-4" /> Équipes
        </Link>
      </div>
      {error && (
        <p role="alert" className="border-b border-red-200 bg-red-50 px-4 py-2 text-sm text-red-800">
          {error}
        </p>
      )}

      <div className="flex min-h-0 flex-1">
        {/* left: the list */}
        <aside className={cn("flex w-full flex-col border-r bg-white md:w-[340px] md:shrink-0", selectedId && "hidden md:flex")} aria-label="Conversations">
          <div role="tablist" aria-label="Statut" className="flex border-b">
            {TABS.map((t) => (
              <button
                key={t.id}
                role="tab"
                aria-selected={tab === t.id}
                onClick={() => {
                  setTab(t.id);
                  setItems(null);
                }}
                className={cn(
                  "flex-1 border-b-2 px-2 py-2 text-sm font-medium transition-colors",
                  tab === t.id ? "border-primary text-foreground" : "border-transparent text-muted-foreground hover:text-foreground",
                )}
              >
                {t.label}
                {tab === t.id && items !== null && <Badge className="ml-1.5 bg-primary px-1.5 hover:bg-primary">{total}</Badge>}
              </button>
            ))}
          </div>
          <div className="relative border-b p-2">
            <Search className="pointer-events-none absolute left-4 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
            <Input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Nom, téléphone, sujet…" aria-label="Rechercher" className="h-9 pl-8" />
          </div>
          <ul className="min-h-0 flex-1 overflow-y-auto">
            {items === null && <li className="p-4 text-sm text-muted-foreground">Chargement…</li>}
            {items?.length === 0 && <li className="p-4 text-sm text-muted-foreground">Aucune conversation ici.</li>}
            {items?.map((c) => (
              <li key={c.id}>
                <button
                  onClick={() => setSelectedId(c.id)}
                  data-testid="conversation-row"
                  aria-current={selectedId === c.id}
                  className={cn("w-full border-b px-3 py-2.5 text-left transition-colors hover:bg-slate-50", selectedId === c.id && "bg-primary/5")}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="flex min-w-0 items-center gap-1.5 font-medium">
                      <ChannelIcon channel={c.channel} className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                      <span className="truncate">{displayName(c)}</span>
                    </span>
                    <span className="shrink-0 text-[11px] text-muted-foreground">{timeAgo(c.last_message_at)}</span>
                  </div>
                  {c.subject && <p className="truncate text-xs text-slate-600">{c.subject}</p>}
                  <div className="mt-1 flex items-center justify-between gap-2">
                    <span dir="auto" className="min-w-0 truncate text-xs text-muted-foreground">
                      {c.last_message
                        ? `${c.last_message.is_internal ? "Note : " : c.last_message.sender_type === "customer" ? "" : "↪ "}${c.last_message.content}`
                        : "—"}
                    </span>
                    {c.priority !== "normal" && <PriorityBadge priority={c.priority} />}
                  </div>
                </button>
              </li>
            ))}
          </ul>
        </aside>

        {/* right: the conversation */}
        <section className={cn("min-w-0 flex-1 flex-col", selectedId ? "flex" : "hidden md:flex")} aria-label="Conversation">
          {!selectedId && <p className="m-auto text-sm text-muted-foreground">Choisissez une conversation.</p>}
          {selectedId && !detail && <p className="m-auto text-sm text-muted-foreground">Chargement…</p>}
          {detail && (
            <>
              <div className="space-y-2 border-b bg-white px-4 py-3">
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <button onClick={() => setSelectedId(null)} className="mb-1 flex items-center gap-1 text-xs text-muted-foreground md:hidden">
                      <ArrowLeft className="h-3.5 w-3.5" /> Retour
                    </button>
                    <h2 className="truncate text-base font-semibold" dir="auto">
                      {displayName(detail)}
                    </h2>
                    <p className="truncate text-xs text-muted-foreground">
                      {[detail.customer_phone, detail.subject].filter(Boolean).join(" · ")}
                    </p>
                  </div>
                  <div className="flex shrink-0 items-center gap-1.5">
                    <PriorityBadge priority={detail.priority} />
                    {detail.ai_paused && (
                      <Badge variant="outline" className="gap-1 border-amber-300 bg-amber-50 text-amber-800" title="L'assistant ne répond plus au client">
                        <Bot className="h-3 w-3" aria-hidden /> IA en pause
                      </Badge>
                    )}
                    <Badge variant="outline">{detail.status === "open" ? "Ouvert" : detail.status === "assigned" ? "Assigné" : detail.status === "resolved" ? "Résolu" : detail.status}</Badge>
                  </div>
                </div>
                {detail.inquiry && (
                  <p className="text-xs text-slate-600">
                    {[detail.inquiry.departure_date && `${detail.inquiry.departure_date}${detail.inquiry.return_date ? ` → ${detail.inquiry.return_date}` : ""}`,
                      detail.inquiry.travelers && `${detail.inquiry.travelers} pers.`, detail.inquiry.callback_time && `à rappeler : ${detail.inquiry.callback_time}`]
                      .filter(Boolean)
                      .join(" · ")}
                  </p>
                )}
                <p className="text-xs text-muted-foreground">
                  {detail.assigned_to_user_name || detail.assigned_to_team_name
                    ? `Assignée à ${[detail.assigned_to_user_name, detail.assigned_to_team_name && `l'équipe ${detail.assigned_to_team_name}`].filter(Boolean).join(" et ")}`
                    : "Personne ne s'en occupe pour le moment"}
                </p>
                <div className="flex flex-wrap items-center gap-2">
                  <Button size="sm" variant="outline" className="gap-1.5" disabled={busy || closed} onClick={() => setAssignOpen(true)}>
                    <UserPlus className="h-4 w-4" /> Assigner
                  </Button>
                  <Button size="sm" className="gap-1.5" disabled={busy || closed} onClick={() => act(() => inboxApi.takeover(orgId, detail.id), "Prise en charge impossible.")}>
                    {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Hand className="h-4 w-4" />} Prendre en charge
                  </Button>
                  <Button size="sm" variant="outline" className="gap-1.5 border-emerald-300 text-emerald-700 hover:bg-emerald-50 hover:text-emerald-800" disabled={busy || closed} onClick={() => act(() => inboxApi.resolve(orgId, detail.id), "Impossible de résoudre.")}>
                    <CheckCheck className="h-4 w-4" /> Résoudre
                  </Button>
                  {detail.ai_paused && (
                    <Button size="sm" variant="outline" className="gap-1.5 border-amber-300 text-amber-800 hover:bg-amber-50" disabled={busy} onClick={() => act(() => inboxApi.resumeAi(orgId, detail.id), "Impossible de reprendre l'assistant.")}>
                      <Bot className="h-4 w-4" /> Reprendre l&apos;assistant
                    </Button>
                  )}
                  <select
                    value={detail.priority}
                    onChange={(e) => act(() => inboxApi.setPriority(orgId, detail.id, e.target.value as Priority), "Priorité non modifiée.")}
                    disabled={busy}
                    aria-label="Priorité"
                    className="h-9 rounded-md border bg-background px-2 text-sm"
                  >
                    {(Object.keys(PRIORITY_LABEL) as Priority[]).map((p) => (
                      <option key={p} value={p}>
                        Priorité : {PRIORITY_LABEL[p]}
                      </option>
                    ))}
                  </select>
                  {detail.resolved_at && <span className="text-xs text-muted-foreground">Résolue {formatDate(detail.resolved_at)}</span>}
                </div>
              </div>
              <Thread messages={detail.messages} />
              <Compose disabled={busy} onSend={(content, internal) => act(() => inboxApi.sendMessage(orgId, detail.id, content, internal), "Message non envoyé.")} />
            </>
          )}
        </section>
      </div>

      <AssignDialog
        open={assignOpen}
        onClose={() => setAssignOpen(false)}
        assignees={assignees}
        teams={teams}
        onAssign={(userId, teamId) => {
          setAssignOpen(false);
          void act(() => inboxApi.assign(orgId, selectedId!, { user_id: userId || null, team_id: teamId || null }), "Assignation impossible.");
        }}
      />
    </div>
  );
}

function AssignDialog({
  open, onClose, assignees, teams, onAssign,
}: {
  open: boolean;
  onClose: () => void;
  assignees: Assignee[];
  teams: Team[];
  onAssign: (userId: string, teamId: string) => void;
}) {
  const [userId, setUserId] = useState("");
  const [teamId, setTeamId] = useState("");
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Assigner la conversation</DialogTitle>
          <DialogDescription>Choisissez une personne, une équipe, ou les deux.</DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <label className="block text-sm">
            <span className="mb-1 block text-muted-foreground">Personne</span>
            <select value={userId} onChange={(e) => setUserId(e.target.value)} className="h-10 w-full rounded-md border bg-background px-3 text-sm" aria-label="Personne">
              <option value="">—</option>
              {assignees.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.full_name || a.email}
                </option>
              ))}
            </select>
          </label>
          <label className="block text-sm">
            <span className="mb-1 block text-muted-foreground">Équipe</span>
            <select value={teamId} onChange={(e) => setTeamId(e.target.value)} className="h-10 w-full rounded-md border bg-background px-3 text-sm" aria-label="Équipe">
              <option value="">—</option>
              {teams.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}
                </option>
              ))}
            </select>
          </label>
        </div>
        <DialogFooter>
          <Button variant="ghost" onClick={onClose}>
            Annuler
          </Button>
          <Button disabled={!userId && !teamId} onClick={() => onAssign(userId, teamId)}>
            Assigner
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
