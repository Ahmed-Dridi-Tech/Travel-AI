import type { LanguageCode } from "@/lib/api";

export const LANGUAGE_LABELS: Record<string, string> = {
  fr: "Français",
  en: "English",
  ar: "العربية",
  tun_ar: "تونسي",
  tun_lat: "Tounsi",
  unknown: "—",
};

/** Recognition language for the browser's SpeechRecognition, from the last detected language. */
export const SPEECH_LANG: Record<LanguageCode, string> = {
  fr: "fr-FR",
  en: "en-US",
  ar: "ar-TN",
  tun_ar: "ar-TN",
  tun_lat: "fr-FR", // Rihla answers Tunisian Latin in French
  unknown: "fr-FR",
};

export const INQUIRY_TYPE_LABELS: Record<string, string> = {
  flight: "✈️ Vol",
  hotel: "🏨 Hôtel",
  package: "📦 Forfait",
  other: "Autre",
};

export const INQUIRY_STATUS_LABELS: Record<string, string> = {
  pending_approval: "En attente",
  approved: "Approuvée",
  rejected: "Rejetée",
  pending: "À traiter",
  handled: "Traitée",
  closed: "Clôturée",
};

export const INTENT_LABELS: Record<string, string> = {
  weather: "Météo",
  currency: "Change",
  destination: "Destination",
  flight_inquiry: "Vol",
  hotel_inquiry: "Hôtel",
  travel_faq: "FAQ voyage",
  smalltalk: "Conversation",
  out_of_domain: "Hors sujet",
};

export function languageLabel(code: string): string {
  return LANGUAGE_LABELS[code] ?? code;
}

export function formatTime(date: Date): string {
  return date.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
}

export function formatDateTime(iso: string): string {
  const date = new Date(iso);
  return `${date.toLocaleDateString("fr-FR", { day: "2-digit", month: "2-digit" })} ${formatTime(date)}`;
}

/** True when the text is mostly Arabic script (right-to-left). */
export function isArabic(text: string): boolean {
  const letters = text.match(/\p{L}/gu) ?? [];
  if (letters.length === 0) return false;
  const arabic = letters.filter((c) => /[؀-ۿ]/.test(c)).length;
  return arabic / letters.length > 0.5;
}

/** "+21699123456" -> "+216 99 123 456" (other countries are shown as stored). */
export function formatPhone(e164: string): string {
  const tn = /^\+216(\d{2})(\d{3})(\d{3})$/.exec(e164);
  return tn ? `+216 ${tn[1]} ${tn[2]} ${tn[3]}` : e164;
}

/** "il y a 5 min" style age of an ISO timestamp. */
export function timeAgo(iso: string, now: Date = new Date()): string {
  const seconds = Math.max(0, Math.round((now.getTime() - new Date(iso).getTime()) / 1000));
  if (seconds < 60) return "à l'instant";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `il y a ${minutes} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `il y a ${hours} h`;
  return `il y a ${Math.floor(hours / 24)} j`;
}

/** "2026-12-20" -> "20 déc" */
export function shortDate(iso: string): string {
  return new Date(`${iso}T00:00:00`).toLocaleDateString("fr-FR", { day: "numeric", month: "short" }).replace(".", "");
}
