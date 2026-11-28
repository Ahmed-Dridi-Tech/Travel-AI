// The visual builder's model of a workflow, and the two conversions between it and what the API stores. No React and no browser APIs
// here, so the conversions can be run (and tested) on their own.
//
// The API stores a workflow as {"start_node": "<trigger id>", "nodes": [{"id", "type", "label", ...}]} (the shape the engine runs: see
// app/services/workflow_graph.py). Each node points at the next one by a key that depends on its type:
//   trigger / action / delay        next
//   condition                       on_true, on_false
//   human_approval                  on_approved, on_rejected, on_timeout (optional)
// A "calendar event" node of the palette is an ordinary action node whose action is create_calendar_event.
import type { Edge, Node } from "@xyflow/react";

export type NodeKind = "trigger" | "condition" | "action" | "human_approval" | "delay" | "calendar" | "end";
export type TriggerType = "inquiry_created" | "inquiry_approved" | "manual" | "conversation_ended" | "webhook";

export interface StepData extends Record<string, unknown> {
  kind: NodeKind;
  label: string;
  triggerType: TriggerType; // trigger
  field: string; // condition: the value to test, e.g. context.customer_tier
  operator: string;
  value: string;
  actionType: string; // action
  params: string; // action / calendar: the config, as JSON text
  timeoutHours: number | ""; // human_approval
  durationSeconds: number | ""; // delay
}

export type StepNode = Node<StepData, "step">;

export const TRIGGER_TYPES: { value: TriggerType; label: string }[] = [
  { value: "inquiry_created", label: "Demande enregistrée" },
  { value: "inquiry_approved", label: "Demande approuvée" },
  { value: "manual", label: "Manuel" },
  { value: "conversation_ended", label: "Conversation terminée" },
  { value: "webhook", label: "Webhook" },
];

export const OPERATORS: { value: string; label: string }[] = [
  { value: "eq", label: "est égal à" },
  { value: "ne", label: "est différent de" },
  { value: "gt", label: "est supérieur à" },
  { value: "lt", label: "est inférieur à" },
  { value: "contains", label: "contient" },
  { value: "gte", label: "est supérieur ou égal à" },
  { value: "lte", label: "est inférieur ou égal à" },
  { value: "in", label: "fait partie de" },
  { value: "not_in", label: "ne fait pas partie de" },
  { value: "exists", label: "existe" },
  { value: "not_exists", label: "n'existe pas" },
  { value: "truthy", label: "est renseigné" },
];
const NO_VALUE_OPERATORS = new Set(["exists", "not_exists", "truthy"]);
export const needsValue = (operator: string) => !NO_VALUE_OPERATORS.has(operator);

/** The actions a workflow can run, with a starting config for the textarea (what each one reads from it). */
export const ACTIONS: { value: string; label: string; hint: Record<string, unknown> }[] = [
  { value: "send_whatsapp", label: "Envoyer un WhatsApp", hint: { template: "booking_confirmed" } },
  { value: "update_inquiry_status", label: "Changer le statut de la demande", hint: { status: "approved" } },
  { value: "create_task", label: "Créer une tâche", hint: { title: "À traiter", priority: "normal" } },
  { value: "http_webhook", label: "Webhook (mis en file)", hint: { event: "inquiry.updated" } },
  { value: "create_calendar_event", label: "Créer un événement d'agenda", hint: { title: "Rendez-vous", start_in_hours: 24, duration_minutes: 30 } },
  { value: "inquiry.create", label: "Enregistrer la demande", hint: {} },
  { value: "notification.internal", label: "Notifier l'équipe", hint: { message: "Nouvelle demande" } },
  { value: "inquiry.notify_customer", label: "Prévenir le client (approuvée)", hint: {} },
  { value: "inquiry.notify_rejection", label: "Prévenir le client (refusée)", hint: {} },
];
export const CALENDAR_ACTION = "create_calendar_event";

