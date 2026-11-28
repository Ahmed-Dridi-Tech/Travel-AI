"use client";

import { CreditCard } from "lucide-react";
import { useEffect, useState } from "react";

import { UsageWidget } from "@/components/dashboard/usage-widget";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiError } from "@/lib/api";
import { billingApi, type Billing } from "@/lib/billing-api";
import { atLeast } from "@/lib/roles";
import { compact } from "@/lib/usage-api";
import { cn } from "@/lib/utils";

const PLAN_NAMES: Record<string, string> = { free: "Gratuit", starter: "Starter", pro: "Pro" };
const ORDER = ["free", "starter", "pro"];
const LIMIT_LABELS: Record<string, string> = {
  llm_tokens_input: "Tokens en entrée / mois",
  llm_tokens_output: "Tokens en sortie / mois",
  api_call: "Appels API / mois",
  whatsapp_message: "Messages WhatsApp / mois",
  workflow_execution: "Exécutions de workflow / mois",
  agents: "Agents publiés",
  knowledge_bases: "Bases de connaissances",
  team_members: "Membres de l'équipe",
};
const CONTACT = "contact@nexusvoice.ai";

const show = (limit: number) => (limit < 0 ? "illimité" : compact(limit));
const mailto = (plan: string, orgName?: string) =>
  `mailto:${CONTACT}?subject=${encodeURIComponent(`Passer au forfait ${PLAN_NAMES[plan] ?? plan}`)}&body=${encodeURIComponent(`Bonjour,\n\nNous souhaitons passer au forfait ${PLAN_NAMES[plan] ?? plan}${orgName ? ` pour ${orgName}` : ""}.\n`)}`;

function LimitList({ limits }: { limits: Record<string, number> }) {
  return (
    <ul className="space-y-1 text-sm">
      {Object.entries(LIMIT_LABELS).map(([key, label]) =>
        key in limits ? (
          <li key={key} className="flex justify-between gap-3">
            <span className="text-muted-foreground">{label}</span>
            <span className="font-medium tabular-nums">{show(limits[key])}</span>
          </li>
        ) : null,
      )}
    </ul>
  );
}

/** The plan, what it allows, this month's usage, and a way to ask for a bigger one (an e-mail for now: there is no payment yet). */
export function BillingView({ orgId, orgName, role }: { orgId: string; orgName: string; role: string }) {
  const allowed = atLeast(role, "operator");
  const [billing, setBilling] = useState<Billing | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!allowed) return;
    billingApi.get(orgId).then(setBilling, (err) => {
      if (err instanceof ApiError && err.kind === "unauthorized") return void (window.location.href = "/auth/login?next=/dashboard/billing");
      setError("Impossible de charger la facturation.");
    });
  }, [orgId, allowed]);

  return (
    <div className="h-full overflow-y-auto px-4 py-6 md:px-8">
      <div className="mx-auto max-w-5xl space-y-5">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-semibold tracking-tight">
            <CreditCard className="h-6 w-6 text-primary" /> Facturation
          </h1>
          <p className="text-sm text-muted-foreground">Votre forfait, ses limites et l&apos;utilisation du mois.</p>
        </div>

        {!allowed && <p className="rounded-lg border bg-white p-4 text-sm text-muted-foreground">Cette section est réservée aux opérateurs et aux administrateurs.</p>}
        {error && (
          <p role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800">
            {error}
          </p>
        )}

        {allowed && billing && (
          <>
            <Card data-testid="current-plan">
              <CardHeader className="flex-row items-center justify-between space-y-0 pb-3">
                <CardTitle className="text-base">Forfait actuel</CardTitle>
                <Badge>{PLAN_NAMES[billing.plan] ?? billing.plan}</Badge>
              </CardHeader>
              <CardContent>
                <LimitList limits={billing.limits} />
              </CardContent>
            </Card>

            <UsageWidget orgId={orgId} role={role} />

            <section aria-label="Forfaits" className="space-y-3">
              <h2 className="text-lg font-semibold">Les forfaits</h2>
              <div className="grid gap-3 md:grid-cols-3">
                {ORDER.filter((name) => name in billing.plans).map((name) => {
                  const current = name === billing.plan;
                  const above = ORDER.indexOf(name) > ORDER.indexOf(billing.plan);
                  return (
                    <Card key={name} className={cn(current && "border-primary ring-1 ring-primary")} data-testid={`plan-${name}`}>
                      <CardHeader className="space-y-1 pb-3">
                        <CardTitle className="flex items-center justify-between text-base">
                          {PLAN_NAMES[name] ?? name}
                          {current && <Badge variant="secondary">Votre forfait</Badge>}
                        </CardTitle>
                      </CardHeader>
                      <CardContent className="space-y-4">
                        <LimitList limits={billing.plans[name]} />
                        {above && (
                          <a
                            href={mailto(name, orgName)}
                            className="inline-flex h-9 w-full items-center justify-center rounded-md bg-primary px-3 text-sm font-medium text-primary-foreground hover:bg-primary/90"
                          >
                            Mettre à niveau
                          </a>
                        )}
                      </CardContent>
                    </Card>
                  );
                })}
              </div>
              <p className="text-xs text-muted-foreground">
                Pour changer de forfait, écrivez à {CONTACT} : il n&apos;y a pas encore de paiement en ligne. Au-delà d&apos;une limite, les conversations, les messages WhatsApp et les
                workflows s&apos;arrêtent jusqu&apos;au mois suivant ou à la mise à niveau.
              </p>
            </section>
          </>
        )}
      </div>
    </div>
  );
}
