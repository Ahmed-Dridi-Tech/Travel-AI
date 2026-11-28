"use client";

import { ArrowLeft, Stethoscope } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ApiError } from "@/lib/api";
import { clinicApi, clinicProblem, type ClinicConfig } from "@/lib/billing-api";
import { atLeast } from "@/lib/roles";

const FIELDS: { key: keyof ClinicConfig; label: string; placeholder: string; hint?: string; max: number }[] = [
  { key: "clinic_name", label: "Nom de la clinique", placeholder: "Clinique Les Oliviers", max: 120 },
  { key: "clinic_address", label: "Adresse", placeholder: "12 rue de Carthage, Tunis", max: 300 },
  { key: "clinic_phone", label: "Téléphone", placeholder: "+216 71 000 000", max: 40 },
  { key: "clinic_hours", label: "Horaires", placeholder: "Lun–Ven 8h–18h", max: 200 },
  { key: "clinic_specialties", label: "Spécialités", placeholder: "Cardiologie, Pédiatrie, Dermatologie", hint: "Séparées par des virgules.", max: 500 },
];

type Draft = Record<keyof ClinicConfig, string>;
const EMPTY: Draft = { clinic_name: "", clinic_address: "", clinic_phone: "", clinic_hours: "", clinic_specialties: "" };
const toDraft = (config: ClinicConfig): Draft => Object.fromEntries(FIELDS.map((f) => [f.key, config[f.key] ?? ""])) as Draft;

/** The clinic details the healthcare assistant gives patients. Operators read them; admins change them. A field left empty falls back to the
 * deployment's default, then to "Non configuré". */
export function ClinicForm({ orgId, role }: { orgId: string; role: string }) {
  const allowed = atLeast(role, "operator");
  const canEdit = atLeast(role, "admin");
  const [saved, setSaved] = useState<Draft | null>(null);
  const [draft, setDraft] = useState<Draft>(EMPTY);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ kind: "ok" | "error"; text: string } | null>(null);

  useEffect(() => {
    if (!allowed) return;
    clinicApi.get(orgId).then(
      (config) => {
        setSaved(toDraft(config));
        setDraft(toDraft(config));
      },
      (err) => {
        if (err instanceof ApiError && err.kind === "unauthorized") return void (window.location.href = "/auth/login?next=/dashboard/settings/clinic");
        setMessage({ kind: "error", text: "Impossible de charger les informations de la clinique." });
      },
    );
  }, [orgId, allowed]);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!saved) return;
    const changes: Partial<ClinicConfig> = {};
    for (const f of FIELDS) if (draft[f.key].trim() !== saved[f.key].trim()) changes[f.key] = draft[f.key].trim() || null; // only what changed; empty clears
    if (Object.keys(changes).length === 0) return void setMessage({ kind: "ok", text: "Aucun changement." });
    setBusy(true);
    setMessage(null);
    try {
      const next = toDraft(await clinicApi.update(orgId, changes));
      setSaved(next);
      setDraft(next);
      setMessage({ kind: "ok", text: "Informations enregistrées." });
    } catch (err) {
      setMessage({ kind: "error", text: clinicProblem(err) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="h-full overflow-y-auto px-4 py-6 md:px-8">
      <div className="mx-auto max-w-2xl space-y-5">
        <div>
          <Link href="/dashboard/settings" className="mb-2 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
            <ArrowLeft className="h-4 w-4" /> Paramètres
          </Link>
          <h1 className="flex items-center gap-2 text-2xl font-semibold tracking-tight">
            <Stethoscope className="h-6 w-6 text-primary" /> Clinique
          </h1>
          <p className="text-sm text-muted-foreground">Ce que l&apos;assistant de santé répond aux patients (horaires, adresse, téléphone, spécialités).</p>
        </div>

        {!allowed && <p className="rounded-lg border bg-white p-4 text-sm text-muted-foreground">Cette section est réservée aux opérateurs et aux administrateurs.</p>}
        {allowed && !canEdit && <p className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">Lecture seule : seuls les administrateurs modifient ces informations.</p>}

        {allowed && (
          <Card>
            <CardContent className="p-5">
              <form onSubmit={submit} className="space-y-4" aria-label="Informations de la clinique">
                {FIELDS.map((f) => (
                  <div key={f.key} className="space-y-1.5">
                    <label htmlFor={f.key} className="text-sm font-medium">
                      {f.label}
                    </label>
                    <Input
                      id={f.key}
                      value={draft[f.key]}
                      onChange={(e) => setDraft({ ...draft, [f.key]: e.target.value })}
                      placeholder={f.placeholder}
                      maxLength={f.max}
                      disabled={!canEdit || saved === null}
                    />
                    {f.hint && <p className="text-xs text-muted-foreground">{f.hint}</p>}
                  </div>
                ))}
                <p className="text-xs text-muted-foreground">Un champ laissé vide utilise la valeur par défaut du déploiement, ou « Non configuré ».</p>
                {message && (
                  <p role={message.kind === "error" ? "alert" : "status"} className={message.kind === "error" ? "text-sm text-red-700" : "text-sm text-emerald-700"}>
                    {message.text}
                  </p>
                )}
                {canEdit && (
                  <Button type="submit" disabled={busy || saved === null}>
                    {busy ? "Enregistrement…" : "Enregistrer"}
                  </Button>
                )}
              </form>
            </CardContent>
          </Card>
        )}
      </div>
    </div>
  );
}