/** What each kind of node can be connected from: handle id -> the key of the stored node. */
export const SOURCE_HANDLES: Record<NodeKind, { id: string; key: string; label: string }[]> = {
  trigger: [{ id: "next", key: "next", label: "suite" }],
  action: [{ id: "next", key: "next", label: "suite" }],
  calendar: [{ id: "next", key: "next", label: "suite" }],
  delay: [{ id: "next", key: "next", label: "suite" }],
  condition: [
    { id: "true", key: "on_true", label: "vrai" },
    { id: "false", key: "on_false", label: "faux" },
  ],
  human_approval: [
    { id: "approved", key: "on_approved", label: "approuvé" },
    { id: "rejected", key: "on_rejected", label: "refusé" },
    { id: "timeout", key: "on_timeout", label: "délai dépassé" },
  ],
  end: [],
};

const hintText = (action: string) => JSON.stringify(ACTIONS.find((a) => a.value === action)?.hint ?? {}, null, 2);
export const hintFor = hintText;

export function defaultData(kind: NodeKind): StepData {
  const base: StepData = {
    kind, label: "", triggerType: "inquiry_created", field: "", operator: "eq", value: "", actionType: "send_whatsapp", params: "{}", timeoutHours: 48, durationSeconds: 3600,
  };
  switch (kind) {
    case "trigger":
      return { ...base, label: "Déclencheur" };
    case "condition":
      return { ...base, label: "Condition", field: "context.customer_tier", value: "vip" };
    case "action":
      return { ...base, label: "Action", params: hintText("send_whatsapp") };
    case "calendar":
      return { ...base, label: "Événement d'agenda", actionType: CALENDAR_ACTION, params: hintText(CALENDAR_ACTION) };
    case "human_approval":
      return { ...base, label: "Approbation humaine" };
    case "delay":
      return { ...base, label: "Attente" };
    case "end":
      return { ...base, label: "Fin" };
  }
}

export function newNodeId(kind: NodeKind, taken: Iterable<string>): string {
  const used = new Set(taken);
  for (let n = 1; ; n++) if (!used.has(`${kind}_${n}`)) return `${kind}_${n}`;
}

// ------------------------------------------------------------------ canvas -> definition
const parseValue = (text: string): unknown => {
  const t = text.trim();
  if (t === "") return "";
  try {
    return JSON.parse(t); // numbers, true / false / null, "quoted text", [lists]
  } catch {
    return t.replace(/^'(.*)'$/, "$1");
  }
};
const showValue = (value: unknown): string => (typeof value === "string" ? value : value === undefined ? "" : JSON.stringify(value));

export interface Serialized {
  definition: Record<string, unknown>;
  triggerType: TriggerType | null;
  /** Mistakes the browser can see before asking the API (a config that is not JSON, a condition without a field). */
  problems: string[];
}

export function toDefinition(nodes: StepNode[], edges: Edge[]): Serialized {
  const problems: string[] = [];
  const out: Record<string, unknown>[] = [];
  const names = (node: StepNode) => `« ${node.data.label || node.id} »`;
  for (const node of nodes) {
    const d = node.data;
    const stored: Record<string, unknown> = { id: node.id, type: d.kind === "calendar" ? "action" : d.kind, label: d.label };
    if (d.kind === "condition") {
      if (!d.field.trim()) problems.push(`La condition ${names(node)} n'a pas de champ à tester.`);
      stored.expression = { path: d.field.trim(), op: d.operator, ...(needsValue(d.operator) ? { value: parseValue(d.value) } : {}) };
    } else if (d.kind === "action" || d.kind === "calendar") {
      stored.action = d.kind === "calendar" ? CALENDAR_ACTION : d.actionType;
      try {
        const params = d.params.trim() === "" ? {} : JSON.parse(d.params);
        if (params === null || typeof params !== "object" || Array.isArray(params)) throw new Error("not an object");
        stored.params = params;
      } catch {
        problems.push(`La configuration de ${names(node)} n'est pas un objet JSON valide.`);
      }
    } else if (d.kind === "human_approval") {
      if (d.timeoutHours !== "") stored.timeout_hours = Number(d.timeoutHours);
    } else if (d.kind === "delay") {
      stored.params = { seconds: d.durationSeconds === "" ? 0 : Number(d.durationSeconds) };
    }
    for (const edge of edges) {
      if (edge.source !== node.id) continue;
      const handle = SOURCE_HANDLES[d.kind].find((h) => h.id === (edge.sourceHandle ?? "next"));
      if (handle) stored[handle.key] = edge.target;
    }
    out.push(stored);
  }
  const trigger = nodes.find((n) => n.data.kind === "trigger");
  return {
    definition: { ...(trigger ? { start_node: trigger.id } : {}), nodes: out },
    triggerType: trigger ? trigger.data.triggerType : null,
    problems,
  };
}

