// Browser side of the session. The tokens are httpOnly cookies the page cannot see: signing in and out goes through this
// app's own /api/auth/* routes.

/** Ends the session (the server clears the cookies) and goes to the sign-in page. */
export async function logout(): Promise<void> {
  try {
    await fetch("/api/auth/logout", { method: "POST" });
  } catch {
    /* offline: the cookies are cleared on the next successful request; still leave the page */
  }
  window.location.href = "/auth/login";
}

/** Whether a session exists, as far as the browser can tell (a plain marker cookie; the server decides for real). */
export function looksSignedIn(): boolean {
  return typeof document !== "undefined" && document.cookie.split("; ").includes("rihla_signed_in=1");
}
