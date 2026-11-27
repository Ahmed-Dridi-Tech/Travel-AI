"use client";

import { FileText, Plus, Trash2, UploadCloud } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ApiError } from "@/lib/api";
import { agentsApi, type KnowledgeBase, type KnowledgeDocument } from "@/lib/agents-api";
import { formatDateTime } from "@/lib/labels";
import { atLeast } from "@/lib/roles";
import { cn } from "@/lib/utils";

const POLL_MS = 5_000;
const ACCEPT = ".pdf,.md,.markdown,.txt,.docx";
const MAX_MB = 10;

const STATUS: Record<KnowledgeDocument["status"], { label: string; className: string }> = {
  pending: { label: "En attente", className: "border-slate-200 bg-slate-100 text-slate-700 hover:bg-slate-100" },
  processing: { label: "Traitement…", className: "border-amber-200 bg-amber-100 text-amber-800 hover:bg-amber-100" },
  ready: { label: "Prêt", className: "border-emerald-200 bg-emerald-100 text-emerald-800 hover:bg-emerald-100" },
  failed: { label: "Échec", className: "border-red-200 bg-red-100 text-red-800 hover:bg-red-100" },
};

const size = (bytes: number) => (bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} Ko` : `${(bytes / 1024 / 1024).toFixed(1)} Mo`);
const inProgress = (d: KnowledgeDocument) => d.status === "pending" || d.status === "processing";

export function KnowledgeManager({ orgId, role }: { orgId: string; role: string }) {
  const [bases, setBases] = useState<KnowledgeBase[] | null>(null);
  const [current, setCurrent] = useState<string | null>(null);
  const [documents, setDocuments] = useState<KnowledgeDocument[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [newName, setNewName] = useState("");
  const [creating, setCreating] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [dragging, setDragging] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const canWrite = atLeast(role, "operator");
  const canDelete = atLeast(role, "admin");

  const unauthorized = (err: unknown) => {
    if (err instanceof ApiError && err.kind === "unauthorized") {
      window.location.href = "/auth/login?next=/dashboard/knowledge";
      return true;
    }
    return false;
  };

  const loadBases = useCallback(async () => {
    try {
      const list = await agentsApi.listKnowledgeBases(orgId);
      setBases(list);
      setCurrent((c) => c ?? list[0]?.id ?? null);
    } catch (err) {
      if (!unauthorized(err)) setError("Impossible de charger les bases de connaissances.");
    }
  }, [orgId]);

  const loadDocuments = useCallback(async () => {
    if (!current) return setDocuments([]);
    try {
      setDocuments(await agentsApi.listDocuments(orgId, current));
    } catch (err) {
      if (!unauthorized(err)) setError("Impossible de charger les documents.");
    }
  }, [orgId, current]);

  useEffect(() => {
    loadBases();
  }, [loadBases]);

  useEffect(() => {
    loadDocuments();
  }, [loadDocuments]);

  // while a document is being processed, look again every 5 seconds
  const waiting = documents.some(inProgress);
  useEffect(() => {
    if (!waiting) return;
    const timer = setInterval(loadDocuments, POLL_MS);
    return () => clearInterval(timer);
  }, [waiting, loadDocuments]);

  const createBase = async (event: React.FormEvent) => {
    event.preventDefault();
    setCreating(true);
    try {
      const kb = await agentsApi.createKnowledgeBase(orgId, { name: newName.trim() });
      setNewName("");
      setBases((list) => [...(list ?? []), kb]);
      setCurrent(kb.id);
      setError(null);
    } catch (err) {
      if (!unauthorized(err)) setError("Création impossible : vérifiez le nom.");
    } finally {
      setCreating(false);
    }
  };

  const upload = async (files: FileList | File[]) => {
    if (!current) return;
    setUploading(true);
    setError(null);
    for (const file of Array.from(files)) {
      if (file.size > MAX_MB * 1024 * 1024) {
        setError(`${file.name} dépasse ${MAX_MB} Mo.`);
        continue;
      }
      try {
        const doc = await agentsApi.uploadDocument(orgId, current, file);
        setDocuments((list) => [doc, ...list]);
      } catch (err) {
        if (unauthorized(err)) return;
        setError(
          err instanceof ApiError && err.status === 422 ? `${file.name} : fichier refusé (PDF, Markdown, texte ou Word lisible, non vide).` : `${file.name} : envoi impossible.`,
        );
      }
    }
    setUploading(false);
    if (input.current) input.current.value = "";
  };

  const remove = async (doc: KnowledgeDocument) => {
    if (!window.confirm(`Supprimer « ${doc.filename} » ? L'agent n'utilisera plus ce document.`)) return;
    try {
      const updated = await agentsApi.deleteDocument(orgId, doc.knowledge_base_id, doc.id);
      setDocuments((list) => list.map((d) => (d.id === updated.id ? updated : d)));
    } catch (err) {
      if (!unauthorized(err)) setError("Suppression impossible.");
    }
  };

  return (
    <div className="h-full overflow-y-auto px-4 py-6 md:px-8">
      <div className="mx-auto max-w-4xl space-y-5">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Connaissances</h1>
          <p className="text-sm text-muted-foreground">Déposez vos documents (PDF, Markdown, texte, Word) : l&apos;agent s&apos;en sert pour répondre. Rattachez une base à une version de l&apos;agent.</p>
        </div>
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}

        <div className="flex flex-wrap items-center gap-2">
          {bases?.map((kb) => (
            <button
              key={kb.id}
              onClick={() => setCurrent(kb.id)}
              aria-pressed={kb.id === current}
              className={cn("rounded-full border px-3 py-1 text-sm", kb.id === current ? "border-primary bg-primary/10 text-primary" : "text-muted-foreground hover:text-foreground")}
            >
              {kb.name}
            </button>
          ))}
          {canWrite && (
            <form onSubmit={createBase} className="flex gap-2">
              <Input value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="Nouvelle base" aria-label="Nom de la nouvelle base" maxLength={100} className="h-9 w-44" />
              <Button type="submit" size="sm" variant="outline" disabled={creating || !newName.trim()} className="gap-1">
                <Plus className="h-4 w-4" /> Créer
              </Button>
            </form>
          )}
        </div>
        {bases?.length === 0 && <p className="py-6 text-center text-sm text-muted-foreground">Aucune base de connaissances.{canWrite ? " Créez-en une pour commencer." : ""}</p>}

        {current && canWrite && (
          <div
            onDragOver={(e) => {
              e.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={(e) => {
              e.preventDefault();
              setDragging(false);
              if (e.dataTransfer.files.length) upload(e.dataTransfer.files);
            }}
            className={cn("flex flex-col items-center gap-2 rounded-xl border-2 border-dashed p-6 text-center transition-colors", dragging ? "border-primary bg-primary/5" : "border-muted-foreground/30")}
          >
            <UploadCloud className="h-7 w-7 text-muted-foreground" />
            <p className="text-sm">Glissez un fichier ici ou</p>
            <Button type="button" variant="outline" size="sm" onClick={() => input.current?.click()} disabled={uploading}>
              {uploading ? "Envoi..." : "Choisir un fichier"}
            </Button>
            <input ref={input} type="file" accept={ACCEPT} multiple hidden onChange={(e) => e.target.files && upload(e.target.files)} aria-label="Fichier à envoyer" />
            <p className="text-xs text-muted-foreground">PDF, MD, TXT ou DOCX · {MAX_MB} Mo maximum</p>
          </div>
        )}

        {current && (
          <div className="grid gap-2">
            {documents.length === 0 && <p className="py-4 text-center text-sm text-muted-foreground">Aucun document dans cette base.</p>}
            {documents.map((doc) => (
              <Card key={doc.id}>
                <CardContent className="flex items-center gap-3 p-3">
                  <FileText className="h-5 w-5 shrink-0 text-muted-foreground" />
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-medium">{doc.filename}</p>
                    <p className="truncate text-xs text-muted-foreground">
                      {size(doc.file_size_bytes)} · {formatDateTime(doc.created_at)}
                      {doc.status === "ready" ? ` · ${doc.chunk_count} passage${doc.chunk_count > 1 ? "s" : ""}` : ""}
                      {doc.status === "failed" && doc.error_message ? ` · ${doc.error_message}` : ""}
                    </p>
                  </div>
                  <Badge className={STATUS[doc.status].className} aria-label={`Statut : ${STATUS[doc.status].label}`}>
                    {STATUS[doc.status].label}
                  </Badge>
                  {canDelete && doc.error_message !== "Deleted" && (
                    <Button type="button" variant="ghost" size="icon" aria-label={`Supprimer ${doc.filename}`} onClick={() => remove(doc)}>
                      <Trash2 className="h-4 w-4" />
                    </Button>
                  )}
                </CardContent>
              </Card>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
