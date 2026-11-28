"use client";

import {
  Background,
  Controls,
  MarkerType,
  MiniMap,
  ReactFlow,
  ReactFlowProvider,
  addEdge,
  useEdgesState,
  useNodesState,
  useReactFlow,
  type Connection,
  type Edge,
  type NodeTypes,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { ArrowLeft, Braces, Rocket, Save } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { ConfigPanel } from "@/components/workflows/builder/config-panel";
import { KIND_META, StepCard } from "@/components/workflows/builder/step-card";
import { ApiError } from "@/lib/api";
import { atLeast } from "@/lib/roles";
import { cn } from "@/lib/utils";
import {
  SOURCE_HANDLES,
  defaultData,
  fromDefinition,
  newNodeId,
  toDefinition,
  type NodeKind,
  type StepData,
  type StepNode,
} from "@/lib/workflow-graph";
import { graphProblems, workflowsApi, type WorkflowDefinition } from "@/lib/workflows-api";

const PALETTE: NodeKind[] = ["trigger", "condition", "action", "human_approval", "delay", "calendar", "end"];
const DRAG_TYPE = "application/x-rihla-node";
const nodeTypes: NodeTypes = { step: StepCard };

interface Toast {
  id: number;
  kind: "error" | "success" | "info";
  text: string;
}

const TOAST_STYLE: Record<Toast["kind"], string> = {
  error: "border-red-200 bg-red-50 text-red-900",
  success: "border-emerald-200 bg-emerald-50 text-emerald-900",
  info: "border-slate-200 bg-white text-slate-800",
};

const STATUS_LABEL: Record<string, { label: string; className: string }> = {
  draft: { label: "Brouillon", className: "border-amber-200 bg-amber-100 text-amber-800 hover:bg-amber-100" },
  active: { label: "Actif", className: "border-emerald-200 bg-emerald-100 text-emerald-800 hover:bg-emerald-100" },
  archived: { label: "Archivé", className: "border-slate-200 bg-slate-100 text-slate-700 hover:bg-slate-100" },
};

const withArrow = (edge: Edge): Edge => ({ ...edge, markerEnd: { type: MarkerType.ArrowClosed } });

/** A new workflow starts as trigger -> end: the shortest graph the API accepts. */
function starter(): { nodes: StepNode[]; edges: Edge[] } {
  return {
    nodes: [
      { id: "trigger_1", type: "step", position: { x: 0, y: 60 }, data: defaultData("trigger") },
      { id: "end_1", type: "step", position: { x: 300, y: 60 }, data: defaultData("end") },
    ],
    edges: [withArrow({ id: "trigger_1:next->end_1", source: "trigger_1", sourceHandle: "next", target: "end_1" })],
  };
}

function Builder({ orgId, role, workflowId }: { orgId: string; role: string; workflowId: string }) {
  const canEdit = atLeast(role, "admin");
  const initial = useMemo(starter, []);
  const [nodes, setNodes, onNodesChange] = useNodesState<StepNode>(initial.nodes);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>(initial.edges);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [name, setName] = useState("Nouveau workflow");
  const [description, setDescription] = useState<string | null>(null);
  const [definitionId, setDefinitionId] = useState<string | null>(workflowId === "new" ? null : workflowId);
  const [status, setStatus] = useState<WorkflowDefinition["status"] | null>(null);
  const [loading, setLoading] = useState(workflowId !== "new");
  const [busy, setBusy] = useState<"save" | "publish" | null>(null);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [showJson, setShowJson] = useState(false);
  const [jsonDraft, setJsonDraft] = useState("");
  const toastId = useRef(0);
  const { screenToFlowPosition } = useReactFlow();

  const notify = useCallback((kind: Toast["kind"], text: string) => {
    const id = ++toastId.current;
    setToasts((all) => [...all, { id, kind, text }]);
    setTimeout(() => setToasts((all) => all.filter((t) => t.id !== id)), 9000);
  }, []);

  const sessionExpired = useCallback(() => void (window.location.href = `/auth/login?next=/dashboard/workflows/builder/${workflowId}`), [workflowId]);

  // ---- loading an existing workflow
  useEffect(() => {
    if (workflowId === "new") return;
    let cancelled = false;
    (async () => {
      try {
        const def = await workflowsApi.getDefinition(orgId, workflowId);
        if (cancelled) return;
        const loaded = fromDefinition(def.definition, def.trigger_type as never);
        setNodes(loaded.nodes);
        setEdges(loaded.edges.map(withArrow));
        setName(def.name);
        setDescription(def.description);
        setStatus(def.status);
        if (loaded.skipped.length) notify("error", `Étapes non reconnues, non affichées : ${loaded.skipped.join(", ")}. Elles seraient perdues à l'enregistrement.`);
      } catch (err) {
        if (err instanceof ApiError && err.kind === "unauthorized") return sessionExpired();
        notify("error", err instanceof ApiError && err.status === 404 ? "Ce workflow n'existe pas." : "Impossible de charger le workflow.");
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [orgId, workflowId, setNodes, setEdges, notify, sessionExpired]);

  // ---- editing the canvas
  const addNode = useCallback(
    (kind: NodeKind, position?: { x: number; y: number }) => {
      if (!canEdit) return;
      if (kind === "trigger" && nodes.some((n) => n.data.kind === "trigger")) return notify("info", "Un workflow n'a qu'un seul déclencheur.");
      const id = newNodeId(kind, nodes.map((n) => n.id));
      const at = position ?? { x: 80 + (nodes.length % 6) * 40, y: 160 + (nodes.length % 6) * 40 };
      setNodes((all) => [...all.map((n) => ({ ...n, selected: false })), { id, type: "step", position: at, data: defaultData(kind), selected: true }]);
      setSelectedId(id);
    },
    [canEdit, nodes, notify, setNodes],
  );

  const onDrop = useCallback(
    (event: React.DragEvent) => {
      event.preventDefault();
      const kind = event.dataTransfer.getData(DRAG_TYPE) as NodeKind;
      if (!PALETTE.includes(kind)) return;
      addNode(kind, screenToFlowPosition({ x: event.clientX, y: event.clientY }));
    },
    [addNode, screenToFlowPosition],
  );

  const onConnect = useCallback(
    (connection: Connection) => {
      const source = nodes.find((n) => n.id === connection.source);
      const handle = SOURCE_HANDLES[source?.data.kind ?? "end"].find((h) => h.id === (connection.sourceHandle ?? "next"));
      const edge = withArrow({
        ...connection,
        id: `${connection.source}:${connection.sourceHandle ?? "next"}->${connection.target}`,
        label: source && SOURCE_HANDLES[source.data.kind].length > 1 ? handle?.label : undefined,
      });
      // a way out leads to one step only: connecting it again replaces the old link
      setEdges((all) => addEdge(edge, all.filter((e) => !(e.source === connection.source && (e.sourceHandle ?? "next") === (connection.sourceHandle ?? "next")))));
    },
    [nodes, setEdges],
  );

  const patchSelected = useCallback(
    (patch: Partial<StepData>) => setNodes((all) => all.map((n) => (n.id === selectedId ? { ...n, data: { ...n.data, ...patch } } : n))),
    [selectedId, setNodes],
  );

  const deleteSelected = useCallback(() => {
    setNodes((all) => all.filter((n) => n.id !== selectedId));
    setEdges((all) => all.filter((e) => e.source !== selectedId && e.target !== selectedId));
    setSelectedId(null);
  }, [selectedId, setNodes, setEdges]);

  const selected = nodes.find((n) => n.id === selectedId) ?? null;

  // ---- saving
  const build = useCallback(() => {
    const result = toDefinition(nodes, edges);
    if (result.problems.length) {
      result.problems.forEach((p) => notify("error", p));
      return null;
    }
    if (!result.triggerType) {
      notify("error", "Ajoutez un nœud Déclencheur.");
      return null;
    }
    if (!name.trim()) {
      notify("error", "Donnez un nom au workflow.");
      return null;
    }
    return { name: name.trim(), description, trigger_type: result.triggerType, definition: result.definition };
  }, [nodes, edges, name, description, notify]);

  const showError = useCallback(
    (err: unknown) => {
      if (err instanceof ApiError && err.kind === "unauthorized") return sessionExpired();
      const problems = graphProblems(err); // the API lists every problem of a broken graph: one toast each
      if (problems.length) return problems.forEach((p) => notify("error", p));
      notify("error", err instanceof ApiError && err.status === 403 ? "Votre rôle ne permet pas cette action." : "L'enregistrement a échoué.");
    },
    [notify, sessionExpired],
  );

  const persist = useCallback(async (): Promise<WorkflowDefinition | null> => {
    const body = build();
    if (!body) return null;
    try {
      const saved = definitionId ? await workflowsApi.updateDefinition(orgId, definitionId, body) : await workflowsApi.createDefinition(orgId, body, "draft");
      if (saved.id !== workflowId) window.history.replaceState(null, "", `/dashboard/workflows/builder/${saved.id}`); // an active workflow saves as a new draft
      setDefinitionId(saved.id);
      setStatus(saved.status);
      return saved;
    } catch (err) {
      showError(err);
      return null;
    }
  }, [build, definitionId, orgId, workflowId, showError]);

  const saveDraft = async () => {
    setBusy("save");
    const saved = await persist();
    if (saved) notify("success", saved.status === "active" ? "Enregistré." : `Brouillon enregistré (version ${saved.version}).`);
    setBusy(null);
  };

  const publish = async () => {
    setBusy("publish");
    const saved = await persist();
    if (saved) {
      try {
        const live = await workflowsApi.publishDefinition(orgId, saved.id);
        setStatus(live.status);
        notify("success", `Workflow publié (version ${live.version}).`);
      } catch (err) {
        showError(err);
      }
    }
    setBusy(null);
  };

  // ---- the JSON (for debugging)
  const currentJson = useMemo(() => JSON.stringify(toDefinition(nodes, edges).definition, null, 2), [nodes, edges]);
  const toggleJson = () => {
    if (!showJson) setJsonDraft(currentJson);
    setShowJson((v) => !v);
  };
  const applyJson = () => {
    try {
      const loaded = fromDefinition(JSON.parse(jsonDraft));
      if (!loaded.nodes.length) throw new Error("empty");
      setNodes(loaded.nodes);
      setEdges(loaded.edges.map(withArrow));
      setSelectedId(null);
      notify("success", "JSON appliqué au canevas.");
    } catch {
      notify("error", "Ce JSON n'est pas un workflow lisible.");
    }
  };

  const badge = status ? STATUS_LABEL[status] : null;

  return (
    <div className="flex h-full flex-col" data-testid="workflow-builder">
      <header className="flex shrink-0 flex-wrap items-center gap-2 border-b bg-white px-4 py-2.5">
        <Button asChild variant="ghost" size="sm" className="gap-1.5">
          <Link href="/dashboard/workflows">
            <ArrowLeft className="h-4 w-4" /> Retour
          </Link>
        </Button>
        <Input value={name} onChange={(e) => setName(e.target.value)} disabled={!canEdit} aria-label="Nom du workflow" maxLength={100} className="h-9 w-64 font-medium" />
        {badge && <Badge className={badge.className}>{badge.label}</Badge>}
        <div className="ml-auto flex items-center gap-2">
          <Button variant="ghost" size="sm" onClick={toggleJson} aria-pressed={showJson} className="gap-1.5 text-muted-foreground">
            <Braces className="h-4 w-4" /> {showJson ? "Masquer le JSON" : "Afficher le JSON"}
          </Button>
          <Button variant="outline" size="sm" onClick={saveDraft} disabled={!canEdit || busy !== null || loading} className="gap-1.5">
            <Save className="h-4 w-4" /> {busy === "save" ? "Enregistrement…" : "Enregistrer le brouillon"}
          </Button>
          <Button size="sm" onClick={publish} disabled={!canEdit || busy !== null || loading} className="gap-1.5">
            <Rocket className="h-4 w-4" /> {busy === "publish" ? "Publication…" : "Publier"}
          </Button>
        </div>
      </header>
      {!canEdit && <p className="border-b bg-amber-50 px-4 py-2 text-sm text-amber-900">Lecture seule : seuls les administrateurs modifient les workflows.</p>}

      <div className="flex min-h-0 flex-1">
        <aside aria-label="Palette d'étapes" className="hidden w-[280px] shrink-0 flex-col gap-2 overflow-y-auto border-r bg-slate-50 p-3 md:flex">
          <p className="px-1 text-xs font-medium uppercase tracking-wide text-muted-foreground">Étapes</p>
          <p className="px-1 text-xs text-muted-foreground">Glissez une étape sur le canevas, ou cliquez pour l&apos;ajouter.</p>
          {PALETTE.map((kind) => {
            const meta = KIND_META[kind];
            const Icon = meta.icon;
            return (
              <button
                key={kind}
                type="button"
                draggable={canEdit}
                disabled={!canEdit}
                onDragStart={(e) => {
                  e.dataTransfer.setData(DRAG_TYPE, kind);
                  e.dataTransfer.effectAllowed = "move";
                }}
                onClick={() => addNode(kind)}
                className={cn("flex items-center gap-3 rounded-lg border border-l-4 bg-white p-2.5 text-left shadow-sm transition-colors hover:bg-accent disabled:opacity-60", meta.border, canEdit && "cursor-grab")}
                data-testid={`palette-${kind}`}
              >
                <span className={cn("flex h-8 w-8 shrink-0 items-center justify-center rounded-lg", meta.tint)}>
                  <Icon className="h-4 w-4" aria-hidden />
                </span>
                <span>
                  <span className="block text-sm font-semibold">{meta.label}</span>
                  <span className="block text-xs text-muted-foreground">{meta.hint}</span>
                </span>
              </button>
            );
          })}
        </aside>

        <div className="relative min-w-0 flex-1" onDrop={onDrop} onDragOver={(e) => e.preventDefault()}>
          {loading && <p className="absolute left-4 top-4 z-10 rounded-md bg-white/90 px-3 py-1.5 text-sm text-muted-foreground shadow">Chargement…</p>}
          <ReactFlow
            nodes={nodes}
            edges={edges}
            nodeTypes={nodeTypes}
            onNodesChange={onNodesChange}
            onEdgesChange={onEdgesChange}
            onConnect={onConnect}
            isValidConnection={(c) => c.source !== c.target}
            onNodeClick={(_, node) => setSelectedId(node.id)}
            onPaneClick={() => setSelectedId(null)}
            onSelectionChange={({ nodes: picked }) => setSelectedId(picked.length === 1 ? picked[0].id : null)}
            nodesDraggable={canEdit}
            nodesConnectable={canEdit}
            deleteKeyCode={canEdit ? ["Backspace", "Delete"] : null}
            fitView
            fitViewOptions={{ padding: 0.3, maxZoom: 1 }}
            proOptions={{ hideAttribution: true }}
          >
            <Background gap={20} />
            <Controls showInteractive={false} />
            <MiniMap pannable zoomable className="!hidden lg:!block" />
          </ReactFlow>
          <ConfigPanel node={selected} canEdit={canEdit} onChange={patchSelected} onDelete={deleteSelected} onClose={() => setSelectedId(null)} />
        </div>
      </div>

      {/* the JSON of the workflow: hidden unless asked for, but always in the page (to debug what the canvas saves) */}
      <div className={cn("shrink-0 space-y-2 border-t bg-white p-3", !showJson && "hidden")}>
        <Textarea
          data-testid="workflow-json"
          aria-label="JSON du workflow"
          value={showJson ? jsonDraft : currentJson}
          onChange={(e) => setJsonDraft(e.target.value)}
          readOnly={!canEdit}
          rows={10}
          spellCheck={false}
          className="font-mono text-xs"
        />
        <div className="flex gap-2">
          <Button size="sm" variant="outline" onClick={applyJson} disabled={!canEdit}>
            Appliquer le JSON au canevas
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setJsonDraft(currentJson)}>
            Recharger depuis le canevas
          </Button>
        </div>
      </div>

      <div className="pointer-events-none fixed right-4 top-16 z-50 flex w-80 max-w-[calc(100vw-2rem)] flex-col gap-2" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} role={t.kind === "error" ? "alert" : "status"} className={cn("pointer-events-auto rounded-lg border p-3 text-sm shadow-lg", TOAST_STYLE[t.kind])}>
            {t.text}
          </div>
        ))}
      </div>
    </div>
  );
}

/** The visual workflow builder: a palette, a canvas, and a settings panel. `workflowId` is a definition's id, or "new". */
export function WorkflowBuilder(props: { orgId: string; role: string; workflowId: string }) {
  return (
    <ReactFlowProvider>
      <Builder {...props} />
    </ReactFlowProvider>
  );
}
