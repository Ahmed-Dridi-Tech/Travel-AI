import { Mail, MessagesSquare, Phone, Smartphone } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import type { Conversation, Priority, TaskPriority } from "@/lib/inbox-api";

export const PRIORITY_LABEL: Record<Priority, string> = { low: "Basse", normal: "Normale", high: "Haute", urgent: "Urgente" };
const PRIORITY_CLASS: Record<Priority, string> = {
  low: "border-slate-200 bg-slate-100 text-slate-700 hover:bg-slate-100",
  normal: "border-sky-200 bg-sky-100 text-sky-800 hover:bg-sky-100",
  high: "border-amber-200 bg-amber-100 text-amber-800 hover:bg-amber-100",
  urgent: "border-red-200 bg-red-100 text-red-800 hover:bg-red-100",
};

export function PriorityBadge({ priority }: { priority: Priority | TaskPriority }) {
  return <Badge className={PRIORITY_CLASS[priority as Priority] ?? PRIORITY_CLASS.normal}>{PRIORITY_LABEL[priority as Priority] ?? priority}</Badge>;
}

const CHANNEL_ICON = { chat: MessagesSquare, whatsapp: Smartphone, voice: Phone, email: Mail } as const;
const CHANNEL_LABEL = { chat: "Chat", whatsapp: "WhatsApp", voice: "Voix", email: "E-mail" } as const;

export function ChannelIcon({ channel, className = "h-4 w-4" }: { channel: Conversation["channel"]; className?: string }) {
  const Icon = CHANNEL_ICON[channel] ?? MessagesSquare;
  return <Icon className={className} aria-label={CHANNEL_LABEL[channel]} />;
}

export const displayName = (c: Pick<Conversation, "customer_name" | "customer_phone" | "customer_email">) =>
  c.customer_name || c.customer_phone || c.customer_email || "Client inconnu";

export function timeAgo(iso: string | null): string {
  if (!iso) return "";
  const seconds = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (seconds < 60) return "à l'instant";
  if (seconds < 3600) return `il y a ${Math.floor(seconds / 60)} min`;
  if (seconds < 86400) return `il y a ${Math.floor(seconds / 3600)} h`;
  return `il y a ${Math.floor(seconds / 86400)} j`;
}

export function formatDate(iso: string | null): string {
  if (!iso) return "";
  return new Date(iso).toLocaleString("fr-FR", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}

export const initials = (name: string | null | undefined) =>
  (name ?? "?").split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]!.toUpperCase()).join("") || "?";

/** The system events are stored in English (one language for the audit trail); the dashboard shows them in French. */
export function localizeEvent(content: string): string {
  return content
    .replace(/^Inquiry recorded \(reference (.+)\)$/, "Demande enregistrée (référence $1)")
    .replace(/^Assigned to (.+)$/, (_, who: string) => `Assignée à ${who.replace(/\bteam\b/g, "l'équipe").replace(/ and /g, " et ")}`)
    .replace(/^Resolved by (.+)$/, "Résolue par $1")
    .replace(/^Human agent (.+) has taken over this conversation\.$/, "$1 a pris en charge cette conversation.")
    .replace(/^The customer wrote again: conversation reopened$/, "Le client a écrit à nouveau : conversation rouverte");
}
