/** Typed client for the Rihla FastAPI backend (chat) and the dashboard proxy (analytics). */

export const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

export type LanguageCode = "fr" | "en" | "ar" | "tun_ar" | "tun_lat" | "unknown";

export interface ChatResponse {
  session_id: string;
  message_id: string;
  response: string;
  language: LanguageCode;
  is_tunisian: boolean;
  intent: string;
  is_out_of_domain: boolean;
  destinations: string[];
  processing_time_ms: number;
  tool_used: string;
  tool_success: boolean;
  llm_tokens_used: number;
  /** "pending_approval" when this turn recorded a flight/hotel request that a human still has to confirm. */
  inquiry_status?: string | null;
  /** Demo persona that answered: travel | medical | realestate. */
  industry?: string;
  agent_name?: string;
}

export interface HistoryMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  intent: string | null;
  confidence: number | null;
  created_at: string;
}

export interface Inquiry {
  id: string;
  inquiry_type: string;
  status: string;
  destination: string | null;
  origin: string | null;
  departure_date: string | null;
  return_date: string | null;
  travelers: number | null;
  budget: string | null;
  language: string;
  raw_message: string;
  customer_phone: string | null;
  customer_name: string | null;
  callback_time: string | null; // free text: "demain matin", "entre 10h et 12h"
  agent_summary: string | null;
  agent_recommendation: string | null;
  approved_by: string | null;
  approved_at: string | null;
  approval_notes: string | null;
  created_at: string;
}

/** What happened to the WhatsApp confirmation sent on approval (the approval never depends on it). */
export type WhatsAppResult = "sent" | "failed" | "no_phone" | "not_configured";

export interface ApproveResult extends Inquiry {
  whatsapp: WhatsAppResult;
}

export interface VoiceToken {
  token: string;
  url: string; // the LiveKit server (wss://...)
  room: string; // = the chat session id
  identity: string;
  expires_in: number;
}

export interface Analytics {
  period_days: number;
  generated_at: string;
  pending_approvals: number;
  summary: {
    total_conversations: number;
    total_messages: number;
    automation_rate: number;
    avg_messages_per_conversation: number;
  };
  conversations_by_day: { date: string; count: number }[];
  language_distribution: { language: string; count: number }[];
  intent_distribution: { intent: string; count: number }[];
  recent_inquiries: {
    id: string;
    inquiry_type: string;
    destination: string | null;
    raw_message: string;
    created_at: string;
    status: string;
  }[];
  recent_conversations: {
    session_id: string;
    language: string;
    message_count: number;
    first_message: string;
    created_at: string;
  }[];
}

/** kind: 'network' (API unreachable), 'timeout', 'unauthorized' (not signed in or the session expired), 'conflict' (already decided) or 'http'. */
export class ApiError extends Error {
  constructor(
    public kind: "network" | "timeout" | "unauthorized" | "conflict" | "http",
    public status?: number,
    /** The API's `detail` of a refused request: a message, or the list of messages of a refused workflow graph. */
    public detail?: unknown,
  ) {
    super(`${kind}${status ? ` ${status}` : ""}`);
  }
}

/** Sent on `window` when a request is refused because the organization's plan limit is reached (429 usage_limit_exceeded). The dashboard
 * shows "Limite atteinte" with a link to the billing page; the public chat does not listen, so a customer never sees it. */
export const LIMIT_REACHED_EVENT = "rihla:limit-reached";

async function detailOf(res: Response): Promise<unknown> {
  try {
    return ((await res.json()) as { detail?: unknown }).detail;
  } catch {
    return undefined; // no JSON body: the status is all there is
  }
}

export async function request<T>(url: string, init: RequestInit = {}, timeoutMs = 45_000): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(url, { ...init, signal: controller.signal, cache: "no-store" });
    if (res.status === 401) throw new ApiError("unauthorized", 401);
    if (res.status === 409) throw new ApiError("conflict", 409);
    if (!res.ok) {
      const detail = await detailOf(res);
      if (res.status === 429 && (detail as { error?: string } | undefined)?.error === "usage_limit_exceeded" && typeof window !== "undefined") {
        window.dispatchEvent(new CustomEvent(LIMIT_REACHED_EVENT));
      }
      throw new ApiError("http", res.status, detail);
    }
    if (res.status === 204) return null as T; // no body (a removal)
    return (await res.json()) as T;
  } catch (err) {
    if (err instanceof ApiError) throw err;
    if (err instanceof DOMException && err.name === "AbortError") throw new ApiError("timeout");
    throw new ApiError("network");
  } finally {
    clearTimeout(timer);
  }
}

export const rihlaApi = {
  sendMessage: (sessionId: string, message: string, industry?: string) =>
    request<ChatResponse>(`${API_URL}/api/v1/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sessionId, message, ...(industry && industry !== "travel" ? { industry } : {}) }),
    }),

  getHistory: (sessionId: string) =>
    request<{ session_id: string; messages: HistoryMessage[] }>(
      `${API_URL}/api/v1/chat/${encodeURIComponent(sessionId)}/history`,
    ),

  /** The dashboard routes below go through this app's own /api/* routes: the session cookie (httpOnly) is sent by the
   *  browser and turned into a Bearer token on the server. A 401 means "sign in again". */
  getAnalytics: (days = 7) => request<Analytics>(`/api/analytics?days=${days}`),

  /** Inquiries waiting for a human decision, newest first. */
  listPendingApprovals: (limit = 20) => request<Inquiry[]>(`/api/inquiries?status=pending_approval&limit=${limit}`),

  pendingCount: () => request<{ pending_approvals: number }>("/api/inquiries/pending-count"),

  /** `phone` (approve only): the customer's WhatsApp number, completed or corrected by the agent.
   *  Who decided is the signed-in user: the server records it, there is nothing to send. */
  decideInquiry: <A extends "approve" | "reject">(id: string, action: A, notes: string, phone = "") =>
    request<A extends "approve" ? ApproveResult : Inquiry>(`/api/inquiries/${id}/${action}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        notes: notes || null,
        ...(action === "approve" ? { customer_phone: phone.trim() || null } : {}),
      }),
    }),

  /** Adds notes without deciding (the status stays pending_approval). */
  addInquiryNotes: (id: string, notes: string) =>
    request<Inquiry>(`/api/inquiries/${id}/status`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status: "pending_approval", notes }),
    }),

  /** A short-lived LiveKit token for the voice call. 503 = voice calls are not configured on the server. */
  getVoiceToken: (sessionId: string) =>
    request<VoiceToken>(`${API_URL}/api/v1/voice/token?session_id=${encodeURIComponent(sessionId)}`, {}, 15_000),

  healthCheck: () => request<{ status: string; db: string }>(`${API_URL}/health`, {}, 8_000),
};
