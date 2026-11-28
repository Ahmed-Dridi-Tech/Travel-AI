// Browser client for the workflow routes. Everything goes through this app's /api/org proxy: the session cookie (httpOnly) is
// turned into a Bearer token on the server.
import { ApiError, request } from "@/lib/api";

export type ExecutionStatus = "running" | "waiting_human" | "completed" | "failed" | "cancelled";

export interface WorkflowDefinition {
  id: string;
  name: string;
  description: string | null;
  trigger_type: string;
  version: number;
  status: "draft" | "active" | "archived";
  definition: Record<string, unknown>;
  created_at: string;
}

export interface Execution {
  id: string;
  workflow_definition_id: string;
  workflow_name: string;
  inquiry_id: string | null;
  status: ExecutionStatus;
  current_node_id: string | null;
  step_count: number;
  error_message: string | null;
  attempt_count: number;
  started_at: string;
  completed_at: string | null;
}

export interface Step {
  id: string;
  node_id: string;
  node_type: string;
  status: "pending" | "running" | "completed" | "failed" | "skipped";
  output_data: Record<string, unknown>;
  error_message: string | null;
  attempt_count: number;
  started_at: string | null;
  completed_at: string | null;
  duration_ms: number | null;
  created_at: string;
}

export interface InquirySummary {
  id: string;
  inquiry_type: string;
  status: string;
  destination: string | null;
  departure_date: string | null;
  return_date: string | null;
  travelers: number | null;
  customer_name: string | null;
  customer_phone: string | null;
  callback_time: string | null;
  agent_summary: string | null;
  agent_recommendation: string | null;
  raw_message: string;
  created_at: string;
}

export interface Approval {
  id: string;
  execution_id: string;
  step_id: string;
  inquiry_id: string | null;
  requested_at: string;
  decided_at: string | null;
  decision: "approved" | "rejected" | null;
  notes: string | null;
  timeout_at: string | null;
}

export interface PendingApproval extends Approval {
  workflow_name: string;
  node_id: string;
  inquiry: InquirySummary | null;
}

export interface ExecutionDetail extends Execution {
  steps: Step[];
  approvals: Approval[];
  pending_approval: PendingApproval | null;
}

const base = (orgId: string) => `/api/org/${orgId}/workflows`;

/** The message to show for a refused request. */
export function workflowProblem(error: unknown, fallback: string): string {
  if (error instanceof ApiError && error.kind === "unauthorized") return "Votre session a expiré. Reconnectez-vous.";
  if (error instanceof ApiError && error.status === 403) return "Votre rôle ne permet pas cette action.";
  if (error instanceof ApiError && error.status === 409) return "Cette demande a déjà été traitée.";
  if (error instanceof ApiError && error.status === 404) return "Introuvable (déjà supprimée ou d'une autre organisation).";
  return fallback;
}

export type TriggerType = "inquiry_created" | "inquiry_approved" | "manual" | "conversation_ended" | "webhook";

export interface DefinitionInput {
  name: string;
  description?: string | null;
  trigger_type: TriggerType;
  definition: Record<string, unknown>;
}

const json = (method: string, body?: unknown): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: body === undefined ? undefined : JSON.stringify(body),
});

/** The messages of a refused workflow: the API lists every problem of a broken graph (422), one sentence each. */
export function graphProblems(error: unknown): string[] {
  if (!(error instanceof ApiError) || error.status !== 422) return [];
  const detail = error.detail;
  if (Array.isArray(detail)) return detail.map((d) => (typeof d === "string" ? d : (d as { msg?: string }).msg ?? "Valeur refusée"));
  return typeof detail === "string" ? [detail] : [];
}

export const workflowsApi = {
  listDefinitions: (orgId: string) => request<WorkflowDefinition[]>(`${base(orgId)}/definitions`),
  getDefinition: (orgId: string, id: string) => request<WorkflowDefinition>(`${base(orgId)}/definitions/${id}`),
  createDefinition: (orgId: string, body: DefinitionInput, status: "draft" | "active" = "draft") =>
    request<WorkflowDefinition>(`${base(orgId)}/definitions`, json("POST", { ...body, status })),
  /** A draft is changed in place; an active workflow comes back as a NEW draft version (a different id). */
  updateDefinition: (orgId: string, id: string, body: DefinitionInput) => request<WorkflowDefinition>(`${base(orgId)}/definitions/${id}`, json("PUT", body)),
  publishDefinition: (orgId: string, id: string) => request<WorkflowDefinition>(`${base(orgId)}/definitions/${id}/publish`, json("POST")),
  listExecutions: (orgId: string, status?: ExecutionStatus) =>
    request<Execution[]>(`${base(orgId)}/executions?limit=50${status ? `&status=${status}` : ""}`),
  getExecution: (orgId: string, id: string) => request<ExecutionDetail>(`${base(orgId)}/executions/${id}`),
  listPendingApprovals: (orgId: string) => request<PendingApproval[]>(`${base(orgId)}/approvals/pending`),
  decide: (orgId: string, approvalId: string, decision: "approved" | "rejected", notes?: string) =>
    request<Approval>(`${base(orgId)}/approvals/${approvalId}/decide`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision, notes: notes || null }),
    }),
};
