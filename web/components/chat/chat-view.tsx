"use client";

import { AlertTriangle, Globe, Plus } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { ChatInput } from "@/components/chat/chat-input";
import { MessageBubble, TypingIndicator, type ChatMessage } from "@/components/chat/message-bubble";
import { TunisiaFlag } from "@/components/tunisia-flag";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ApiError, rihlaApi, type LanguageCode } from "@/lib/api";
import { INDUSTRIES, type Industry } from "@/lib/industry";
import { SPEECH_LANG, languageLabel } from "@/lib/labels";
import { getSessionId, resetSession } from "@/lib/session";

const SUGGESTIONS = [
  "Météo à Djerba cette semaine",
  "Quel est le taux euro dinar ?",
  "Je cherche un hôtel à Sousse",
  "كيفاش الطقس في سوسة ؟",
];

function errorText(error: unknown): string {
  const kind = error instanceof ApiError ? error.kind : "network";
  if (kind === "network") return "Le serveur Rihla est injoignable. Vérifiez que l'API est démarrée, puis réessayez.";
  if (kind === "timeout") return "La réponse prend plus de temps que prévu. Veuillez réessayer dans un instant.";
  return "Service temporairement indisponible. Veuillez réessayer.";
}

let counter = 0;
const nextId = () => `m${Date.now()}-${counter++}`;