// ------------------------------------------------------------------ definition -> canvas
const OPS_OF_TEXT: Record<string, string> = { "==": "eq", "!=": "ne", ">": "gt", ">=": "gte", "<": "lt", "<=": "lte", in: "in", "not in": "not_in", contains: "contains" };
const EXPRESSION = /^\s*(\S+?)\s*(==|!=|>=|<=|>|<|\bnot in\b|\bin\b|\bcontains\b)\s*(.+?)\s*$/;

/** The same renaming the API does (workflow_graph.normalize_definition) for the older shape: nodes keyed by id, with the longer key names. */
function nodeList(definition: Record<string, unknown>): Record<string, unknown>[] {
  const raw = definition.nodes;
  const list: Record<string, unknown>[] = Array.isArray(raw)
    ? (raw as Record<string, unknown>[]).map((n) => ({ ...n }))
    : raw && typeof raw === "object"
      ? Object.entries(raw as Record<string, Record<string, unknown>>).map(([id, n]) => ({ ...n, id }))
      : [];
  const ALIASES: Record<string, Record<string, string>> = {
    trigger: { next_node: "next" },
    delay: { next_node: "next" },
    action: { next_node: "next", action_type: "action" },
    condition: { true_node: "on_true", false_node: "on_false", condition_expr: "expression" },
    human_approval: { next_node: "on_approved", reject_node: "on_rejected", timeout_node: "on_timeout" },
  };
  for (const n of list) {
    for (const [long, short] of Object.entries(ALIASES[String(n.type)] ?? {})) {
      if (long in n) {
        if (!(short in n)) n[short] = n[long];
        delete n[long];
      }
    }
    if (n.type === "human_approval" && typeof n.timeout_seconds === "number" && !("timeout_hours" in n)) n.timeout_hours = n.timeout_seconds / 3600;
    if (n.type === "delay" && typeof n.delay_seconds === "number") n.params = { seconds: n.delay_seconds, ...((n.params as object) ?? {}) };
  }
  return list;
}

