"use client";

import type { Room } from "livekit-client";
import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, rihlaApi } from "@/lib/api";

/** idle -> connecting -> connected (in the room, waiting for Rihla) -> listening <-> speaking; error until the next try. */
export type CallStatus = "idle" | "connecting" | "connected" | "listening" | "speaking" | "error";

/** "started"; "unavailable" = voice is not configured on the server (the caller falls back to Web Speech); "failed". */
export type StartResult = "started" | "unavailable" | "failed";

export interface UseLiveKitCall {
  status: CallStatus;
  error: string | null;
  /** True from the click until the call is over (connecting included). */
  active: boolean;
  start: () => Promise<StartResult>;
  stop: () => void;
}

const TURN_REFRESH_DELAY_MS = 800;

/** Can this browser capture a microphone at all? (needs https or localhost) */
export function canUseMicrophone(): boolean {
  return typeof navigator !== "undefined" && !!navigator.mediaDevices?.getUserMedia;
}

/**
 * A voice call with the Rihla agent over LiveKit: the browser publishes the microphone and plays the agent's voice.
 * The room is named after the chat session, so the agent answers inside the same conversation as the typed messages;
 * `onTurn` fires when the agent starts and stops speaking, to refresh the chat from the server (the agent stores each turn).
 */
export function useLiveKitCall(sessionId: string | null, onTurn?: () => void): UseLiveKitCall {
  const [status, setStatus] = useState<CallStatus>("idle");
  const [error, setError] = useState<string | null>(null);
  const room = useRef<Room | null>(null);
  const audioElements = useRef<HTMLMediaElement[]>([]);
  const stopping = useRef(false);
  const onTurnRef = useRef(onTurn);
  onTurnRef.current = onTurn;
  const turnTimer = useRef<ReturnType<typeof setTimeout>>();

  const cleanup = useCallback(() => {
    clearTimeout(turnTimer.current);
    audioElements.current.forEach((el) => {
      el.pause();
      el.srcObject = null;
      el.remove();
    });
    audioElements.current = [];
    room.current = null;
  }, []);

  const stop = useCallback(() => {
    const current = room.current;
    stopping.current = true;
    cleanup();
    current?.disconnect();
    setStatus("idle");
    setError(null);
    onTurnRef.current?.(); // the last turn may not have been shown yet
  }, [cleanup]);

  const start = useCallback(async (): Promise<StartResult> => {
    if (!sessionId || room.current) return "failed";
    stopping.current = false;
    setError(null);
    setStatus("connecting");

    const fail = (message: string): StartResult => {
      const current = room.current;
      cleanup();
      current?.disconnect();
      setStatus("error");
      setError(message);
      return "failed";
    };

    // The SDK downloads while the token is requested: the two no longer add up.
    const sdk = import("livekit-client");
    sdk.catch(() => undefined); // a failure is handled below, where it is awaited
    let credentials;
    try {
      credentials = await rihlaApi.getVoiceToken(sessionId);
    } catch (err) {
      if (err instanceof ApiError && err.status === 503) {
        setStatus("idle");
        return "unavailable"; // voice calls are not set up on the server
      }
      if (err instanceof ApiError && err.status === 429) return fail("Trop d'appels vocaux, réessayez dans une minute.");
      return fail("Appel vocal indisponible pour le moment. Utilisez le texte.");
    }

    try {
      const { Room, RoomEvent, Track, ParticipantKind } = await sdk; // loaded on demand: only needed once someone starts a call
      const next = new Room({ adaptiveStream: true, dynacast: true });
      room.current = next;
      const isAgent = (p: { kind: unknown; identity: string }) => p.kind === ParticipantKind.AGENT || p.identity.startsWith("agent-");

      let agentHere = false;
      let agentSpeaking = false;
      const refresh = () => {
        if (stopping.current || room.current !== next) return;
        setStatus(!agentHere ? "connected" : agentSpeaking ? "speaking" : "listening");
      };

      next
        .on(RoomEvent.TrackSubscribed, (track) => {
          if (track.kind !== Track.Kind.Audio) return;
          const el = track.attach(); // an <audio> element playing the agent's voice
          el.style.display = "none";
          document.body.appendChild(el);
          audioElements.current.push(el);
        })
        .on(RoomEvent.TrackUnsubscribed, (track) => {
          track.detach().forEach((el) => {
            audioElements.current = audioElements.current.filter((x) => x !== el);
            el.remove();
          });
        })
        .on(RoomEvent.ParticipantConnected, (p) => {
          if (isAgent(p)) agentHere = true;
          refresh();
        })
        .on(RoomEvent.ParticipantDisconnected, (p) => {
          if (isAgent(p)) {
            agentHere = false;
            agentSpeaking = false;
          }
          refresh();
        })
        .on(RoomEvent.ActiveSpeakersChanged, (speakers) => {
          const speaking = speakers.some(isAgent);
          if (speaking !== agentSpeaking) {
            agentSpeaking = speaking;
            refresh();
            clearTimeout(turnTimer.current);
            turnTimer.current = setTimeout(() => onTurnRef.current?.(), TURN_REFRESH_DELAY_MS); // show the new turn in the chat
          }
        })
        .on(RoomEvent.AudioPlaybackStatusChanged, () => {
          if (!next.canPlaybackAudio) void next.startAudio().catch(() => undefined); // the browser paused playback: resume on this gesture
        })
        .on(RoomEvent.Disconnected, () => {
          if (stopping.current || room.current !== next) return; // we hung up ourselves
          cleanup();
          setStatus("error");
          setError("L'appel a été interrompu.");
        });

      next.prepareConnection(credentials.url, credentials.token).catch(() => undefined); // DNS + TLS to LiveKit start now
      await next.connect(credentials.url, credentials.token);
      // playback needs the click that started the call; the microphone prompt does not wait for it
      await Promise.all([next.startAudio().catch(() => undefined), next.localParticipant.setMicrophoneEnabled(true)]);
      agentHere = [...next.remoteParticipants.values()].some(isAgent);
      refresh();
      return "started";
    } catch (err) {
      const denied = err instanceof DOMException && (err.name === "NotAllowedError" || err.name === "PermissionDeniedError");
      const missing = err instanceof DOMException && err.name === "NotFoundError";
      return fail(
        denied ? "Micro refusé : autorisez-le dans le navigateur."
          : missing ? "Aucun micro détecté."
          : "Connexion vocale impossible. Utilisez le texte.",
      );
    }
  }, [sessionId, cleanup]);

  // Hang up when the page is left or the conversation is replaced by a new one.
  useEffect(() => {
    return () => {
      stopping.current = true;
      const current = room.current;
      cleanup();
      current?.disconnect();
    };
  }, [sessionId, cleanup]);

  return { status, error, active: status !== "idle" && status !== "error", start, stop };
}