export function ChatView({ industry = "travel" }: { industry?: Industry }) {
  const agent = INDUSTRIES[industry];
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [loading, setLoading] = useState(false);
  const [language, setLanguage] = useState<LanguageCode>("unknown");
  const [avgMs, setAvgMs] = useState(3000);
  const [offline, setOffline] = useState(false);
  const bottom = useRef<HTMLDivElement>(null);

  // First load: session id from localStorage, stored history, backend health.
  useEffect(() => {
    const id = getSessionId();
    setSessionId(id);
    rihlaApi
      .getHistory(id)
      .then((history) =>
        setMessages(
          history.messages.map((m) => ({ id: m.id, role: m.role, content: m.content, time: new Date(m.created_at) })),
        ),
      )
      .catch(() => undefined); // a new session has no history; an outage shows up on the first send
    rihlaApi.healthCheck().then(() => setOffline(false), () => setOffline(true));
  }, []);

  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, loading]);

  // The voice agent stores its turns server-side: add the stored messages the chat does not show yet.
  const syncHistory = useCallback(() => {
    if (!sessionId) return;
    const id = sessionId;
    rihlaApi
      .getHistory(id)
      .then((history) =>
        setMessages((prev) => {
          const shown = new Map<string, number>();
          for (const m of prev) shown.set(`${m.role}|${m.content}`, (shown.get(`${m.role}|${m.content}`) ?? 0) + 1);
          const added: ChatMessage[] = [];
          for (const m of history.messages) {
            const key = `${m.role}|${m.content}`;
            const left = shown.get(key) ?? 0;
            if (left > 0) shown.set(key, left - 1);
            else added.push({ id: m.id, role: m.role, content: m.content, time: new Date(m.created_at) });
          }
          return added.length ? [...prev, ...added] : prev;
        }),
      )
      .catch(() => undefined);
  }, [sessionId]);

  const send = useCallback(
    async (text: string) => {
      const value = text.trim();
      if (!value || loading || !sessionId) return;
      const userId = nextId();
      setMessages((prev) => [...prev, { id: userId, role: "user", content: value, time: new Date() }]);
      setLoading(true);
      const started = performance.now();
      try {
        const reply = await rihlaApi.sendMessage(sessionId, value, industry);
        const elapsed = performance.now() - started;
        setAvgMs((prev) => Math.round(prev * 0.6 + elapsed * 0.4)); // the "~Ns" estimate learns from real replies
        setLanguage(reply.language);
        setOffline(false);
        setMessages((prev) => [
          ...prev.map((m) => (m.id === userId ? { ...m, language: reply.language } : m)),
          {
            id: reply.message_id, role: "assistant", content: reply.response, time: new Date(), language: reply.language,
            pendingApproval: reply.inquiry_status === "pending_approval",
          },
        ]);
      } catch (error) {
        setOffline(error instanceof ApiError && error.kind === "network");
        setMessages((prev) => [
          ...prev,
          { id: nextId(), role: "assistant", content: errorText(error), time: new Date(), error: true },
        ]);
      } finally {
        setLoading(false);
      }
    },
    [loading, sessionId, industry],
  );

  const newConversation = () => {
    setSessionId(resetSession());
    setMessages([]);
    setLanguage("unknown");
  };

  return (
    <div className="flex h-full flex-col">
      <header className="flex shrink-0 items-center justify-between border-b bg-white/90 px-4 py-3 backdrop-blur md:px-6">
        <div className="flex items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-primary text-lg font-bold text-primary-foreground shadow-sm md:hidden">
            {agent.name[0]}
          </div>
          <div className="leading-tight">
            <h1 className="flex items-center gap-1.5 text-base font-semibold tracking-tight">
              {agent.name} <TunisiaFlag className="h-3 w-[18px]" />
            </h1>
            <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
              <span className={`h-1.5 w-1.5 rounded-full ${offline ? "bg-red-500" : "bg-emerald-500"}`} />
              {offline ? "Hors ligne" : "En ligne"}
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Badge variant="outline" className="gap-1 font-medium" title="Langue détectée">
            <Globe className="h-3 w-3" />
            {language === "unknown" ? "Auto" : languageLabel(language)}
          </Badge>
          <Button variant="ghost" size="sm" onClick={newConversation} className="gap-1 text-muted-foreground">
            <Plus className="h-4 w-4" />
            <span className="hidden sm:inline">Nouvelle conversation</span>
          </Button>
        </div>
      </header>

      {offline && (
        <div className="flex items-center gap-2 border-b border-red-200 bg-red-50 px-4 py-2 text-sm text-red-800">
          <AlertTriangle className="h-4 w-4 shrink-0" />
          Le serveur Rihla est injoignable pour le moment.
        </div>
      )}

      <div className="min-h-0 flex-1 overflow-y-auto px-3 py-4 md:px-6">
        <div className="mx-auto flex max-w-3xl flex-col gap-4">
          {messages.length === 0 && !loading && (
            <div className="flex flex-col items-center px-4 pb-4 pt-10 text-center md:pt-16">
              <div className="mb-4 flex h-16 w-16 items-center justify-center rounded-2xl bg-primary text-3xl font-bold text-primary-foreground shadow-md">
                {agent.name[0]}
              </div>
              <h2 className="text-xl font-semibold tracking-tight">{agent.welcome}</h2>
              <p className="mt-1.5 max-w-sm text-balance text-sm text-muted-foreground">
                {agent.tagline}
              </p>
              <div className="mt-6 flex max-w-lg flex-wrap justify-center gap-2">
                {SUGGESTIONS.map((s) => (
                  <button
                    key={s}
                    onClick={() => send(s)}
                    dir="auto"
                    className="rounded-full border bg-white px-3.5 py-1.5 text-sm text-foreground shadow-sm transition-colors hover:border-primary/40 hover:bg-primary/5"
                  >
                    {s}
                  </button>
                ))}
              </div>
            </div>
          )}
          {messages.map((m) => (
            <MessageBubble key={m.id} message={m} />
          ))}
          {loading && <TypingIndicator estimateSeconds={Math.max(1, Math.round(avgMs / 1000))} />}
          <div ref={bottom} />
        </div>
      </div>

      <ChatInput
        disabled={loading || !sessionId}
        speechLang={SPEECH_LANG[language]}
        sessionId={sessionId}
        onSend={send}
        onVoiceActivity={syncHistory}
      />
    </div>
  );
}
