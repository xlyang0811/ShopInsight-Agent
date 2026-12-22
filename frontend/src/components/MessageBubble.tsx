/**
 * 聊天消息气泡组件
 * 组合展示用户问题、智能体回复、与结果表格
 */
import { Bot, Check, Copy, UserRound } from "lucide-react";
import {AnswerText} from "./AnswerText";
import { ResultTable } from "./ResultTable";
import { cn, toClipboardText } from "../lib/format";
import type { ChatMessage } from "../types/agent";

export function MessageBubble({ message, compact = false }: { message: ChatMessage; compact?:boolean }) {
  const isUser = message.role === "user";

  const copy = async () => {
    const text = message.result ? toClipboardText(message.result) : (message.answer ?? message.content);
    await navigator.clipboard.writeText(text);
  };

  return (
    <article className={cn("group flex animate-fade-up gap-3", isUser && "justify-end")}>
      {!isUser && (
        <div className="mt-1 grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-brand-gradient text-white shadow-glow">
          <Bot className="h-4 w-4" aria-hidden="true" />
        </div>
      )}

      <div className={cn("max-w-[940px] flex-1", isUser && "flex max-w-[780px] justify-end")}>
        <div
          className={cn(
            "relative rounded-2xl border px-5 py-4",
            isUser
              ? "border-brand/30 bg-brand-gradient text-white shadow-glow"
              : "border-line bg-surface-gradient text-ink shadow-card",
          )}
        >
          <div className="flex items-start justify-between gap-3">
            <div className="flex items-start gap-2">
              {!isUser && message.status === "done" && (
                <span className="mt-1 grid h-4 w-4 shrink-0 place-items-center rounded-full bg-success/20 text-success">
                  <Check className="h-2.5 w-2.5" aria-hidden="true" />
                </span>
              )}
              {compact && !isUser && message.status==="done" ? <AnswerText text={message.answer || message.content}/> : <p className="whitespace-pre-wrap text-[14px] leading-7">
                {message.answer ?? message.content}
              </p>}
            </div>
            {!isUser && message.status !== "streaming" && (
              <button
                type="button"
                onClick={copy}
                className="shrink-0 rounded-lg p-1.5 text-faint opacity-0 outline-none transition hover:bg-wash-strong hover:text-ink focus:opacity-100 focus:ring-2 focus:ring-brand/40 group-hover:opacity-100"
                title="复制"
                aria-label="复制"
              >
                <Copy className="h-4 w-4" aria-hidden="true" />
              </button>
            )}
          </div>

          {!isUser && message.status === "streaming" && (
            <div className="mt-3 h-1 overflow-hidden rounded-full bg-wash">
              <div className="h-full w-1/3 animate-pulse-soft rounded-full bg-brand-gradient" />
            </div>
          )}

          {compact && !isUser && !!message.steps?.length && !message.insight?.analysis ?
            <details className="mt-3 text-xs text-subtle" open={message.status==="streaming"}>
              <summary className="cursor-pointer">执行进度 · {message.steps.length} 项</summary>
              {message.steps.map(s=><p key={s.step} className="mt-2">{s.step} · {s.status==="success"?"完成":s.status==="running"?"执行中":"异常"}</p>)}
            </details>:null}
          {message.error && (
            <div className="mt-3 rounded-lg border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
              {message.error}
            </div>
          )}

          {!compact && !isUser && <Evidence message={message}/>}
        </div>
      </div>

      {isUser && (
        <div className="mt-1 grid h-9 w-9 shrink-0 place-items-center rounded-xl border border-line bg-raised text-subtle">
          <UserRound className="h-4 w-4" aria-hidden="true" />
        </div>
      )}
    </article>
  );
}

export function Evidence({message}:{message:ChatMessage}) {
  return <>
          {message.result !== undefined && (
            <ResultTable
              data={message.result}
              query={message.query ?? message.content}
              sql={message.insight?.sql}
              messageId={message.id}
            />
          )}
  </>
}
