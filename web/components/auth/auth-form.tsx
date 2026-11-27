"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { Logo } from "@/components/app-shell";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";

const MIN_PASSWORD = 8;

type Mode = "login" | "register";

/** Sign-in and sign-up share one card. The form posts to this app's /api/auth/* routes, which set the httpOnly session cookies. */
export function AuthForm({ mode, next }: { mode: Mode; next: string }) {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [fullName, setFullName] = useState("");
  const [orgName, setOrgName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const register = mode === "register";

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setError(null);
    if (register && password.length < MIN_PASSWORD) return setError(`Le mot de passe doit contenir au moins ${MIN_PASSWORD} caractères.`);
    setBusy(true);
    try {
      const res = await fetch(register ? "/api/auth/register" : "/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(register ? { email, password, full_name: fullName, org_name: orgName } : { email, password }),
      });
      if (!res.ok) {
        const body = (await res.json().catch(() => null)) as { detail?: string } | null;
        setError(res.status === 401 ? "E-mail ou mot de passe incorrect." : (body?.detail ?? "Une erreur est survenue, réessayez."));
        return;
      }
      router.replace(next);
      router.refresh(); // the layout and the pending-approvals badge now know about the session
    } catch {
      setError("Le serveur est injoignable. Vérifiez que l'API est démarrée.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex min-h-dvh flex-col items-center justify-center gap-6 bg-muted/30 px-4 py-10">
      <Logo />
      <Card className="w-full max-w-sm shadow-md">
        <CardHeader className="text-center">
          <CardTitle className="text-lg">{register ? "Créer un compte" : "Connexion"}</CardTitle>
          <p className="text-sm text-muted-foreground">
            {register ? "Votre agence, votre espace : conversations, demandes et statistiques." : "Accédez au tableau de bord de votre agence."}
          </p>
        </CardHeader>
        <CardContent>
          <form onSubmit={submit} className="flex flex-col gap-3" noValidate>
            {register && (
              <>
                <Input value={fullName} onChange={(e) => setFullName(e.target.value)} placeholder="Votre nom" aria-label="Votre nom" autoComplete="name" maxLength={100} />
                <Input value={orgName} onChange={(e) => setOrgName(e.target.value)} placeholder="Nom de l'agence" aria-label="Nom de l'agence" autoComplete="organization" maxLength={100} required />
              </>
            )}
            <Input type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="E-mail" aria-label="E-mail" autoComplete="email" required autoFocus />
            <Input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Mot de passe"
              aria-label="Mot de passe"
              autoComplete={register ? "new-password" : "current-password"}
              required
            />
            {error && (
              <p role="alert" className="text-sm text-destructive">
                {error}
              </p>
            )}
            <Button type="submit" disabled={busy || !email || !password || (register && !orgName.trim())}>
              {busy ? "Veuillez patienter..." : register ? "Créer mon compte" : "Se connecter"}
            </Button>
          </form>
          <p className="mt-4 text-center text-sm text-muted-foreground">
            {register ? (
              <>
                Déjà un compte ?{" "}
                <Link href={`/auth/login?next=${encodeURIComponent(next)}`} className="font-medium text-primary hover:underline">
                  Se connecter
                </Link>
              </>
            ) : (
              <>
                Pas encore de compte ?{" "}
                <Link href={`/auth/register?next=${encodeURIComponent(next)}`} className="font-medium text-primary hover:underline">
                  Créer un compte
                </Link>
              </>
            )}
          </p>
        </CardContent>
      </Card>
      <Link href="/" className="text-sm text-muted-foreground hover:underline">
        ← Essayer le chat sans compte
      </Link>
    </div>
  );
}
