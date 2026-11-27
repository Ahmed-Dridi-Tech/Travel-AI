"use client";

import { Lock, Loader2, Send } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { formatDate, localizeEvent } from "@/components/inbox/inbox-ui";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import type { InboxMessage } from "@/lib/inbox-api";
import { RichText } from "@/lib/rich-text";
import { cn } from "@/lib/utils";

/** One line of the thread: the customer on the left, agents and the AI on the right, events centred, internal notes in yellow. */
function Bubble({ message }: { message: InboxMessage }) {
  if (message.sender_type === "system") {
    return (
      <p className="mx-auto max-w-[85%] text-center text-xs italic text-muted-foreground" data-kind="system">
        {localizeEvent(message.content)} · {formatDate(message.created_at)}
      </p>
    );
  }
  const mine = message.sender_type !== "customer";
  const label = message.sender_type === "ai" ? "Assistant Rihla" : message.sender_type === "agent" ? message.sender_name || "Agent" : "Client";
  return (
    <div className={cn("flex flex-col", mine ? "items-end" : "items-start")} data-kind={message.is_internal ? "note" : message.sender_type}>
      <div
        className={cn(
          "max-w-[85%] break-words rounded-2xl px-3.5 py-2 text-sm",
          message.sender_type !== "ai" && "whitespace-pre-wrap", // line breaks of what a person typed; the AI's text goes through RichText
          message.is_internal
            ? "rounded-br-sm border border-yellow-300 bg-yellow-100 text-yellow-950"
            : message.sender_type === "customer"
              ? "rounded-bl-sm border bg-white"
              : message.sender_type === "ai"
                ? "rounded-br-sm bg-slate-200 text-slate-900"
                : "rounded-br-sm bg-primary text-primary-foreground",
        )}
        dir="auto"
      >
        {message.is_internal && (
          <span className="mb-1 flex items-center gap-1 text-[11px] font-semibold uppercase tracking-wide text-yellow-800">
            <Lock className="h-3 w-3" aria-hidden /> Note interne
          </span>
        )}
        {message.sender_type === "ai" ? <RichText text={message.content} /> : message.content}
      </div>
      <span className="mt-0.5 px-1 text-[11px] text-muted-foreground">
        {label} · {formatDate(message.created_at)}
      </span>
    </div>
  );
}

export function Thread({ messages }: { messages: InboxMessage[] }) {
  const end = useRef<HTMLDivElement>(null);
  const count = messages.length;
  useEffect(() => {
    end.current?.scrollIntoView({ block: "end" });
  }, [count]);
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto bg-slate-50 px-4 py-4" role="log" aria-label="Fil de la conversation">
      {messages.length === 0 && <p className="m-auto text-sm text-muted-foreground">Aucun message.</p>}
      {messages.map((m) => (
        <Bubble key={m.id} message={m} />
      ))}
      <div ref={end} />
    </div>
  );
}

/** The compose box: a reply, or an internal note (the toggle). Ctrl+Enter sends. */
export function Compose({ disabled, onSend }: { disabled: boolean; onSend: (content: string, internal: boolean) => Promise<void> }) {
  const [text, setText] = useState("");
  const [internal, setInternal] = useState(false);
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    const content = text.trim();
    if (!content || busy || disabled) return;
    setBusy(true);
    try {
      await onSend(content, internal);
      setText("");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className={cn("space-y-2 border-t px-4 py-3", internal ? "bg-yellow-50" : "bg-white")}>
      <Textarea
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) void submit();
        }}
        placeholder={internal ? "Note interne (visible par l'équipe seulement)…" : "Écrire une réponse…"}
        aria-label={internal ? "Note interne" : "Réponse"}
        rows={2}
        maxLength={10000}
        disabled={disabled}
        dir="auto"
        className={cn("resize-none", internal && "border-yellow-300 bg-yellow-50")}
      />
      <div className="flex items-center justify-between gap-2">
        <label className="flex cursor-pointer items-center gap-2 text-sm">
          <input type="checkbox" checked={internal} onChange={(e) => setInternal(e.target.checked)} className="h-4 w-4 accent-yellow-600" disabled={disabled} />
          <Lock className="h-3.5 w-3.5 text-yellow-700" aria-hidden /> Note interne
        </label>
        <Button size="sm" onClick={submit} disabled={disabled || busy || !text.trim()} className="gap-1.5">
          {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />} {internal ? "Ajouter la note" : "Envoyer"}
        </Button>
      </div>
      {!internal && <p className="text-xs text-muted-foreground">La réponse est enregistrée dans la conversation. L&apos;envoi au client arrivera avec les canaux (WhatsApp).</p>}
    </div>
  );
}
