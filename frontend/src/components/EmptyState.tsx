/**
 * 首页空状态组件
 * 大标题 + 卡片式样例问题；图标与彩色标签帮助快速识别问题类型
 */
import { ArrowRight, BarChart3, Layers3, Sparkles, TrendingUp } from "lucide-react";
import { isJD } from "../lib/agentApi";

type EmptyStateProps = {
  examples: string[];
  onUseExample: (example: string) => void;
};

const exampleMeta = [
  { icon: TrendingUp, tag: "趋势分析", color: "text-brand-soft", bg: "bg-brand/15" },
  { icon: BarChart3, tag: isJD ? "商品归属" : "品类洞察", color: "text-accent", bg: "bg-accent/15" },
  { icon: Layers3, tag: "TOP 排行", color: "text-warn", bg: "bg-warn/15" },
  { icon: Sparkles, tag: "用户分层", color: "text-brand-soft", bg: "bg-brand/15" },
];

export function EmptyState({ examples, onUseExample }: EmptyStateProps) {
  return (
    <div className="mx-auto flex w-full max-w-4xl flex-col px-6 py-14 sm:py-20 lg:px-10">
      <h1 className="text-balance text-[30px] font-semibold leading-tight tracking-tight sm:text-[46px]">
        用自然语言，
        <span className="bg-brand-gradient bg-clip-text text-transparent">问出数据答案</span>
      </h1>

      <div className="mt-12 flex flex-col gap-3 sm:mt-14">
        {examples.map((example, index) => {
          const meta = exampleMeta[index] ?? exampleMeta[0];
          const Icon = meta.icon;
          return (
            <button
              key={example}
              type="button"
              onClick={() => onUseExample(example)}
              className="group flex items-center gap-4 rounded-2xl border border-line bg-wash px-4 py-4 text-left transition hover:border-brand/40 hover:bg-brand/[0.07] hover:shadow-glow focus:outline-none focus:ring-2 focus:ring-brand/50"
            >
              <span className={`grid h-10 w-10 shrink-0 place-items-center rounded-xl ${meta.bg} ${meta.color}`}>
                <Icon className="h-5 w-5" aria-hidden="true" />
              </span>
              <span className="min-w-0 flex-1">
                <span className={`block text-[10px] font-semibold uppercase tracking-wider ${meta.color}`}>
                  {meta.tag}
                </span>
                <span className="mt-1 block text-[13px] leading-5 text-ink group-hover:text-brand-strong sm:text-[14px]">
                  {example}
                </span>
              </span>
              <ArrowRight
                className="h-4 w-4 shrink-0 text-faint transition group-hover:translate-x-0.5 group-hover:text-brand-soft"
                aria-hidden="true"
              />
            </button>
          );
        })}
      </div>
    </div>
  );
}
