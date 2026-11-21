"use client";

import { Lock, LogOut, MessageSquare, MessagesSquare, RefreshCw, Sparkles, Zap } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Bar, BarChart, CartesianGrid, Cell, Legend, Pie, PieChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ApiError, rihlaApi, type Analytics } from "@/lib/api";
import { INQUIRY_STATUS_LABELS, INQUIRY_TYPE_LABELS, formatDateTime, formatTime, languageLabel } from "@/lib/labels";
import { PendingApprovals } from "@/components/dashboard/pending-approvals";
import { notifyPendingChanged } from "@/lib/pending-events";
import { cn } from "@/lib/utils";

const PASSWORD_KEY = "rihla_dashboard_pw";
const REFRESH_MS = 30_000;
const COLORS = ["#E63946", "#6366f1", "#f59e0b", "#14b8a6", "#64748b"];

const STATUS_STYLES: Record<string, string> = {
  pending_approval: "border-amber-200 bg-amber-100 text-amber-800 hover:bg-amber-100",
  approved: "border-emerald-200 bg-emerald-100 text-emerald-800 hover:bg-emerald-100",
  rejected: "border-red-200 bg-red-100 text-red-800 hover:bg-red-100",
  pending: "border-amber-200 bg-amber-100 text-amber-800 hover:bg-amber-100",
  handled: "border-emerald-200 bg-emerald-100 text-emerald-800 hover:bg-emerald-100",
  closed: "border-slate-200 bg-slate-100 text-slate-700 hover:bg-slate-100",
};

function readStoredPassword(): string {
  try {
    return localStorage.getItem(PASSWORD_KEY) ?? "";
  } catch {
    return "";
  }
}

function LoginForm({ onSubmit, error, busy }: { onSubmit: (pw: string) => void; error: string | null; busy: boolean }) {
  const [value, setValue] = useState("");
  return (
    <div className="flex h-full items-center justify-center px-4">
      <Card className="w-full max-w-sm shadow-md">
        <CardHeader className="items-center text-center">
          <div className="mb-2 flex h-12 w-12 items-center justify-center rounded-full bg-primary/10 text-primary">
            <Lock className="h-5 w-5" />
          </div>
          <CardTitle className="text-lg">Accès tableau de bord</CardTitle>
          <p className="text-sm text-muted-foreground">Espace réservé à l&apos;agence.</p>
        </CardHeader>
        <CardContent>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (value) onSubmit(value);
            }}
            className="flex flex-col gap-3"
          >
            <Input
              type="password"
              value={value}
              onChange={(e) => setValue(e.target.value)}
              placeholder="Mot de passe"
              autoComplete="current-password"
              aria-label="Mot de passe"
              autoFocus
            />
            {error && <p className="text-sm text-destructive">{error}</p>}
            <Button type="submit" disabled={!value || busy}>
              {busy ? "Vérification..." : "Se connecter"}
            </Button>
          </form>
        </CardContent>
      </Card>
    </div>
  );
}

function Kpi({ label, value, icon: Icon }: { label: string; value: string; icon: typeof Zap }) {
  return (
    <Card>
      <CardContent className="flex items-center justify-between p-5">
        <div>
          <p className="text-sm text-muted-foreground">{label}</p>
          <p className="mt-1 text-2xl font-semibold tracking-tight">{value}</p>
        </div>
        <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-primary/10 text-primary">
          <Icon className="h-5 w-5" />
        </div>
      </CardContent>
    </Card>
  );
}

function Empty({ children }: { children: React.ReactNode }) {
  return <p className="py-8 text-center text-sm text-muted-foreground">{children}</p>;
}

