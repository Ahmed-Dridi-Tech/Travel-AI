import { AuthForm } from "@/components/auth/auth-form";
import { safeNext } from "@/lib/session-cookies";

export const metadata = { title: "Connexion — Rihla" };

export default function LoginPage({ searchParams }: { searchParams: { next?: string | string[] } }) {
  return <AuthForm mode="login" next={safeNext(searchParams.next)} />;
}
