// Browser client for the agent and knowledge-base routes. Everything goes through this app's /api/org proxy: the session cookie
// (httpOnly) is turned into a Bearer token on the server.
import { API_URL, ApiError, request } from "@/lib/api";

export interface Agent {
  id: string;
  name: string;
  description: string | null;
  industry: string;
  status: "draft" | "active" | "archived";
  version_count: number;
  active_version: number | null;
  created_at: string;
}

export interface AgentVersion {
  id: string;
  agent_id: string;
  version_number: number;
  instructions: string;
  greeting: string | null;
  language_config: { primary?: string; supported?: string[] };
  tool_config: { enabled_tools?: string[] };
  memory_config: { turns?: number; rescue?: boolean };
  knowledge_base_ids: string[];
  industry_pack: string | null;
  effective_tools: string[]; // what the agent can really use: its pack's tools merged in
  published_at: string | null;
  is_published: boolean;
  created_at: string;
}

export type VersionInput = Pick<AgentVersion, "instructions" | "greeting" | "language_config" | "tool_config" | "memory_config" | "knowledge_base_ids"> & {
  industry_pack?: string | null;
};

export interface IndustryPack {
  name: string;
  display_name: string;
  description: string;
  tools: string[];
  effective_tools: string[];
  default_language: string;
}

export interface ToolInfo {
  name: string;
  description: string;
  side_effect: "none" | "read" | "write" | "external";
  timeout_seconds: number;
}

export interface KnowledgeBase {
  id: string;
  name: string;
  description: string | null;
  created_at: string;
}

export interface KnowledgeDocument {
  id: string;
  knowledge_base_id: string;
  filename: string;
  file_type: string;
  file_size_bytes: number;
  status: "pending" | "processing" | "ready" | "failed";
  error_message: string | null;
  chunk_count: number;
  created_at: string;
}

const json = (body: unknown): RequestInit => ({ method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const org = (orgId: string, path: string) => `/api/org/${orgId}/${path}`;

/** The message FastAPI gave for a refused request (422 detail), for showing in a form. */
export function problemOf(error: unknown, fallback: string): string {
  if (error instanceof ApiError && error.kind === "unauthorized") return "Votre session a expiré. Reconnectez-vous.";
  if (error instanceof ApiError && error.status === 403) return "Votre rôle ne permet pas cette action.";
  if (error instanceof ApiError && error.status === 409) return "Cette version est déjà publiée.";
  return fallback;
}

export const agentsApi = {
  listAgents: (orgId: string) => request<Agent[]>(org(orgId, "agents")),
  createAgent: (orgId: string, body: { name: string; description?: string; industry: string }) => request<Agent>(org(orgId, "agents"), json(body)),
  listVersions: (orgId: string, agentId: string) => request<AgentVersion[]>(org(orgId, `agents/${agentId}/versions`)),
  createVersion: (orgId: string, agentId: string, body: VersionInput) => request<AgentVersion>(org(orgId, `agents/${agentId}/versions`), json(body)),
  publishVersion: (orgId: string, agentId: string, versionId: string) =>
    request<AgentVersion>(org(orgId, `agents/${agentId}/versions/${versionId}/publish`), { method: "POST" }),
  listTools: (orgId: string) => request<ToolInfo[]>(org(orgId, "tools")),
  /** Public (no account): the industry packs an agent version can run. Called on the API directly, not through the session proxy. */
  listIndustryPacks: () => request<IndustryPack[]>(`${API_URL}/api/v1/industry-packs`, {}, 10_000),

  listKnowledgeBases: (orgId: string) => request<KnowledgeBase[]>(org(orgId, "knowledge-bases")),
  createKnowledgeBase: (orgId: string, body: { name: string; description?: string }) => request<KnowledgeBase>(org(orgId, "knowledge-bases"), json(body)),
  listDocuments: (orgId: string, kbId: string) => request<KnowledgeDocument[]>(org(orgId, `knowledge-bases/${kbId}/documents`)),
  uploadDocument: (orgId: string, kbId: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<KnowledgeDocument>(org(orgId, `knowledge-bases/${kbId}/documents`), { method: "POST", body: form }, 120_000);
  },
  deleteDocument: (orgId: string, kbId: string, docId: string) =>
    request<KnowledgeDocument>(org(orgId, `knowledge-bases/${kbId}/documents/${docId}`), { method: "DELETE" }),
};
