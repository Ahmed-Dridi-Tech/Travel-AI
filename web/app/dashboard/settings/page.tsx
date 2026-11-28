import { CreditCard, Stethoscope } from "lucide-react";
import Link from "next/link";
import { redirect } from "next/navigation";

import { Card, CardContent } from "@/components/ui/card";
import { getSession } from "@/lib/auth";

export const dynamic = "force-dynamic";

const SECTIONS = [
  { href: "/dashboard/settings/clinic", title: "Clinique", text: "Nom, adresse, téléphone, horaires et spécialités que l'assistant de santé donne aux patients.", icon: Stethoscope },
  { href: "/dashboard/billing", title: "Facturation", text: "Votre forfait, ses limites et l'utilisation du mois.", icon: CreditCard },
];

export default async function SettingsPage() {
  const session = await getSession();
  if (!session) redirect("/auth/login?next=/dashboard/settings");
  return (
    <div className="h-full overflow-y-auto px-4 py-6 md:px-8">
      <div className="mx-auto max-w-3xl space-y-5">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Paramètres</h1>
          <p className="text-sm text-muted-foreground">{session.activeOrganization.name}</p>
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          {SECTIONS.map(({ href, title, text, icon: Icon }) => (
            <Link key={href} href={href} className="block rounded-lg focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary">
              <Card className="h-full transition-colors hover:bg-accent">
                <CardContent className="space-y-1.5 p-4">
                  <p className="flex items-center gap-2 font-semibold">
                    <Icon className="h-4 w-4 text-primary" /> {title}
                  </p>
                  <p className="text-sm text-muted-foreground">{text}</p>
                </CardContent>
              </Card>
            </Link>
          ))}
        </div>
      </div>
    </div>
  );
}
