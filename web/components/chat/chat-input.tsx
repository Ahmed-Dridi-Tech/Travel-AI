"use client";

import { Mic, Send, Square } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useSpeechRecognition } from "@/lib/use-speech-recognition";
import { cn } from "@/lib/utils";

const MAX_LENGTH = 1000; // the API rejects longer messages

interface Props {
  disabled: boolean;
  speechLang: string;
  onSend: (text: string) => void;
}

export function ChatInput({ disabled, speechLang, onSend }: Props) {
  const [text, setText] = useState("");
  // Speech recognition ends by itself after a pause; the transcript is then sent straight away.
  const speech = useSpeechRecognition((transcript) => onSend(transcript.slice(0, MAX_LENGTH)));

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    const value = text.trim();
    if (!value || disabled) return;
    onSend(value);
    setText("");
  };

  const toggleMic = () => (speech.listening ? speech.stop() : speech.start(speechLang));
  const shownText = speech.listening ? speech.interim : text;
  const hint = !speech.supported
    ? "Micro non supporté par ce navigateur — utilisez le texte."
    : speech.error;

  return (
    <div className="border-t bg-white/90 px-3 pb-3 pt-2 backdrop-blur md:px-6">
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
          {speech.listening && (
            <span className="absolute inset-0 animate-ping rounded-full bg-primary/40" aria-hidden />
          )}
          <Button
            type="button"
            size="icon"
            variant={speech.listening ? "default" : "outline"}
            onClick={toggleMic}
            disabled={!speech.supported || (disabled && !speech.listening)}
            aria-label={speech.listening ? "Arrêter l'enregistrement" : "Parler"}
            title={speech.supported ? undefined : "Utilisez le texte"}
            className={cn("relative h-11 w-11 shrink-0 rounded-full", speech.listening && "animate-pulse")}
          >
            {speech.listening ? <Square className="h-4 w-4 fill-current" /> : <Mic className="h-5 w-5" />}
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
