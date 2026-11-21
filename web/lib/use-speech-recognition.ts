"use client";

import { useCallback, useEffect, useRef, useState } from "react";

// Minimal typing for the (still vendor-prefixed) Web Speech API.
interface SpeechRecognitionResultLike {
  isFinal: boolean;
  0: { transcript: string };
}
interface SpeechRecognitionEventLike {
  resultIndex: number;
  results: ArrayLike<SpeechRecognitionResultLike>;
}
interface SpeechRecognitionLike {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  onresult: ((event: SpeechRecognitionEventLike) => void) | null;
  onerror: ((event: { error: string }) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
}
type RecognitionCtor = new () => SpeechRecognitionLike;

function getCtor(): RecognitionCtor | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as { SpeechRecognition?: RecognitionCtor; webkitSpeechRecognition?: RecognitionCtor };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null; // Safari only has the webkit prefix
}

export interface UseSpeechRecognition {
  supported: boolean;
  listening: boolean;
  /** Live (interim) text while the user is still speaking. */
  interim: string;
  error: string | null;
  start: (lang: string) => void;
  stop: () => void;
}

/**
 * Browser speech-to-text. Recognition ends by itself after a pause (non-continuous mode);
 * `onFinal` then receives the full transcript, which the caller sends as a message.
 */
export function useSpeechRecognition(onFinal: (text: string) => void): UseSpeechRecognition {
  const [supported, setSupported] = useState(false);
  const [listening, setListening] = useState(false);
  const [interim, setInterim] = useState("");
  const [error, setError] = useState<string | null>(null);
  const recognition = useRef<SpeechRecognitionLike | null>(null);
  const transcript = useRef("");
  const onFinalRef = useRef(onFinal);
  onFinalRef.current = onFinal;

  useEffect(() => {
    setSupported(getCtor() !== null);
    return () => recognition.current?.abort();
  }, []);

  const start = useCallback((lang: string) => {
    const Ctor = getCtor();
    if (!Ctor || recognition.current) return;
    const rec = new Ctor();
    rec.lang = lang;
    rec.interimResults = true;
    rec.continuous = false;
    transcript.current = "";
    setError(null);
    setInterim("");
    rec.onresult = (event) => {
      let text = "";
      for (let i = 0; i < event.results.length; i++) text += event.results[i][0].transcript;
      transcript.current = text.trim();
      setInterim(transcript.current);
    };
    rec.onerror = (event) => {
      if (event.error === "not-allowed" || event.error === "service-not-allowed") {
        setError("Micro refusé : autorisez-le dans le navigateur.");
      } else if (event.error === "no-speech") {
        setError("Je n'ai rien entendu, réessayez.");
      } else if (event.error !== "aborted") {
        setError("La reconnaissance vocale a échoué, utilisez le texte.");
      }
    };
    rec.onend = () => {
      recognition.current = null;
      setListening(false);
      setInterim("");
      const text = transcript.current;
      transcript.current = "";
      if (text) onFinalRef.current(text);
    };
    recognition.current = rec;
    try {
      rec.start();
      setListening(true);
    } catch {
      recognition.current = null;
      setError("Impossible de démarrer le micro.");
    }
  }, []);

  const stop = useCallback(() => recognition.current?.stop(), []);

  return { supported, listening, interim, error, start, stop };
}
