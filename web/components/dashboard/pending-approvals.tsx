"use client";

import { Bell, Check, Pencil, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { ApiError, rihlaApi, type Inquiry, type WhatsAppResult } from "@/lib/api";
import { INQUIRY_TYPE_LABELS, formatPhone, shortDate, timeAgo } from "@/lib/labels";
import { notifyPendingChanged } from "@/lib/pending-events";
import { cn } from "@/lib/utils";

const REFRESH_MS = 15_000;
const AGENT_NAME_KEY = "rihla_agent_name";
const NOTES_MAX = 1000;

type Mode = "approve" | "reject" | "notes";

const COPY: Record<Mode, { title: string; hint: string; confirm: string; required: boolean; label: string }> = {
  approve: {
    title: "Approuver la demande",
    hint: "Ajoutez une note pour l'équipe (optionnel), par exemple le vol retenu.",
    confirm: "Approuver",
    required: false,
    label: "Notes",
  },
  reject: {
    title: "Rejeter la demande",
    hint: "Indiquez la raison du refus : elle reste dans le dossier.",
    confirm: "Rejeter",
    required: true,
    label: "Raison",
  },
  notes: {
    title: "Ajouter des notes",
    hint: "La demande reste en attente ; la note est enregistrée sur le dossier.",
    confirm: "Enregistrer",
    required: true,
    label: "Notes",
  },
};

function readAgentName(): string {
  try {
    return localStorage.getItem(AGENT_NAME_KEY) ?? "";
  } catch {
    return "";
  }
}

function describe(q: Inquiry): string {
  const type = INQUIRY_TYPE_LABELS[q.inquiry_type] ?? q.inquiry_type;
  const place = q.origin && q.destination ? `${q.origin} → ${q.destination}` : (q.destination ?? "destination à préciser");
  const parts = [type, place];
  if (q.departure_date) parts.push(shortDate(q.departure_date) + (q.return_date ? ` – ${shortDate(q.return_date)}` : ""));
  if (q.travelers) parts.push(`${q.travelers} pers.`);
  return parts.join(" · ");
}

function approvedMessage(whatsapp: WhatsAppResult): string {
  switch (whatsapp) {
    case "sent":
      return "Demande approuvée · confirmation WhatsApp envoyée";
    case "failed":
      return "Demande approuvée · WhatsApp non envoyé";
    case "not_configured":
      return "Demande approuvée · WhatsApp non configuré";
    default:
      return "Demande approuvée";
  }
}

function Toast({ message }: { message: { text: string; tone: "ok" | "error" } | null }) {
  if (!message) return null;
  return (
    <div
      role="status"
      aria-live="polite"
      className={cn(
        "fixed bottom-20 left-1/2 z-50 -translate-x-1/2 rounded-full px-5 py-2.5 text-sm font-medium text-white shadow-lg md:bottom-6",
        message.tone === "ok" ? "bg-slate-900" : "bg-red-600",
      )}
    >
      {message.text}
    </div>
  );
}

interface Props {
  password: string;
  onUnauthorized: () => void;
}

/** Inquiries the agent collected, waiting for a human decision. Hidden when there are none. */
export function PendingApprovals({ password, onUnauthorized }: Props) {
  const [items, setItems] = useState<Inquiry[]>([]);
  const [dialog, setDialog] = useState<{ mode: Mode; inquiry: Inquiry } | null>(null);
  const [notes, setNotes] = useState("");
  const [by, setBy] = useState("");
  const [phone, setPhone] = useState("");
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState<{ text: string; tone: "ok" | "error" } | null>(null);
  const toastTimer = useRef<ReturnType<typeof setTimeout>>();

  const say = useCallback((text: string, tone: "ok" | "error" = "ok") => {
    setToast({ text, tone });
    clearTimeout(toastTimer.current);
    toastTimer.current = setTimeout(() => setToast(null), 3500);
  }, []);

  const refresh = useCallback(async () => {
    try {
      setItems(await rihlaApi.listPendingApprovals(password));
    } catch (err) {
      if (err instanceof ApiError && err.kind === "unauthorized") onUnauthorized();
      // other failures: keep what is on screen, the next tick retries
    }
  }, [password, onUnauthorized]);

  useEffect(() => {
    refresh();
    const timer = setInterval(refresh, REFRESH_MS);
    return () => clearInterval(timer);
  }, [refresh]);

  useEffect(() => () => clearTimeout(toastTimer.current), []);

  const open = (mode: Mode, inquiry: Inquiry) => {
    setDialog({ mode, inquiry });
    setNotes(mode === "notes" ? (inquiry.approval_notes ?? "") : "");
    setBy(readAgentName());
    setPhone(inquiry.customer_phone ?? ""); // pre-filled when the customer gave a number in the chat
  };

  const submit = async () => {
    if (!dialog) return;
    const { mode, inquiry } = dialog;
    setBusy(true);
    try {
      if (mode === "notes") {
        const updated = await rihlaApi.addInquiryNotes(password, inquiry.id, notes.trim());
        setItems((prev) => prev.map((i) => (i.id === updated.id ? updated : i)));
        say("Notes enregistrées");
      } else {
        const name = by.trim();
        try {
          localStorage.setItem(AGENT_NAME_KEY, name);
        } catch {
          /* the name just will not be remembered */
        }
        if (mode === "approve") {
          const result = await rihlaApi.decideInquiry(password, inquiry.id, "approve", notes.trim(), name, phone);
          say(approvedMessage(result.whatsapp), result.whatsapp === "failed" ? "error" : "ok");
        } else {
          await rihlaApi.decideInquiry(password, inquiry.id, "reject", notes.trim(), name);
          say("Demande rejetée");
        }
        setItems((prev) => prev.filter((i) => i.id !== inquiry.id)); // the card disappears
        notifyPendingChanged();
      }
      setDialog(null);
    } catch (err) {
      if (err instanceof ApiError && err.kind === "unauthorized") return onUnauthorized();
      if (err instanceof ApiError && err.status === 422 && dialog.mode === "approve") {
        say("Numéro WhatsApp invalide (ex. +216 99 123 456)", "error"); // the dialog stays open so it can be corrected
      } else if (err instanceof ApiError && err.kind === "conflict") {
        say("Cette demande a déjà été traitée", "error");
        setDialog(null);
        refresh();
        notifyPendingChanged();
      } else {
        say("Action impossible, réessayez", "error");
      }
    } finally {
      setBusy(false);
    }
  };

  const copy = dialog ? COPY[dialog.mode] : null;
  const canSubmit = !busy && (!copy?.required || notes.trim().length > 0);

  return (
    <>
      {items.length > 0 && (
        <section aria-label="Demandes en attente" className="rounded-2xl border border-amber-300 bg-amber-50/60 p-4">
          <h2 className="mb-3 flex items-center gap-2 text-base font-semibold">
            <Bell className="h-4 w-4 text-amber-600" />
            Demandes en attente
            <Badge className="bg-primary px-2 hover:bg-primary">{items.length}</Badge>
          </h2>
          <div className="grid gap-3 lg:grid-cols-2">
            {items.map((q) => (
              <Card key={q.id} className="border-amber-200 shadow-sm">
                <CardContent className="space-y-2.5 p-4">
                  <p className="text-[15px] font-semibold leading-snug">{describe(q)}</p>
                  <p dir="auto" className="line-clamp-3 text-sm text-slate-700">
                    <span className="text-muted-foreground">Client : </span>« {q.raw_message} »
                  </p>
                  {q.agent_recommendation && (
                    <p className="text-sm">
                      <span className="text-muted-foreground">Recommandation agent : </span>
                      <span className="font-medium">{q.agent_recommendation}</span>
                    </p>
                  )}
                  <dl aria-label="Contact du client" className="grid grid-cols-1 gap-x-4 gap-y-1.5 rounded-lg bg-white/70 p-2.5 text-sm sm:grid-cols-3">
                    {[
                      ["Nom", q.customer_name],
                      ["Téléphone", q.customer_phone ? formatPhone(q.customer_phone) : null],
                      ["Meilleur moment pour appeler", q.callback_time],
                    ].map(([label, value]) => (
                      <div key={label} className="min-w-0">
                        <dt className="text-xs text-muted-foreground">{label}</dt>
                        <dd dir="auto" className={value ? "break-words font-medium" : "text-muted-foreground"}>{value ?? "—"}</dd>
                      </div>
                    ))}
                  </dl>
                  {q.agent_summary && (
                    <p className="whitespace-pre-line text-xs text-muted-foreground">
                      {q.agent_summary.split("\n").filter((line) => !line.startsWith("Contact :")).join("\n")}
                    </p>
                  )}
                  {q.approval_notes && (
                    <p className="rounded-md bg-slate-100 px-2.5 py-1.5 text-xs text-slate-700">Note : {q.approval_notes}</p>
                  )}
                  <p className="text-xs text-muted-foreground">Reçu : {timeAgo(q.created_at)}</p>
                  <div className="flex flex-wrap gap-2 pt-1">
                    <Button size="sm" className="gap-1.5 bg-emerald-600 hover:bg-emerald-700" onClick={() => open("approve", q)}>
                      <Check className="h-4 w-4" /> Approuver
                    </Button>
                    <Button size="sm" variant="outline" className="gap-1.5 border-red-300 text-red-700 hover:bg-red-50 hover:text-red-800" onClick={() => open("reject", q)}>
                      <X className="h-4 w-4" /> Rejeter
                    </Button>
                    <Button size="sm" variant="ghost" className="gap-1.5 text-muted-foreground" onClick={() => open("notes", q)}>
                      <Pencil className="h-4 w-4" /> Notes
                    </Button>
                  </div>
                </CardContent>
              </Card>
            ))}
          </div>
        </section>
      )}

      <Dialog open={dialog !== null} onOpenChange={(isOpen) => !isOpen && !busy && setDialog(null)}>
        <DialogContent className="sm:max-w-md">
          {dialog && copy && (
            <>
              <DialogHeader>
                <DialogTitle>{copy.title}</DialogTitle>
                <DialogDescription>
                  {describe(dialog.inquiry)}
                  <br />
                  {copy.hint}
                </DialogDescription>
              </DialogHeader>
              <div className="space-y-3">
                {dialog.mode !== "notes" && (
                  <div className="space-y-1.5">
                    <label htmlFor="agent-name" className="text-sm font-medium">Votre nom</label>
                    <Input id="agent-name" value={by} onChange={(e) => setBy(e.target.value)} maxLength={128} placeholder="ex. Sarra" />
                  </div>
                )}
                {dialog.mode === "approve" && (
                  <div className="space-y-1.5">
                    <label htmlFor="customer-phone" className="text-sm font-medium">
                      Numéro WhatsApp du client (optionnel)
                    </label>
                    <Input
                      id="customer-phone"
                      type="tel"
                      inputMode="tel"
                      value={phone}
                      onChange={(e) => setPhone(e.target.value)}
                      maxLength={40}
                      placeholder="+216 99 123 456"
                      dir="ltr"
                    />
                    <p className="text-xs text-muted-foreground">
                      {phone.trim()
                        ? "Une confirmation WhatsApp sera envoyée à ce numéro."
                        : "Sans numéro, aucun message n'est envoyé."}
                    </p>
                  </div>
                )}
                <div className="space-y-1.5">
                  <label htmlFor="decision-notes" className="text-sm font-medium">
                    {copy.label}
                    {copy.required ? "" : " (optionnel)"}
                  </label>
                  <Textarea
                    id="decision-notes"
                    value={notes}
                    onChange={(e) => setNotes(e.target.value)}
                    maxLength={NOTES_MAX}
                    rows={4}
                    dir="auto"
                    autoFocus
                  />
                </div>
              </div>
              <DialogFooter className="gap-2 sm:gap-0">
                <Button variant="ghost" onClick={() => setDialog(null)} disabled={busy}>
                  Annuler
                </Button>
                <Button
                  onClick={submit}
                  disabled={!canSubmit}
                  className={cn(dialog.mode === "approve" && "bg-emerald-600 hover:bg-emerald-700", dialog.mode === "reject" && "bg-red-600 hover:bg-red-700")}
                >
                  {busy ? "Envoi..." : copy.confirm}
                </Button>
              </DialogFooter>
            </>
          )}
        </DialogContent>
      </Dialog>
      <Toast message={toast} />
    </>
  );
}
