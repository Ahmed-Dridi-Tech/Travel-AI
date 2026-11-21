const KEY = "rihla_session_id";

function newId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") return crypto.randomUUID();
  // crypto.randomUUID needs a secure context (https or localhost); fall back for plain-http LAN testing.
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    return (c === "x" ? r : (r & 0x3) | 0x8).toString(16);
  });
}

/** The visitor's session id, created on first load and kept in localStorage. */
export function getSessionId(): string {
  try {
    const existing = localStorage.getItem(KEY);
    if (existing) return existing;
    const id = newId();
    localStorage.setItem(KEY, id);
    return id;
  } catch {
    return newId(); // storage blocked (private mode): the conversation lasts until the page closes
  }
}

/** Forget the current conversation and return a fresh session id. */
export function resetSession(): string {
  try {
    localStorage.removeItem(KEY);
  } catch {
    /* ignore */
  }
  return getSessionId();
}
