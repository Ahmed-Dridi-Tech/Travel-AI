"use client";

import { Trash2, X } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { KIND_META } from "@/components/workflows/builder/step-card";
import { cn } from "@/lib/utils";
import { ACTIONS, OPERATORS, TRIGGER_TYPES, hintFor, needsValue, type StepData, type StepNode, type TriggerType } from "@/lib/workflow-graph";

const SELECT = "h-10 w-full rounded-md border bg-background px-3 text-sm disabled:opacity-60";

function Field({ id, label, hint, children }: { id: string; label: string; hint?: string; children: React.ReactNode }) {
  return (
    <div className="space-y-1.5">
      <label htmlFor={id} className="text-sm font-medium">
        {label}
      </label>
      {children}
      {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
    </div>
  );
}

/** The right-hand panel (320 px, slides in): the settings of the selected step. Nothing is applied by a button: each field edits the node. */
export function ConfigPanel({ node, canEdit, onChange, onDelete, onClose }: {
  node: StepNode | null;
  canEdit: boolean;
  onChange: (patch: Partial<StepData>) => void;
  onDelete: () => void;
  onClose: () => void;
}) {
  const d = node?.data;
  const meta = d ? KIND_META[d.kind] : null;
  const Icon = meta?.icon;

  const changeAction = (value: string) => {
    if (!d) return;
    const untouched = d.params.trim() === "" || d.params.trim() === "{}" || d.params === hintFor(d.actionType); // still the suggestion for the old action
    onChange({ actionType: value, ...(untouched ? { params: hintFor(value) } : {}) });
  };

  return (
    <aside
      aria-label="Configuration de l'étape"
      aria-hidden={!node}
      className={cn(
        "absolute right-0 top-0 z-10 flex h-full w-80 flex-col border-l bg-white shadow-xl transition-transform duration-200",
        node ? "translate-x-0" : "pointer-events-none translate-x-full",
      )}
    >
      {node && d && meta && Icon && (
        <>
          <div className="flex items-center justify-between gap-2 border-b px-4 py-3">
            <div className="flex min-w-0 items-center gap-2">
              <span className={cn("flex h-8 w-8 shrink-0 items-center justify-center rounded-lg", meta.tint)}>
                <Icon className="h-4 w-4" aria-hidden />
              </span>
              <div className="min-w-0">
                <p className="truncate text-sm font-semibold">{meta.label}</p>
                <p className="truncate font-mono text-[11px] text-muted-foreground">{node.id}</p>
              </div>
            </div>
            <Button variant="ghost" size="icon" onClick={onClose} aria-label="Fermer le panneau">
              <X className="h-4 w-4" />
            </Button>
          </div>

          <fieldset disabled={!canEdit} className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4">
            <Field id="cfg-label" label="Nom">
              <Input id="cfg-label" value={d.label} onChange={(e) => onChange({ label: e.target.value })} maxLength={60} />
            </Field>

            {d.kind === "trigger" && (
              <Field id="cfg-trigger" label="Déclencheur" hint="Le workflow démarre quand cet événement se produit.">
                <select id="cfg-trigger" className={SELECT} value={d.triggerType} onChange={(e) => onChange({ triggerType: e.target.value as TriggerType })}>
                  {TRIGGER_TYPES.map((t) => (
                    <option key={t.value} value={t.value}>
                      {t.label}
                    </option>
                  ))}
                </select>
              </Field>
            )}

            {d.kind === "condition" && (
              <>
                <Field id="cfg-field" label="Champ" hint="Par exemple context.customer_tier ou trigger.travelers.">
                  <Input id="cfg-field" value={d.field} onChange={(e) => onChange({ field: e.target.value })} placeholder="context.customer_tier" className="font-mono text-xs" />
                </Field>
                <Field id="cfg-operator" label="Opérateur">
                  <select id="cfg-operator" className={SELECT} value={d.operator} onChange={(e) => onChange({ operator: e.target.value })}>
                    {OPERATORS.map((o) => (
                      <option key={o.value} value={o.value}>
                        {o.label}
                      </option>
                    ))}
                  </select>
                </Field>
                {needsValue(d.operator) && (
                  <Field id="cfg-value" label="Valeur" hint="Un texte, un nombre, true / false, ou une liste (['vip', 'gold']).">
                    <Input id="cfg-value" value={d.value} onChange={(e) => onChange({ value: e.target.value })} />
                  </Field>
                )}
              </>
            )}

            {d.kind === "action" && (
              <Field id="cfg-action" label="Type d'action">
                <select id="cfg-action" className={SELECT} value={d.actionType} onChange={(e) => changeAction(e.target.value)}>
                  {ACTIONS.map((a) => (
                    <option key={a.value} value={a.value}>
                      {a.label} ({a.value})
                    </option>
                  ))}
                </select>
              </Field>
            )}

            {(d.kind === "action" || d.kind === "calendar") && (
              <Field id="cfg-params" label="Configuration (JSON)" hint={d.kind === "calendar" ? "title, start (date ISO) ou start_in_hours, duration_minutes, attendee_email, description." : "Les paramètres lus par l'action."}>
                <Textarea id="cfg-params" value={d.params} onChange={(e) => onChange({ params: e.target.value })} rows={8} spellCheck={false} className="font-mono text-xs" />
              </Field>
            )}

            {d.kind === "human_approval" && (
              <Field id="cfg-timeout" label="Délai (heures)" hint="Passé ce délai, la branche « délai dépassé » est suivie (sinon la demande est refusée).">
                <Input
                  id="cfg-timeout"
                  type="number"
                  min={1}
                  value={d.timeoutHours}
                  onChange={(e) => onChange({ timeoutHours: e.target.value === "" ? "" : Number(e.target.value) })}
                />
              </Field>
            )}

            {d.kind === "delay" && (
              <Field id="cfg-duration" label="Durée (secondes)" hint="3600 = une heure.">
                <Input
                  id="cfg-duration"
                  type="number"
                  min={1}
                  value={d.durationSeconds}
                  onChange={(e) => onChange({ durationSeconds: e.target.value === "" ? "" : Number(e.target.value) })}
                />
              </Field>
            )}
          </fieldset>

          {canEdit && (
            <div className="border-t p-3">
              <Button variant="outline" size="sm" className="w-full gap-1.5 text-red-700 hover:text-red-800" onClick={onDelete}>
                <Trash2 className="h-4 w-4" /> Supprimer l&apos;étape
              </Button>
            </div>
          )}
        </>
      )}
    </aside>
  );
}
