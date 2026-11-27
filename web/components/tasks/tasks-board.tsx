"use client";

import { ArrowLeft, ArrowRight, CalendarClock, CheckCircle2, Plus, RotateCcw, Workflow } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { PriorityBadge, formatDate, initials } from "@/components/inbox/inbox-ui";
import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { ApiError } from "@/lib/api";
import { inboxApi, inboxProblem, type Assignee, type Conversation, type Task, type TaskPriority, type TaskStatus } from "@/lib/inbox-api";
import { atLeast } from "@/lib/roles";

const COLUMNS: { id: TaskStatus; label: string }[] = [
  { id: "open", label: "Ouvert" },
  { id: "in_progress", label: "En cours" },
  { id: "done", label: "Terminé" },
];
const POLL_MS = 15_000;

export function TasksBoard({ orgId, role }: { orgId: string; role: string }) {
  const allowed = atLeast(role, "operator");
  const [tasks, setTasks] = useState<Task[] | null>(null);
  const [people, setPeople] = useState<Assignee[]>([]);
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);

  const fail = useCallback((err: unknown, fallback: string) => {
    if (err instanceof ApiError && err.kind === "unauthorized") return void (window.location.href = "/auth/login?next=/dashboard/tasks");
    setError(inboxProblem(err, fallback));
  }, []);

  const load = useCallback(async () => {
    try {
      setTasks((await inboxApi.listTasks(orgId)).items);
      setError(null);
    } catch (err) {
      fail(err, "Impossible de charger les tâches.");
    }
  }, [orgId, fail]);

  useEffect(() => {
    if (!allowed) return;
    void load();
    const timer = setInterval(() => void load(), POLL_MS);
    return () => clearInterval(timer);
  }, [allowed, load]);

  useEffect(() => {
    if (!allowed) return;
    inboxApi.assignees(orgId).then(setPeople, () => undefined);
    inboxApi.listConversations(orgId, "all").then((p) => setConversations(p.items), () => undefined);
  }, [allowed, orgId]);

  const move = async (task: Task, status: TaskStatus) => {
    setBusyId(task.id);
    setError(null);
    // optimistic: the card changes column at once, and goes back if the server refuses
    const before = tasks;
    setTasks((prev) => prev?.map((t) => (t.id === task.id ? { ...t, status } : t)) ?? prev);
    try {
      await (status === "done" ? inboxApi.completeTask(orgId, task.id) : inboxApi.updateTask(orgId, task.id, { status }));
      await load();
    } catch (err) {
      setTasks(before);
      fail(err, "Déplacement impossible.");
    } finally {
      setBusyId(null);
    }
  };

  if (!allowed) {
    return (
      <div className="px-4 py-6 md:px-8">
        <p className="rounded-lg border bg-white p-4 text-sm text-muted-foreground">Les tâches sont réservées aux opérateurs et aux administrateurs.</p>
      </div>
    );
  }

  return (
    <div className="h-full overflow-y-auto px-4 py-6 md:px-8">
      <div className="mx-auto max-w-6xl space-y-5">
        <div className="flex items-center justify-between gap-3">
          <div>
            <h1 className="text-2xl font-semibold tracking-tight">Tâches</h1>
            <p className="text-sm text-muted-foreground">Ce qu&apos;il reste à faire : rappeler un client, relancer un hôtel…</p>
          </div>
          <Button className="gap-1.5" onClick={() => setCreating(true)}>
            <Plus className="h-4 w-4" /> Nouvelle tâche
          </Button>
        </div>
        {error && (
          <p role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800">
            {error}
          </p>
        )}
        {tasks === null && !error && <p className="text-sm text-muted-foreground">Chargement…</p>}

        <div className="grid gap-4 md:grid-cols-3">
          {COLUMNS.map((column) => {
            const cards = (tasks ?? []).filter((t) => t.status === column.id);
            return (
              <section key={column.id} aria-label={column.label} data-testid={`column-${column.id}`} className="space-y-2 rounded-xl bg-slate-100/70 p-3">
                <h2 className="flex items-center justify-between text-sm font-semibold">
                  {column.label} <Badge variant="outline">{cards.length}</Badge>
                </h2>
                {cards.length === 0 && <p className="px-1 py-3 text-xs text-muted-foreground">Rien ici.</p>}
                {cards.map((task) => {
                  const overdue = task.due_at && column.id !== "done" && new Date(task.due_at).getTime() < Date.now();
                  return (
                    <Card key={task.id} data-testid="task-card">
                      <CardContent className="space-y-2 p-3">
                        <div className="flex items-start justify-between gap-2">
                          <p className="text-sm font-medium leading-snug" dir="auto">
                            {task.title}
                          </p>
                          <PriorityBadge priority={task.priority} />
                        </div>
                        {task.description && (
                          <p className="line-clamp-2 text-xs text-muted-foreground" dir="auto">
                            {task.description}
                          </p>
                        )}
                        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
                          {task.due_at && (
                            <span className={`flex items-center gap-1 ${overdue ? "font-medium text-red-700" : ""}`}>
                              <CalendarClock className="h-3.5 w-3.5" aria-hidden /> {formatDate(task.due_at)}
                              {overdue && " · en retard"}
                            </span>
                          )}
                          {task.source === "workflow" && (
                            <span className="flex items-center gap-1">
                              <Workflow className="h-3.5 w-3.5" aria-hidden /> Workflow
                            </span>
                          )}
                        </div>
                        <div className="flex items-center justify-between gap-2">
                          {task.assigned_to_user_name ? (
                            <span className="flex items-center gap-1.5 text-xs">
                              <Avatar className="h-6 w-6">
                                <AvatarFallback className="text-[10px]">{initials(task.assigned_to_user_name)}</AvatarFallback>
                              </Avatar>
                              {task.assigned_to_user_name}
                            </span>
                          ) : (
                            <span className="text-xs text-muted-foreground">Non assignée</span>
                          )}
                          <div className="flex gap-1">
                            {column.id !== "open" && (
                              <Button size="icon" variant="ghost" className="h-7 w-7" disabled={busyId === task.id} aria-label={column.id === "done" ? "Rouvrir" : "Remettre à ouvert"} onClick={() => move(task, column.id === "done" ? "in_progress" : "open")}>
                                {column.id === "done" ? <RotateCcw className="h-4 w-4" /> : <ArrowLeft className="h-4 w-4" />}
                              </Button>
                            )}
                            {column.id === "open" && (
                              <Button size="icon" variant="ghost" className="h-7 w-7" disabled={busyId === task.id} aria-label="Démarrer" onClick={() => move(task, "in_progress")}>
                                <ArrowRight className="h-4 w-4" />
                              </Button>
                            )}
                            {column.id === "in_progress" && (
                              <Button size="icon" variant="ghost" className="h-7 w-7 text-emerald-700" disabled={busyId === task.id} aria-label="Terminer" onClick={() => move(task, "done")}>
                                <CheckCircle2 className="h-4 w-4" />
                              </Button>
                            )}
                          </div>
                        </div>
                      </CardContent>
                    </Card>
                  );
                })}
              </section>
            );
          })}
        </div>
      </div>

      <NewTaskDialog
        open={creating}
        onClose={() => setCreating(false)}
        people={people}
        conversations={conversations}
        onCreate={async (body) => {
          try {
            await inboxApi.createTask(orgId, body);
            setCreating(false);
            await load();
            return null;
          } catch (err) {
            return inboxProblem(err, "Création impossible.");
          }
        }}
      />
    </div>
  );
}