function dataOf(n: Record<string, unknown>): StepData | null {
  const type = String(n.type);
  const label = typeof n.label === "string" && n.label ? n.label : "";
  if (type === "trigger") return { ...defaultData("trigger"), label: label || "Déclencheur" };
  if (type === "end") return { ...defaultData("end"), label: label || "Fin" };
  if (type === "human_approval") {
    return { ...defaultData("human_approval"), label: label || "Approbation humaine", timeoutHours: typeof n.timeout_hours === "number" ? n.timeout_hours : "" };
  }
  if (type === "delay") {
    const p = (n.params ?? {}) as Record<string, number>;
    return { ...defaultData("delay"), label: label || "Attente", durationSeconds: (p.seconds ?? 0) + 60 * (p.minutes ?? 0) + 3600 * (p.hours ?? 0) };
  }
  if (type === "action") {
    const action = typeof n.action === "string" ? n.action : "send_whatsapp";
    const kind: NodeKind = action === CALENDAR_ACTION ? "calendar" : "action";
    return { ...defaultData(kind), label: label || (kind === "calendar" ? "Événement d'agenda" : "Action"), actionType: action, params: JSON.stringify(n.params ?? {}, null, 2) };
  }
  if (type === "condition") {
    const d = { ...defaultData("condition"), label: label || "Condition", field: "", value: "" };
    const e = n.expression;
    if (e && typeof e === "object") {
      const o = e as { path?: string; op?: string; value?: unknown };
      return { ...d, field: o.path ?? "", operator: o.op ?? "truthy", value: showValue(o.value) };
    }
    if (typeof e === "string") {
      const m = EXPRESSION.exec(e);
      return m ? { ...d, field: m[1], operator: OPS_OF_TEXT[m[2]] ?? "eq", value: showValue(parseValue(m[3])) } : { ...d, field: e.trim(), operator: "truthy" };
    }
    return d;
  }
  return null; // a type the builder does not know
}

export interface Loaded {
  nodes: StepNode[];
  edges: Edge[];
  triggerType: TriggerType | null;
  /** Node types the builder could not draw (they would be lost on save). */
  skipped: string[];
}

export const NODE_WIDTH = 180;
export const NODE_HEIGHT = 80;
const COLUMN = 260;
const ROW = 120;

export function fromDefinition(definition: Record<string, unknown>, triggerType?: TriggerType | null): Loaded {
  const list = nodeList(definition);
  const skipped: string[] = [];
  const byId = new Map<string, { raw: Record<string, unknown>; data: StepData }>();
  for (const raw of list) {
    const data = typeof raw.id === "string" ? dataOf(raw) : null;
    if (data && typeof raw.id === "string") byId.set(raw.id, { raw, data });
    else skipped.push(String(raw.type ?? "?"));
  }
  const edges: Edge[] = [];
  for (const [id, { raw, data }] of byId) {
    for (const handle of SOURCE_HANDLES[data.kind]) {
      const target = raw[handle.key];
      if (typeof target === "string" && byId.has(target)) {
        edges.push({ id: `${id}:${handle.id}->${target}`, source: id, sourceHandle: handle.id, target, label: data.kind === "condition" || data.kind === "human_approval" ? handle.label : undefined });
      }
    }
  }
  // left to right along the execution path: a node's column is the longest way to it from the start, so every link points rightwards
  // (a loop, which the API refuses anyway, cannot push a column past the number of nodes)
  const start = typeof definition.start_node === "string" && byId.has(definition.start_node) ? definition.start_node : [...byId].find(([, v]) => v.data.kind === "trigger")?.[0];
  const depth = new Map<string, number>();
  if (start) {
    depth.set(start, 0);
    for (let pass = 0; pass < byId.size; pass++) {
      let moved = false;
      for (const edge of edges) {
        const from = depth.get(edge.source);
        if (from !== undefined && from + 1 < byId.size && (depth.get(edge.target) ?? -1) < from + 1) {
          depth.set(edge.target, from + 1);
          moved = true;
        }
      }
      if (!moved) break;
    }
  }
  const lost = Math.max(-1, ...depth.values()) + 1; // what the start cannot reach goes in a column of its own
  const seen = new Map<number, number>();
  const nodes: StepNode[] = [];
  for (const [id, { data }] of byId) {
    const column = depth.get(id) ?? lost;
    const row = seen.get(column) ?? 0;
    seen.set(column, row + 1);
    nodes.push({ id, type: "step", position: { x: column * COLUMN, y: row * ROW }, data });
  }
  const trigger = nodes.find((n) => n.data.kind === "trigger");
  if (trigger && triggerType) trigger.data = { ...trigger.data, triggerType };
  return { nodes, edges, triggerType: trigger?.data.triggerType ?? null, skipped };
}
