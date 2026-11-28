"use client";

import { useEffect, useRef } from "react";

export interface OrgEvent {
  type: string; // conversation.created | message.received | conversation.assigned | conversation.resolved | conversation.taken_over
  data: Record<string, unknown>;
}

/** Listens to the organization's live events (Server-Sent Events) while the component is mounted. `onEvent` may change on every render:
 * the stream is not reopened for it. Pass `null` to listen to nothing.
 *
 * The browser never holds the access token (it is in an httpOnly cookie), so it opens this app's own `/api/events/<organization>` route,
 * which opens the API's stream with the token on the server. A dropped connection is reopened by the browser itself; one the server
 * refused (signed out, not allowed) is closed for good. */
export function useOrgEvents(orgId: string | null, onEvent: (event: OrgEvent) => void): void {
  const latest = useRef(onEvent);
  latest.current = onEvent;

  useEffect(() => {
    if (!orgId || typeof EventSource === "undefined") return;
    const source = new EventSource(`/api/events/${orgId}`);
    source.onmessage = (message) => {
      try {
        latest.current(JSON.parse(message.data) as OrgEvent);
      } catch {
        /* a keepalive or a half-read block: nothing to do */
      }
    };
    source.onerror = () => {
      if (source.readyState === EventSource.CLOSED) source.close(); // refused: the browser will not retry, and neither do we
    };
    return () => source.close();
  }, [orgId]);
}
