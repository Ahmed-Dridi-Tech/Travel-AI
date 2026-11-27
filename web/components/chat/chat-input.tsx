"use client";

import { Loader2, Mic, PhoneOff, Send, Square } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { canUseMicrophone, useLiveKitCall, type CallStatus } from "@/lib/use-livekit-call";
import { useSpeechRecognition } from "@/lib/use-speech-recognition";
import { cn } from "@/lib/utils";

const MAX_LENGTH = 1000; // the API rejects longer messages

/** "livekit" (default): the mic button starts a voice call with the agent. "webspeech": browser speech recognition only. */
const VOICE_MODE = process.env.NEXT_PUBLIC_VOICE_MODE === "webspeech" ? "webspeech" : "livekit";

const STATUS_LABEL: Record<Exclude<CallStatus, "idle" | "error">, string> = {
  connecting: "Connexion à Rihla…",
  connected: "Connecté · Rihla arrive…",
  listening: "Rihla vous écoute",
  speaking: "Rihla parle…",
};

interface Props {
  disabled: boolean;
  speechLang: string;
  sessionId: string | null;
  onSend: (text: string) => void;
  /** The voice agent stores its turns server-side: the chat reloads them when this fires. */
  onVoiceActivity?: () => void;
}

export function ChatInput({ disabled, speechLang, sessionId, onSend, onVoiceActivity }: Props) {
  const [text, setText] = useState("");
  const [fallbackNote, setFallbackNote] = useState<string | null>(null);
  // Speech recognition ends by itself after a pause; the transcript is then sent straight away.
  const speech = useSpeechRecognition((transcript) => onSend(transcript.slice(0, MAX_LENGTH)));
  const call = useLiveKitCall(sessionId, onVoiceActivity);
  // Browser capabilities are only known on the client: reading them during the first render would not match the server HTML.
  const [canMic, setCanMic] = useState(true);
  useEffect(() => setCanMic(canUseMicrophone()), []);

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    const value = text.trim();
    if (!value || disabled) return;
    onSend(value);
    setText("");
  };

  const startWebSpeech = (note: string | null) => {
    setFallbackNote(note);
    speech.start(speechLang);
  };

  const toggleMic = async () => {
    if (VOICE_MODE === "webspeech") return speech.listening ? speech.stop() : startWebSpeech(null);
    if (call.active) return call.stop();
    if (speech.listening) return speech.stop();
    setFallbackNote(null);
    if (!canMic) return startWebSpeech("Appel vocal indisponible sur ce navigateur : reconnaissance vocale simple.");
    const result = await call.start();
    if (result === "unavailable") startWebSpeech("Appel vocal non configuré : reconnaissance vocale simple.");
  };

  const calling = VOICE_MODE === "livekit" && call.active;
  const busy = speech.listening || calling;
  const micUsable = VOICE_MODE === "livekit" ? canMic || speech.supported : speech.supported;
  const shownText = speech.listening ? speech.interim : text;
  const statusText = calling ? STATUS_LABEL[call.status as keyof typeof STATUS_LABEL] : null;
  const hint = call.error ?? fallbackNote ?? (!micUsable ? "Micro non supporté par ce navigateur — utilisez le texte." : speech.error);

  const label = calling ? "Raccrocher" : speech.listening ? "Arrêter l'enregistrement" : VOICE_MODE === "livekit" ? "Appeler Rihla" : "Parler";
  const Icon = call.status === "connecting" ? Loader2 : calling ? PhoneOff : speech.listening ? Square : Mic;

  return (
    <div className="border-t bg-white/90 px-3 pb-3 pt-2 backdrop-blur md:px-6">
      {statusText && (
        <div
          role="status"
          aria-live="polite"
          data-call-status={call.status}
          className="mx-auto mb-2 flex max-w-3xl items-center gap-2 rounded-full bg-primary/10 px-3 py-1.5 text-sm font-medium text-primary"
        >
          <span
            className={cn(
              "h-2 w-2 rounded-full",
              call.status === "speaking" ? "animate-pulse bg-emerald-500" : call.status === "listening" ? "bg-red-500" : "animate-pulse bg-amber-500",
            )}
            aria-hidden
          />
          {statusText}
        </div>
      )}
      <form onSubmit={submit} className="mx-auto flex max-w-3xl items-center gap-2">
        <Input
          value={shownText}
          onChange={(e) => setText(e.target.value)}
          readOnly={speech.listening}
          maxLength={MAX_LENGTH}
          dir="auto"
          placeholder={speech.listening ? "Je vous écoute..." : "Écrivez votre message..."}
          aria-label="Votre message"
          className="h-11 rounded-full bg-slate-50 px-4 text-[15px]"
        />
        <div className="relative">
          {busy && <span className="absolute inset-0 animate-ping rounded-full bg-primary/40" aria-hidden />}
          <Button
            type="button"
            size="icon"
            variant={busy ? "default" : "outline"}
            onClick={toggleMic}
            disabled={!micUsable || !sessionId || (disabled && !busy) || call.status === "connecting"}
            aria-label={label}
            aria-pressed={busy}
            title={micUsable ? label : "Utilisez le texte"}
            className={cn("relative h-11 w-11 shrink-0 rounded-full", busy && "animate-pulse", calling && "bg-red-600 hover:bg-red-600/90")}
          >
            <Icon className={cn("h-5 w-5", call.status === "connecting" && "animate-spin", speech.listening && "h-4 w-4 fill-current")} />
          </Button>
        </div>
        <Button
          type="submit"
          size="icon"
          disabled={disabled || !text.trim() || speech.listening}
          aria-label="Envoyer"
          className="h-11 w-11 shrink-0 rounded-full"
        >
          <Send className="h-[18px] w-[18px]" />
        </Button>
      </form>
      {hint && <p className="mx-auto mt-1.5 max-w-3xl px-2 text-xs text-muted-foreground">{hint}</p>}
    </div>
  );
}
