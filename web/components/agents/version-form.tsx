"use client";

import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { ApiError } from "@/lib/api";
import { agentsApi, problemOf, type Agent, type IndustryPack, type KnowledgeBase, type ToolInfo } from "@/lib/agents-api";

const PRIMARY = [
  { value: "fr", label: "Français" },
  { value: "en", label: "English" },
  { value: "ar", label: "العربية" },
];
const SUPPORTED = [
  ...PRIMARY,
  { value: "tun_ar", label: "Dialecte tunisien (arabe)" },
  { value: "tun_lat", label: "Dialecte tunisien (latin)" },
];
const SIDE_EFFECT: Record<ToolInfo["side_effect"], string> = { none: "aucun effet", read: "lecture", write: "écrit des données", external: "service externe" };

function Check({ checked, onChange, children }: { checked: boolean; onChange: (v: boolean) => void; children: React.ReactNode }) {
  return (
    <label className="flex cursor-pointer items-start gap-2 text-sm">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} className="mt-0.5 h-4 w-4 accent-[hsl(var(--primary))]" />
      <span>{children}</span>
    </label>
  );
}

function toggle(list: string[], value: string, on: boolean): string[] {
  return on ? [...list.filter((v) => v !== value), value] : list.filter((v) => v !== value);
}

