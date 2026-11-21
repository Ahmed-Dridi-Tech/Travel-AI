import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import { Badge } from "@/components/ui/badge";
import type { LanguageCode } from "@/lib/api";
import { formatTime, isArabic, languageLabel } from "@/lib/labels";
import { RichText } from "@/lib/rich-text";
import { cn } from "@/lib/utils";

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  time: Date;
  language?: LanguageCode;
  error?: boolean;
  /** The reply recorded a flight/hotel request that a human still has to confirm. */
  pendingApproval?: boolean;
}

// Fixed wording (not the model's): no promised delay, nothing is confirmed yet.
export const PENDING_APPROVAL_NOTICE =
  "✅ Votre demande a été transmise à notre équipe. Un conseiller vous contactera pour confirmer les détails.";

export function MessageBubble({ message }: { message: ChatMessage }) {
  const mine = message.role === "user";
  const rtl = isArabic(message.content);

  return (
    <div className={cn("flex items-end gap-2", mine ? "justify-end" : "justify-start")}>
      {!mine && (
        <Avatar className="mb-5 h-7 w-7 shrink-0">
          <AvatarFallback className="bg-primary text-xs font-bold text-primary-foreground">R</AvatarFallback>
        </Avatar>
      )}
      <div className={cn("flex max-w-[85%] flex-col gap-1 md:max-w-[70%]", mine ? "items-end" : "items-start")}>
        <div
          dir={rtl ? "rtl" : "ltr"}
          className={cn(
            "rounded-2xl px-4 py-2.5 text-[15px] leading-relaxed",
            mine
              ? "rounded-br-md bg-indigo-600 text-white shadow-sm"
              : "rounded-bl-md border bg-white text-foreground shadow-sm",
            message.error && "border-destructive/30 bg-red-50 text-red-900",
            message.pendingApproval && "border-2 border-amber-400 bg-amber-50",
          )}
        >
          {mine ? <p className="whitespace-pre-wrap break-words">{message.content}</p> : <RichText text={message.content} />}
          {message.pendingApproval && (
            <p dir="ltr" className="mt-2.5 border-t border-amber-300 pt-2 text-sm font-medium text-amber-900">
              {PENDING_APPROVAL_NOTICE}
            </p>
          )}
        </div>
        <div className="flex items-center gap-1.5 px-1 text-[11px] text-muted-foreground">
          <span>{formatTime(message.time)}</span>
          {message.language && message.language !== "unknown" && (
            <Badge variant="secondary" className="h-4 px-1.5 text-[10px] font-medium">
              {languageLabel(message.language)}
            </Badge>
          )}
        </div>
      </div>
    </div>
  );
}

export function TypingIndicator({ estimateSeconds }: { estimateSeconds: number }) {
  return (
    <div className="flex items-end gap-2" role="status" aria-live="polite">
      <Avatar className="mb-1 h-7 w-7 shrink-0">
        <AvatarFallback className="bg-primary text-xs font-bold text-primary-foreground">R</AvatarFallback>
      </Avatar>
      <div className="flex items-center gap-3 rounded-2xl rounded-bl-md border bg-white px-4 py-3 shadow-sm">
        <span className="flex gap-1" aria-hidden>
          {[0, 1, 2].map((i) => (
            <span
              key={i}
              className="h-1.5 w-1.5 rounded-full bg-slate-400"
              style={{ animation: "typing-bounce 1.2s infinite", animationDelay: `${i * 0.15}s` }}
            />
          ))}
        </span>
        <span className="text-xs text-muted-foreground">Rihla réfléchit... (~{estimateSeconds}s)</span>
      </div>
    </div>
  );
}
