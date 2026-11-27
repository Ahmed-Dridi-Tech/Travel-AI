"use client";

import { Check, Loader2, X } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { formatDateTime } from "@/components/workflows/workflow-ui";
import { workflowProblem, workflowsApi, type PendingApproval } from "@/lib/workflows-api";

interface Props {
  orgId: string;
  approval: PendingApproval;
  /** Called after the server accepted the decision (the parent reloads its lists). */
  onDecided: () => void;
}

/** One approval waiting for a person: what the customer asked, and Approve / Reject. While the request runs the buttons are
 *  disabled with a spinner and the card already shows the decision (optimistic); if the server refuses, it goes back. */
export function ApprovalCard({ orgId, approval, onDecided }: Props) {
  const [busy, setBusy] = useState<"approved" | "rejected" | null>(null);
  const [decided, setDecided] = useState<"approved" | "rejected" | null>(null);
  const [notes, setNotes] = useState("");
  const [error, setError] = useState<string | null>(null);
  const q = approval.inquiry;

  const decide = async (decision: "approved" | "rejected") => {
    setBusy(decision);
    setDecided(decision); // optimistic
    setError(null);
    try {
      await workflowsApi.decide(orgId, approval.id, decision, notes.trim());
      onDecided();
    } catch (err) {
      setDecided(null);
      setError(workflowProblem(err, "Décision impossible, réessayez."));
    } finally {
      setBusy(null);
    }
  };

  const facts = [q?.departure_date && `${q.departure_date}${q.return_date ? ` → ${q.return_date}` : ""}`, q?.travelers && `${q.travelers} pers.`].filter(Boolean);

  return (
    <Card className="border-amber-200 shadow-sm" data-testid="approval-card">
      <CardContent className="space-y-2.5 p-4">
        <div className="flex items-start justify-between gap-2">
          <p className="text-[15px] font-semibold leading-snug">
            {q ? `${q.inquiry_type === "flight" ? "Vol" : "Hôtel"} · ${q.destination ?? "destination à préciser"}` : "Demande sans fiche"}
          </p>
          <span className="shrink-0 text-xs text-muted-foreground">{formatDateTime(approval.requested_at)}</span>
        </div>
        <p className="text-xs text-muted-foreground">{approval.workflow_name}</p>
        {q && (
          <>
            <p dir="auto" className="line-clamp-3 text-sm text-slate-700">
              <span className="text-muted-foreground">Client : </span>« {q.raw_message} »
            </p>
            <p className="text-sm text-slate-700">{facts.length ? facts.join(" · ") : "Dates et voyageurs à préciser"}</p>
            {q.agent_recommendation && (
              <p className="text-sm">
                <span className="text-muted-foreground">Recommandation agent : </span>
                <span className="font-medium">{q.agent_recommendation}</span>
              </p>
            )}
            <dl className="grid grid-cols-1 gap-x-4 gap-y-1.5 rounded-lg bg-slate-50 p-2.5 text-sm sm:grid-cols-3">
              {[
                ["Nom", q.customer_name],
                ["Téléphone", q.customer_phone],
                ["Meilleur moment pour appeler", q.callback_time],
              ].map(([label, value]) => (
                <div key={label} className="min-w-0">
                  <dt className="text-xs text-muted-foreground">{label}</dt>
                  <dd dir="auto" className={value ? "break-words font-medium" : "text-muted-foreground"}>
                    {value ?? "—"}
                  </dd>
                </div>
              ))}
            </dl>
          </>
        )}
        {decided ? (
          <p role="status" className="text-sm font-medium text-muted-foreground">
            {busy ? "Enregistrement…" : decided === "approved" ? "Approuvé" : "Rejeté"}
          </p>
        ) : (
          <Input value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="Note (facultatif)" aria-label="Note" maxLength={500} />
        )}
        {error && (
          <p role="alert" className="text-sm text-red-700">
            {error}
          </p>
        )}
        <div className="flex flex-wrap gap-2 pt-1">
          <Button size="sm" className="gap-1.5 bg-emerald-600 hover:bg-emerald-700" disabled={busy !== null || decided !== null} onClick={() => decide("approved")}>
            {busy === "approved" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Check className="h-4 w-4" />} Approuver
          </Button>
          <Button
            size="sm"
            variant="outline"
            className="gap-1.5 border-red-300 text-red-700 hover:bg-red-50 hover:text-red-800"
            disabled={busy !== null || decided !== null}
            onClick={() => decide("rejected")}
          >
            {busy === "rejected" ? <Loader2 className="h-4 w-4 animate-spin" /> : <X className="h-4 w-4" />} Rejeter
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}
