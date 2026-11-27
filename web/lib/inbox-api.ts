// Browser client for the inbox: conversations, teams, tasks and the people they can be given to. Everything goes through this app's /api/org
// proxy: the session cookie (httpOnly) is turned into a Bearer token on the server.
import { ApiError, request } from "@/lib/api";

export type ConversationStatus = "open" | "assigned" | "pending" | "resolved" | "closed";
export type Priority = "low" | "normal" | "high" | "urgent";
export type TaskStatus = "open" | "in_progress" | "done" | "cancelled";
export type TaskPriority = "low" | "normal" | "high";

export interface MessagePreview {
  sender_type: "customer" | "agent" | "ai" | "system";
  content: string;
  is_internal: boolean;
}

export interface Conversation {
  id: string;
  channel: "chat" | "whatsapp" | "voice" | "email";
  status: ConversationStatus;
  priority: Priority;
  inquiry_id: string | null;
  assigned_to_user_id: string | null;
  assigned_to_user_name: string | null;
  assigned_to_team_id: string | null;
  assigned_to_team_name: string | null;
  subject: string | null;
  customer_name: string | null;
  customer_phone: string | null;
  customer_email: string | null;
  last_message_at: string | null;
  resolved_at: string | null;
  ai_paused: boolean;
  tags: string[];
  created_at: string;
  last_message: MessagePreview | null;
}

export interface ConversationPage {
  items: Conversation[];
  total: number;
  page: number;
  page_size: number;
}

export interface InboxMessage {
  id: string;
  sender_type: "customer" | "agent" | "ai" | "system";
  sender_user_id: string | null;
  sender_name: string | null;
  content: string;
  content_type: string;
  is_internal: boolean;
  metadata: Record<string, unknown>;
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
  agent_recommendation: string | null;
}

export interface ConversationDetail extends Conversation {
  messages: InboxMessage[];
  inquiry: InquirySummary | null;
}

export interface Assignee {
  id: string;
  full_name: string | null;
  email: string;
  role: string;
}

export interface Team {
  id: string;
  name: string;
  description: string | null;
  color: string;
  is_active: boolean;
  members: { id: string; full_name: string | null; email: string }[];
}

export interface Task {
  id: string;
  conversation_id: string | null;
  inquiry_id: string | null;
  assigned_to_user_id: string | null;
  assigned_to_user_name: string | null;
  source: "user" | "workflow";
  title: string;
  description: string | null;
  status: TaskStatus;
  priority: TaskPriority;
  due_at: string | null;
  completed_at: string | null;
  created_at: string;
}

export interface TaskInput {
  title: string;
  description?: string | null;
  priority?: TaskPriority;
  assigned_to_user_id?: string | null;
  conversation_id?: string | null;
  due_at?: string | null;
}

const base = (orgId: string) => `/api/org/${orgId}`;
const send = (method: string, body?: unknown): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: body === undefined ? undefined : JSON.stringify(body),
});

/** The message to show for a refused request. */
export function inboxProblem(error: unknown, fallback: string): string {
  if (error instanceof ApiError && error.kind === "unauthorized") return "Votre session a expiré. Reconnectez-vous.";
  if (error instanceof ApiError && error.status === 403) return "Votre rôle ne permet pas cette action.";
  if (error instanceof ApiError && error.status === 409) return "Cette action n'est plus possible (déjà faite ou conversation terminée).";
  if (error instanceof ApiError && error.status === 404) return "Introuvable.";
  if (error instanceof ApiError && error.status === 422) return "Valeur refusée : vérifiez le formulaire.";
  return fallback;
}

export const inboxApi = {
  listConversations: (orgId: string, status: ConversationStatus | "all", search = "") =>
    request<ConversationPage>(
      `${base(orgId)}/conversations?status=${status}&page_size=50${search.trim() ? `&search=${encodeURIComponent(search.trim())}` : ""}`,
    ),
  getConversation: (orgId: string, id: string) => request<ConversationDetail>(`${base(orgId)}/conversations/${id}`),
  assign: (orgId: string, id: string, body: { user_id?: string | null; team_id?: string | null }) =>
    request<Conversation>(`${base(orgId)}/conversations/${id}/assign`, send("POST", body)),
  sendMessage: (orgId: string, id: string, content: string, isInternal: boolean) =>
    request<InboxMessage>(`${base(orgId)}/conversations/${id}/messages`, send("POST", { content, is_internal: isInternal })),
  resolve: (orgId: string, id: string) => request<Conversation>(`${base(orgId)}/conversations/${id}/resolve`, send("POST")),
  resumeAi: (orgId: string, id: string) => request<Conversation>(`${base(orgId)}/conversations/${id}/resume-ai`, send("POST")),
  takeover: (orgId: string, id: string) => request<Conversation>(`${base(orgId)}/conversations/${id}/takeover`, send("POST")),
  setPriority: (orgId: string, id: string, priority: Priority) =>
    request<Conversation>(`${base(orgId)}/conversations/${id}/priority`, send("PATCH", { priority })),
  assignees: (orgId: string) => request<Assignee[]>(`${base(orgId)}/assignees`),

  listTeams: (orgId: string) => request<Team[]>(`${base(orgId)}/teams?include_inactive=true`),
  createTeam: (orgId: string, body: { name: string; description?: string; color?: string }) => request<Team>(`${base(orgId)}/teams`, send("POST", body)),
  updateTeam: (orgId: string, id: string, body: Partial<Pick<Team, "name" | "description" | "color" | "is_active">>) =>
    request<Team>(`${base(orgId)}/teams/${id}`, send("PATCH", body)),
  addTeamMember: (orgId: string, id: string, userId: string) => request<Team>(`${base(orgId)}/teams/${id}/members`, send("POST", { user_id: userId })),
  removeTeamMember: (orgId: string, id: string, userId: string) =>
    request<null>(`${base(orgId)}/teams/${id}/members/${userId}`, { method: "DELETE" }),

  listTasks: (orgId: string) => request<{ items: Task[]; total: number }>(`${base(orgId)}/tasks?page_size=100`),
  createTask: (orgId: string, body: TaskInput) => request<Task>(`${base(orgId)}/tasks`, send("POST", body)),
  updateTask: (orgId: string, id: string, body: Partial<TaskInput> & { status?: TaskStatus }) => request<Task>(`${base(orgId)}/tasks/${id}`, send("PATCH", body)),
  completeTask: (orgId: string, id: string) => request<Task>(`${base(orgId)}/tasks/${id}/complete`, send("POST")),
};
