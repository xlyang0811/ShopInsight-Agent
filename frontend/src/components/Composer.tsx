/**
 * 聊天输入区组件
 * 处理问题输入、发送和停止当前流式请求
 */
import { ArrowUp, CornerDownLeft, Sparkles, Square, Workflow } from "lucide-react";
import { FormEvent, KeyboardEvent, useRef } from "react";
import { isJD } from "../lib/agentApi";
import { cn } from "../lib/format";

type ComposerProps = {
  value: string;
  disabled: boolean;
  isStreaming: boolean;
  onChange: (value: string) => void;
  onSubmit: () => void;
  onStop: () => void;
};

export function Composer({
  value,
  disabled,
  isStreaming,
  onChange,
  onSubmit,
  onStop,
}: ComposerProps) {
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!disabled) onSubmit();
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      if (!disabled) onSubmit();
    }
  };

  return (
    <form onSubmit={submit} className="border-t border-line bg-surface/50 px-4 py-4 backdrop-blur-xl">
      <div className="mx-auto mb-2.5 flex max-w-5xl items-center gap-1.5 text-[11px] text-faint">
        <Workflow className="h-3.5 w-3.5" aria-hidden="true" />
        {isJD ? "京东 · 2018 年 3 月，支持区间诊断、两期对比与分组分析" : "智能体自动识别问题类型：查数、口径解释、组合分析均可直接提问"}
      </div>
      <div className={cn(
        "mx-auto flex max-w-5xl items-end gap-3 rounded-2xl border border-line bg-base/70 p-2.5 shadow-card transition",
        "focus-within:border-brand/50 focus-within:shadow-glow",
      )}>
        <div className="hidden h-11 w-11 shrink-0 place-items-center rounded-xl bg-brand/15 text-brand-soft sm:grid">
          <Sparkles className="h-5 w-5" aria-hidden="true" />
        </div>
        <textarea
          aria-label="分析问题"
          ref={textareaRef}
          value={value}
          onChange={(event) => onChange(event.target.value)}
          onKeyDown={onKeyDown}
          rows={1}
          placeholder={isJD ? "例如，3 月 1 日至 8 日的销售额为什么波动？" : "问一个电商数据问题，例如：按品类统计销售额..."}
          className="max-h-36 min-h-11 flex-1 resize-none bg-transparent px-2 py-3 text-[14px] leading-6 text-ink outline-none placeholder:text-faint/70"
        />
        <span className="hidden shrink-0 items-center gap-1 pr-1 text-[10px] text-faint md:inline-flex">
          <CornerDownLeft className="h-3 w-3" aria-hidden="true" />
          发送
        </span>
        <button
          type={isStreaming ? "button" : "submit"}
          onClick={isStreaming ? onStop : undefined}
          disabled={!isStreaming && disabled}
          className={cn(
            "grid h-11 w-11 shrink-0 place-items-center rounded-xl text-white transition focus:outline-none focus:ring-2 focus:ring-brand/50 focus:ring-offset-2 focus:ring-offset-base",
            isStreaming
              ? "bg-danger hover:bg-danger/85"
              : "bg-brand-gradient shadow-glow hover:brightness-110 disabled:cursor-not-allowed disabled:bg-wash disabled:text-faint disabled:shadow-none",
          )}
          title={isStreaming ? "停止" : "发送"}
          aria-label={isStreaming ? "停止" : "发送"}
        >
          {isStreaming ? (
            <Square className="h-4 w-4 fill-current" aria-hidden="true" />
          ) : (
            <ArrowUp className="h-5 w-5" aria-hidden="true" />
          )}
        </button>
      </div>
    </form>
  );
}
