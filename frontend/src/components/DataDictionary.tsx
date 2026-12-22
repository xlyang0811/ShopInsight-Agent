/**
 * 数据字典视图
 * 让用户知道这个智能体"懂什么"：5 张表、24 个字段、2 个业务指标及其别名口径。
 * 指标口径矛盾（如 AOV 描述金额却依赖数量字段）会显式标注，作为治理案例。
 */
import { AlertTriangle, BookOpen, ChevronRight, Sigma, Table2 } from "lucide-react";
import { useEffect, useState } from "react";
import { cn } from "../lib/format";
import { datasetQuery } from "../lib/agentApi";
import type { DictionaryData } from "../types/agent";

export function DataDictionary() {
  const [data, setData] = useState<DictionaryData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetch("/api/dictionary" + datasetQuery)
      .then((response) => {
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        return response.json();
      })
      .then((payload: DictionaryData) => {
        if (!cancelled) setData(payload);
      })
      .catch((reason: unknown) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : String(reason));
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (error) {
    return (
      <div className="mx-auto max-w-4xl px-5 py-10 lg:px-8">
        <div className="rounded-xl border border-danger/30 bg-danger/10 px-4 py-3 text-sm text-danger">
          数据字典加载失败：{error}
        </div>
      </div>
    );
  }

  if (!data) {
    return (
      <div className="mx-auto max-w-4xl px-5 py-10 lg:px-8">
        <div className="h-40 animate-pulse-soft rounded-xl bg-wash" />
      </div>
    );
  }

  const anomalyCount = data.metrics.filter((metric) => metric.note).length;

  return (
    <div className="mx-auto flex max-w-4xl flex-col gap-6 px-5 py-8 lg:px-8">
      <div className="flex items-end justify-between gap-4">
        <div className="flex items-center gap-3">
          <div className="grid h-10 w-10 place-items-center rounded-xl bg-brand/10 text-brand-soft">
            <BookOpen className="h-5 w-5" aria-hidden="true" />
          </div>
          <div>
            <h2 className="text-[17px] font-semibold tracking-tight">数据字典</h2>
            <p className="mt-0.5 text-[12px] text-faint">
              智能体可见的全部表结构与指标口径
            </p>
          </div>
        </div>
        <div className="flex gap-5 font-mono text-[12px] tabular-nums">
          <Stat value={data.stats.tables} label="表" />
          <Stat value={data.stats.columns} label="字段" />
          <Stat value={data.stats.metrics} label="指标" />
        </div>
      </div>

      {anomalyCount > 0 && (
        <div className="flex items-start gap-2.5 rounded-xl border border-warn/25 bg-warn/[0.06] px-4 py-3">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warn" aria-hidden="true" />
          <p className="text-[12px] leading-5 text-subtle">
            发现 {anomalyCount} 处指标口径疑点，已在下方标注。口径不一致会导致同一问题产生不同答案，
            是 NL2SQL 落地中最常见、也最容易被忽视的问题。
          </p>
        </div>
      )}

      <div className="overflow-hidden rounded-xl border border-line bg-surface/40">
        {data.tables.map((table) => {
          const isOpen = expanded === table.name;
          return (
            <div key={table.name} className="border-b border-line last:border-b-0">
              <button
                type="button"
                onClick={() => setExpanded(isOpen ? null : table.name)}
                className="flex w-full items-center gap-3 px-4 py-3.5 text-left transition hover:bg-wash-strong"
                aria-expanded={isOpen}
              >
                <Table2 className="h-4 w-4 shrink-0 text-brand-soft" aria-hidden="true" />
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-[13px] font-medium text-ink">{table.name}</span>
                    <span className="rounded bg-wash px-1.5 py-0.5 text-[10px] text-faint">
                      {table.role === "fact" ? "事实表" : "维度表"}
                    </span>
                  </div>
                  <p className="mt-0.5 truncate text-[11px] text-faint">{table.description}</p>
                </div>
                <span className="font-mono text-[11px] text-faint">{table.columns.length}</span>
                <ChevronRight
                  className={cn("h-4 w-4 text-faint transition-transform", isOpen && "rotate-90")}
                  aria-hidden="true"
                />
              </button>

              {isOpen && (
                <div className="border-t border-line bg-base/30 px-4 py-2">
                  {table.columns.map((column) => (
                    <div
                      key={column.name}
                      className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-line py-2 last:border-b-0"
                    >
                      <span className="w-[132px] shrink-0 font-mono text-[12px] text-ink/90">
                        {column.name}
                      </span>
                      <span className="w-[64px] shrink-0 text-[10px] text-faint">{column.role}</span>
                      <span className="min-w-0 flex-1 text-[11px] text-subtle">
                        {column.description}
                      </span>
                      <span className="font-mono text-[10px] text-faint">
                        {column.alias.join(" · ")}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          );
        })}
      </div>

      <div className="flex items-center gap-2">
        <Sigma className="h-4 w-4 text-accent" aria-hidden="true" />
        <span className="text-[12px] font-semibold text-subtle">业务指标</span>
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        {data.metrics.map((metric) => (
          <div
            key={metric.name}
            className="rounded-xl border border-line bg-surface/40 p-4"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="font-mono text-[13px] font-semibold text-ink">{metric.name}</span>
              <span className="font-mono text-[10px] text-faint">{metric.alias.join(" · ")}</span>
            </div>
            <p className="mt-2 text-[11px] leading-5 text-subtle">{metric.description}</p>
            <div className="mt-3 font-mono text-[10px] text-faint">
              依赖：{metric.relevant_columns.join(", ")}
            </div>
            {metric.note && (
              <div className="mt-3 flex items-start gap-1.5 rounded-md border border-warn/25 bg-warn/[0.06] px-2 py-1.5">
                <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0 text-warn" aria-hidden="true" />
                <span className="text-[10px] leading-4 text-warn">{metric.note}</span>
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}

function Stat({ value, label }: { value: number; label: string }) {
  return (
    <div className="flex items-baseline gap-1">
      <span className="text-[15px] font-semibold text-ink">{value}</span>
      <span className="text-[11px] text-faint">{label}</span>
    </div>
  );
}