/** A new draft version of an agent. Starts from the newest version (so a change is an edit, not a rewrite). */
export function VersionForm({ orgId, agentId }: { orgId: string; agentId: string }) {
  const [agent, setAgent] = useState<Agent | null>(null);
  const [tools, setTools] = useState<ToolInfo[]>([]);
  const [packs, setPacks] = useState<IndustryPack[]>([]);
  const [pack, setPack] = useState(""); // "" = no pack: the tools are chosen by hand
  const [bases, setBases] = useState<KnowledgeBase[]>([]);
  const [instructions, setInstructions] = useState("");
  const [greeting, setGreeting] = useState("");
  const [primary, setPrimary] = useState("fr");
  const [supported, setSupported] = useState<string[]>(["fr"]);
  const [enabled, setEnabled] = useState<string[]>([]);
  const [kbs, setKbs] = useState<string[]>([]);
  const [turns, setTurns] = useState(5);
  const [rescue, setRescue] = useState(true);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    (async () => {
      try {
        const [agents, toolList, kbList, versions, packList] = await Promise.all([
          agentsApi.listAgents(orgId),
          agentsApi.listTools(orgId),
          agentsApi.listKnowledgeBases(orgId),
          agentsApi.listVersions(orgId, agentId).catch(() => []),
          agentsApi.listIndustryPacks().catch(() => [] as IndustryPack[]), // the packs are an extra: the form works without them
        ]);
        setPacks(packList);
        setAgent(agents.find((a) => a.id === agentId) ?? null);
        setTools(toolList);
        setBases(kbList);
        const latest = versions[0];
        setEnabled(latest?.tool_config.enabled_tools?.length ? latest.tool_config.enabled_tools : toolList.map((t) => t.name));
        if (latest) {
          setPack(latest.industry_pack ?? "");
          setInstructions(latest.instructions);
          setGreeting(latest.greeting ?? "");
          setPrimary(latest.language_config.primary ?? "fr");
          setSupported(latest.language_config.supported ?? [latest.language_config.primary ?? "fr"]);
          setKbs(latest.knowledge_base_ids);
          setTurns(latest.memory_config.turns ?? 5);
          setRescue(latest.memory_config.rescue ?? true);
        }
        setLoaded(true);
      } catch (err) {
        if (err instanceof ApiError && err.kind === "unauthorized") return void (window.location.href = "/auth/login?next=/dashboard/agents");
        setError("Impossible de charger le formulaire.");
      }
    })();
  }, [orgId, agentId]);

  const selectedPack = packs.find((p) => p.name === pack) ?? null;

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await agentsApi.createVersion(orgId, agentId, {
        instructions: instructions.trim(),
        greeting: greeting.trim() || null,
        language_config: { primary, supported: supported.includes(primary) ? supported : [primary, ...supported] },
        tool_config: { enabled_tools: pack ? [] : enabled }, // with a pack, its tools apply (the server merges them)
        industry_pack: pack || null,
        memory_config: { turns, rescue },
        knowledge_base_ids: kbs,
      });
      window.location.href = `/dashboard/agents/${agentId}`;
    } catch (err) {
      setError(
        err instanceof ApiError && err.status === 422
          ? "Configuration refusée : vérifiez les instructions, la langue et les outils."
          : problemOf(err, "Enregistrement impossible, réessayez."),
      );
      setBusy(false);
    }
  };

  return (
    <div className="h-full overflow-y-auto px-4 py-6 md:px-8">
      <div className="mx-auto max-w-3xl space-y-5">
        <Link href={`/dashboard/agents/${agentId}`} className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
          <ArrowLeft className="h-4 w-4" /> {agent?.name ?? "Agent"}
        </Link>
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Nouvelle version{agent ? ` de ${agent.name}` : ""}</h1>
          <p className="text-sm text-muted-foreground">Enregistrée comme brouillon : rien ne change pour vos clients tant qu&apos;elle n&apos;est pas publiée.</p>
        </div>
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
        {!loaded && !error && <p className="py-8 text-center text-sm text-muted-foreground">Chargement...</p>}
        {loaded && (
          <form onSubmit={submit} className="space-y-5">
            <Card>
              <CardContent className="space-y-4 p-5">
                <div className="space-y-1.5">
                  <label htmlFor="agent-name" className="text-sm font-medium">Nom de l&apos;agent</label>
                  <Input id="agent-name" value={agent?.name ?? ""} readOnly disabled />
                </div>
                <div className="space-y-1.5">
                  <label htmlFor="instructions" className="text-sm font-medium">Instructions</label>
                  <Textarea
                    id="instructions" value={instructions} onChange={(e) => setInstructions(e.target.value)} rows={9} required maxLength={20000}
                    placeholder="Vous êtes Dawa, l'assistant d'une clinique. Répondez poliment et brièvement, uniquement avec les informations fournies."
                  />
                  <p className="text-xs text-muted-foreground">
                    Les règles de la plateforme (ne rien inventer, ne répondre que d&apos;après les données et les documents) sont ajoutées automatiquement.
                  </p>
                </div>
                <div className="space-y-1.5">
                  <label htmlFor="greeting" className="text-sm font-medium">Message d&apos;accueil</label>
                  <Input id="greeting" value={greeting} onChange={(e) => setGreeting(e.target.value)} maxLength={500} placeholder="Bonjour ! Comment puis-je vous aider ?" />
                </div>
              </CardContent>
            </Card>

            <Card>
              <CardContent className="space-y-4 p-5">
                <div className="grid gap-4 sm:grid-cols-2">
                  <div className="space-y-1.5">
                    <label htmlFor="primary" className="text-sm font-medium">Langue principale</label>
                    <select id="primary" value={primary} onChange={(e) => setPrimary(e.target.value)} className="h-10 w-full rounded-md border bg-background px-3 text-sm">
                      {PRIMARY.map((l) => (
                        <option key={l.value} value={l.value}>{l.label}</option>
                      ))}
                    </select>
                  </div>
                  <fieldset className="space-y-1.5">
                    <legend className="text-sm font-medium">Langues prises en charge</legend>
                    {SUPPORTED.map((l) => (
                      <Check key={l.value} checked={supported.includes(l.value)} onChange={(on) => setSupported(toggle(supported, l.value, on))}>
                        {l.label}
                      </Check>
                    ))}
                  </fieldset>
                </div>
                <div className="grid gap-4 sm:grid-cols-2">
                  <div className="space-y-1.5">
                    <label htmlFor="turns" className="text-sm font-medium">Mémoire : messages rappelés</label>
                    <Input id="turns" type="number" min={0} max={20} value={turns} onChange={(e) => setTurns(Math.min(20, Math.max(0, Number(e.target.value) || 0)))} />
                  </div>
                  <div className="flex items-end pb-2">
                    <Check checked={rescue} onChange={setRescue}>Comprendre les questions de suivi (« et demain ? »)</Check>
                  </div>
                </div>
              </CardContent>
            </Card>

            <Card>
              <CardContent className="space-y-3 p-5">
                <div className="space-y-1.5">
                  <label htmlFor="industry-pack" className="text-sm font-medium">Pack industrie</label>
                  <select id="industry-pack" value={pack} onChange={(e) => setPack(e.target.value)} className="h-10 w-full rounded-md border bg-background px-3 text-sm">
                    <option value="">Aucun (outils manuels)</option>
                    {packs.map((p) => (
                      <option key={p.name} value={p.name}>
                        {p.display_name}
                      </option>
                    ))}
                  </select>
                  {selectedPack && <p className="text-xs text-muted-foreground">{selectedPack.description}</p>}
                </div>
                {selectedPack ? (
                  <div className="space-y-1.5" aria-label="Outils du pack">
                    <p className="text-sm font-medium">Outils du pack</p>
                    <ul className="flex flex-wrap gap-1.5">
                      {selectedPack.effective_tools.map((name) => (
                        <li key={name} className="rounded-full border bg-slate-50 px-2.5 py-0.5 text-xs font-medium" data-testid="pack-tool">
                          {name}
                        </li>
                      ))}
                    </ul>
                    <p className="text-xs text-muted-foreground">Ces outils, le texte du pack et sa langue par défaut s&apos;appliquent à cette version.</p>
                  </div>
                ) : (
                  <fieldset className="space-y-2">
                    <legend className="text-sm font-medium">Outils activés</legend>
                    {tools.map((tool) => (
                      <Check key={tool.name} checked={enabled.includes(tool.name)} onChange={(on) => setEnabled(toggle(enabled, tool.name, on))}>
                        <span className="font-medium">{tool.name}</span> <span className="text-muted-foreground">— {tool.description} ({SIDE_EFFECT[tool.side_effect]})</span>
                      </Check>
                    ))}
                    {enabled.length === 0 && <p className="text-xs text-muted-foreground">Aucun outil coché : tous les outils sont activés.</p>}
                  </fieldset>
                )}
              </CardContent>
            </Card>

            <Card>
              <CardContent className="space-y-3 p-5">
                <fieldset className="space-y-2">
                  <legend className="text-sm font-medium">Bases de connaissances</legend>
                  {bases.length === 0 && (
                    <p className="text-sm text-muted-foreground">
                      Aucune base pour le moment. <Link href="/dashboard/knowledge" className="text-primary hover:underline">En créer une</Link> pour que l&apos;agent réponde d&apos;après vos documents.
                    </p>
                  )}
                  {bases.map((kb) => (
                    <Check key={kb.id} checked={kbs.includes(kb.id)} onChange={(on) => setKbs(toggle(kbs, kb.id, on))}>
                      <span className="font-medium">{kb.name}</span>
                      {kb.description ? <span className="text-muted-foreground"> — {kb.description}</span> : null}
                    </Check>
                  ))}
                </fieldset>
              </CardContent>
            </Card>

            <div className="flex justify-end gap-2">
              <Button asChild variant="ghost">
                <Link href={`/dashboard/agents/${agentId}`}>Annuler</Link>
              </Button>
              <Button type="submit" disabled={busy || !instructions.trim()}>
                {busy ? "Enregistrement..." : "Enregistrer le brouillon"}
              </Button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