function Dashboard({ data, password, onRefresh, onLogout, refreshing, updatedAt }: {
  data: Analytics;
  password: string;
  onRefresh: () => void;
  onLogout: () => void;
  refreshing: boolean;
  updatedAt: Date | null;
}) {
  const { summary } = data;
  const days = data.conversations_by_day.map((d) => ({ ...d, label: d.date.slice(8, 10) + "/" + d.date.slice(5, 7) }));
  const languages = data.language_distribution.map((l) => ({ name: languageLabel(l.language), value: l.count }));

  return (
    <div className="h-full overflow-y-auto px-4 py-6 md:px-8">
      <div className="mx-auto max-w-6xl space-y-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-2xl font-semibold tracking-tight">📊 Tableau de bord</h1>
            <p className="text-sm text-muted-foreground">
              {data.period_days} derniers jours{updatedAt ? ` · mis à jour à ${formatTime(updatedAt)}` : ""} · actualisation automatique toutes les 30 s
            </p>
          </div>
          <div className="flex gap-2">
            <Button variant="outline" size="sm" onClick={onRefresh} disabled={refreshing} className="gap-1.5">
              <RefreshCw className={cn("h-4 w-4", refreshing && "animate-spin")} />
              Actualiser
            </Button>
            <Button variant="ghost" size="sm" onClick={onLogout} className="gap-1.5 text-muted-foreground">
              <LogOut className="h-4 w-4" />
              <span className="hidden sm:inline">Déconnexion</span>
            </Button>
          </div>
        </div>

        <PendingApprovals password={password} onUnauthorized={onLogout} />

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <Kpi label="Conversations" value={String(summary.total_conversations)} icon={MessagesSquare} />
          <Kpi label="Messages" value={String(summary.total_messages)} icon={MessageSquare} />
          <Kpi label="Taux d'automatisation" value={`${Math.round(summary.automation_rate * 100)} %`} icon={Zap} />
          <Kpi label="Messages / conversation" value={String(summary.avg_messages_per_conversation)} icon={Sparkles} />
        </div>

        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="text-base">Conversations par jour</CardTitle>
            </CardHeader>
            <CardContent>
              <div className="h-64">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={days} margin={{ top: 8, right: 8, left: -20, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="#e2e8f0" />
                    <XAxis dataKey="label" tickLine={false} axisLine={false} fontSize={12} />
                    <YAxis allowDecimals={false} tickLine={false} axisLine={false} fontSize={12} />
                    <Tooltip cursor={{ fill: "#f1f5f9" }} formatter={(value) => [String(value), "Conversations"]} />
                    <Bar dataKey="count" fill="#E63946" radius={[6, 6, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="text-base">Langues</CardTitle>
            </CardHeader>
            <CardContent>
              {languages.length === 0 ? (
                <Empty>Aucune conversation sur la période.</Empty>
              ) : (
                <div className="h-64">
                  <ResponsiveContainer width="100%" height="100%">
                    <PieChart>
                      <Pie data={languages} dataKey="value" nameKey="name" innerRadius={55} outerRadius={85} paddingAngle={2}>
                        {languages.map((_, i) => (
                          <Cell key={i} fill={COLORS[i % COLORS.length]} />
                        ))}
                      </Pie>
                      <Tooltip />
                      <Legend verticalAlign="bottom" iconType="circle" formatter={(value) => <span className="text-sm text-slate-600">{value}</span>} />
                    </PieChart>
                  </ResponsiveContainer>
                </div>
              )}
            </CardContent>
          </Card>
        </div>

        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-base">Demandes récentes (vols & hôtels)</CardTitle>
          </CardHeader>
          <CardContent>
            {data.recent_inquiries.length === 0 ? (
              <Empty>Aucune demande pour le moment.</Empty>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Type</TableHead>
                    <TableHead>Destination</TableHead>
                    <TableHead className="hidden md:table-cell">Message</TableHead>
                    <TableHead>Date</TableHead>
                    <TableHead>Statut</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {data.recent_inquiries.map((q) => (
                    <TableRow key={q.id}>
                      <TableCell className="whitespace-nowrap font-medium">{INQUIRY_TYPE_LABELS[q.inquiry_type] ?? q.inquiry_type}</TableCell>
                      <TableCell>{q.destination ?? "—"}</TableCell>
                      <TableCell dir="auto" className="hidden max-w-xs truncate text-muted-foreground md:table-cell">
                        {q.raw_message}
                      </TableCell>
                      <TableCell className="whitespace-nowrap">{formatDateTime(q.created_at)}</TableCell>
                      <TableCell>
                        <Badge variant="outline" className={STATUS_STYLES[q.status]}>
                          {INQUIRY_STATUS_LABELS[q.status] ?? q.status}
                        </Badge>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-base">Conversations récentes</CardTitle>
          </CardHeader>
          <CardContent>
            {data.recent_conversations.length === 0 ? (
              <Empty>Aucune conversation pour le moment.</Empty>
            ) : (
              <ul className="divide-y">
                {data.recent_conversations.map((c) => (
                  <li key={c.session_id + c.created_at} className="flex items-center justify-between gap-3 py-3">
                    <div className="min-w-0">
                      <p dir="auto" className="truncate text-sm font-medium">{c.first_message}</p>
                      <p className="text-xs text-muted-foreground">
                        {formatDateTime(c.created_at)} · {c.message_count} messages · {c.session_id}
                      </p>
                    </div>
                    <Badge variant="secondary">{languageLabel(c.language)}</Badge>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}

export function DashboardView() {
  const [password, setPassword] = useState<string | null>(null); // null until localStorage was read
  const [data, setData] = useState<Analytics | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);

  const load = useCallback(async (pw: string, remember = false) => {
    setBusy(true);
    try {
      const analytics = await rihlaApi.getAnalytics(pw, 7);
      setData(analytics);
      setUpdatedAt(new Date());
      setError(null);
      setPassword(pw);
      if (remember) {
        try {
          localStorage.setItem(PASSWORD_KEY, pw);
          notifyPendingChanged(); // the nav badge can start counting
        } catch {
          /* storage blocked: the session just will not be remembered */
        }
      }
    } catch (err) {
      if (err instanceof ApiError && err.kind === "unauthorized") {
        try {
          localStorage.removeItem(PASSWORD_KEY);
        } catch {
          /* ignore */
        }
        setData(null);
        setPassword("");
        setError("Mot de passe incorrect.");
      } else {
        setError("Impossible de charger les données. Vérifiez que l'API est démarrée.");
        setPassword((current) => current ?? pw);
      }
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    const stored = readStoredPassword();
    if (stored) load(stored);
    else setPassword("");
  }, [load]);

  useEffect(() => {
    if (!data || !password) return;
    const timer = setInterval(() => load(password), REFRESH_MS);
    return () => clearInterval(timer);
  }, [data, password, load]);

  const logout = () => {
    try {
      localStorage.removeItem(PASSWORD_KEY);
      notifyPendingChanged(); // the badge goes back to zero
    } catch {
      /* ignore */
    }
    setData(null);
    setPassword("");
    setError(null);
  };

  if (password === null) return null; // reading localStorage
  if (!data) {
    if (password && !error) return <div className="flex h-full items-center justify-center text-sm text-muted-foreground">Chargement...</div>;
    return <LoginForm onSubmit={(pw) => load(pw, true)} error={error} busy={busy} />;
  }
  return (
    <>
      {error && <div className="bg-red-50 px-4 py-2 text-center text-sm text-red-800">{error}</div>}
      <Dashboard data={data} password={password} onRefresh={() => load(password)} onLogout={logout} refreshing={busy} updatedAt={updatedAt} />
    </>
  );
}
