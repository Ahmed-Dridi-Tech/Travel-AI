// Browser client for the plan, its limits and the clinic details. Goes through this app's /api/org proxy (the session cookie becomes a
// Bearer token on the server).
import { ApiError, request } from "@/lib/api";

export interface Billing {
  plan: string;
  limits: Record<string, number>; // -1 = unlimited
  usage: Record<string, number>;
  upgrade_available: boolean;
  upgrade_to: string | null;
  upgrade_url: string; // a path of the dashboard
  plans: Record<string, Record<string, number>>;
}

export interface ClinicConfig {
  clinic_name: string | null;
  clinic_address: string | null;
  clinic_phone: string | null;
  clinic_hours: string | null;
  clinic_specialties: string | null;
}

const json = (method: string, body: unknown): RequestInit => ({ method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

export const billingApi = {
  get: (orgId: string) => request<Billing>(`/api/org/${orgId}/billing`),
};

export const clinicApi = {
  get: (orgId: string) => request<ClinicConfig>(`/api/org/${orgId}/clinic-config`),
  /** Only the fields in `changes` are sent, so only they change; an empty text clears one. */
  update: (orgId: string, changes: Partial<ClinicConfig>) => request<ClinicConfig>(`/api/org/${orgId}/clinic-config`, json("PATCH", changes)),
};

export function clinicProblem(error: unknown): string {
  if (error instanceof ApiError && error.kind === "unauthorized") return "Votre session a expiré. Reconnectez-vous.";
  if (error instanceof ApiError && error.status === 403) return "Votre rôle ne permet pas de modifier la clinique.";
  if (error instanceof ApiError && error.status === 422) return "Une valeur est trop longue ou refusée.";
  return "L'enregistrement a échoué.";
}
