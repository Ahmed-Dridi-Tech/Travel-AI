import { AuthForm } from "@/components/auth/auth-form";
import { safeNext } from "@/lib/session-cookies";

export const metadata = { title: "Créer un compte — Rihla" };

export default function RegisterPage({ searchParams }: { searchParams: { next?: string | string[] } }) {
  return <AuthForm mode="register" next={safeNext(searchParams.next)} />;
}
