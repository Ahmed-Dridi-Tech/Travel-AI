import { Globe, MessageCircle, ShieldCheck, Zap } from "lucide-react";

import { TunisiaFlag } from "@/components/tunisia-flag";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

const FEATURES = [
  { icon: Globe, title: "Multilingue", text: "Français, anglais, arabe et dialecte tunisien (écriture arabe et latine)." },
  { icon: Zap, title: "Instantané", text: "Météo, taux de change et informations de destination en quelques secondes." },
  { icon: MessageCircle, title: "Demandes clients", text: "Les demandes de vol et d'hôtel sont enregistrées pour votre équipe." },
  { icon: ShieldCheck, title: "Fiable", text: "Les données viennent de services réels : l'assistant n'invente ni prix ni disponibilités." },
];

export default function AboutPage() {
  return (
    <div className="h-full overflow-y-auto px-4 py-8 md:px-8">
      <div className="mx-auto max-w-3xl">
        <h1 className="flex items-center gap-2.5 text-2xl font-semibold tracking-tight">
          À propos de Rihla <TunisiaFlag className="h-4 w-6" />
        </h1>
        <p className="mt-3 text-muted-foreground">
          Rihla est un assistant voyage conversationnel pour les agences tunisiennes. Il répond à vos clients 24 h/24 dans
          leur langue, donne la météo et les taux de change réels, présente les destinations, et transmet les demandes de
          vol et d&apos;hôtel à votre équipe.
        </p>
        <div className="mt-8 grid gap-4 sm:grid-cols-2">
          {FEATURES.map(({ icon: Icon, title, text }) => (
            <Card key={title}>
              <CardHeader className="pb-2">
                <div className="mb-2 flex h-9 w-9 items-center justify-center rounded-lg bg-primary/10 text-primary">
                  <Icon className="h-5 w-5" />
                </div>
                <CardTitle className="text-base">{title}</CardTitle>
              </CardHeader>
              <CardContent>
                <CardDescription>{text}</CardDescription>
              </CardContent>
            </Card>
          ))}
        </div>
        <p className="mt-8 text-sm text-muted-foreground">
          Prototype : nous recueillons vos retours pour définir ce qui serait utile à votre agence.
        </p>
      </div>
    </div>
  );
}
