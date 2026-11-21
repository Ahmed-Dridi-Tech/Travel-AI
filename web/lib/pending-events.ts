/** The nav badge and the dashboard share the pending count: this event makes the badge refetch right away. */
export const PENDING_CHANGED = "rihla:pending-changed";

export function notifyPendingChanged(): void {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(PENDING_CHANGED));
}