function NewTaskDialog({
  open, onClose, people, conversations, onCreate,
}: {
  open: boolean;
  onClose: () => void;
  people: Assignee[];
  conversations: Conversation[];
  onCreate: (body: { title: string; description?: string; priority: TaskPriority; assigned_to_user_id?: string; conversation_id?: string; due_at?: string }) => Promise<string | null>;
}) {
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [assignee, setAssignee] = useState("");
  const [due, setDue] = useState("");
  const [conversation, setConversation] = useState("");
  const [priority, setPriority] = useState<TaskPriority>("normal");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setProblem(null);
    const failure = await onCreate({
      title: title.trim(),
      description: description.trim() || undefined,
      priority,
      assigned_to_user_id: assignee || undefined,
      conversation_id: conversation || undefined,
      due_at: due ? new Date(due).toISOString() : undefined,
    });
    setBusy(false);
    if (failure) return setProblem(failure);
    setTitle("");
    setDescription("");
    setAssignee("");
    setDue("");
    setConversation("");
    setPriority("normal");
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent>
        <form onSubmit={submit} className="space-y-3">
          <DialogHeader>
            <DialogTitle>Nouvelle tâche</DialogTitle>
            <DialogDescription>Une chose à faire, pour vous ou pour un collègue.</DialogDescription>
          </DialogHeader>
          <Input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Titre (ex. Rappeler Ahmed Dridi)" aria-label="Titre" maxLength={200} required autoFocus />
          <Textarea value={description} onChange={(e) => setDescription(e.target.value)} placeholder="Détails (facultatif)" aria-label="Description" rows={3} maxLength={5000} />
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="text-sm">
              <span className="mb-1 block text-muted-foreground">Assignée à</span>
              <select value={assignee} onChange={(e) => setAssignee(e.target.value)} aria-label="Assignée à" className="h-10 w-full rounded-md border bg-background px-3 text-sm">
                <option value="">—</option>
                {people.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.full_name || p.email}
                  </option>
                ))}
              </select>
            </label>
            <label className="text-sm">
              <span className="mb-1 block text-muted-foreground">Échéance</span>
              <Input type="datetime-local" value={due} onChange={(e) => setDue(e.target.value)} aria-label="Échéance" />
            </label>
            <label className="text-sm">
              <span className="mb-1 block text-muted-foreground">Priorité</span>
              <select value={priority} onChange={(e) => setPriority(e.target.value as TaskPriority)} aria-label="Priorité" className="h-10 w-full rounded-md border bg-background px-3 text-sm">
                <option value="low">Basse</option>
                <option value="normal">Normale</option>
                <option value="high">Haute</option>
              </select>
            </label>
            <label className="text-sm">
              <span className="mb-1 block text-muted-foreground">Conversation liée</span>
              <select value={conversation} onChange={(e) => setConversation(e.target.value)} aria-label="Conversation liée" className="h-10 w-full rounded-md border bg-background px-3 text-sm">
                <option value="">Aucune</option>
                {conversations.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.customer_name || c.customer_phone || "Client"} · {c.subject ?? "—"}
                  </option>
                ))}
              </select>
            </label>
          </div>
          {problem && (
            <p role="alert" className="text-sm text-red-700">
              {problem}
            </p>
          )}
          <DialogFooter>
            <Button type="button" variant="ghost" onClick={onClose}>
              Annuler
            </Button>
            <Button type="submit" disabled={busy || !title.trim()}>
              {busy ? "Création…" : "Créer la tâche"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
