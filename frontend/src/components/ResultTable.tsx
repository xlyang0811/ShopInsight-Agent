/**
 * 查询结果表格组件
 * 将后端返回的结构化数据归一化，并对数值列渲染可视化条形。
 * - 上方提供自动图表（可按结构切换）
 * - 导出增强：CSV / JSON（query+sql+result）/ SQL 文件
 * - 结果反馈按钮，回写评测候选池形成可持续积累的飞轮
 */
import { BarChart3, Check, Download, FileCode2, FileJson2, Table2, ThumbsDown, ThumbsUp } from "lucide-react";
import { useMemo, useState } from "react";
import { isJD } from "../lib/agentApi";
import { KpiCards } from "./KpiCards";
import { ResultChart } from "./ResultChart";

type ResultTableProps = {
  data: unknown;
  query?: string;
  sql?: string;
  messageId?: string;
};

function normalizeRows(data: unknown): Array<Record<string, unknown>> {
  if (Array.isArray(data)) {
    return data.map((item, index) =>
      item && typeof item === "object" && !Array.isArray(item)
        ? (item as Record<string, unknown>)
        : { 序号: index + 1, 值: item },
    );
  }

  if (data && typeof data === "object") {
    return [data as Record<string, unknown>];
  }

  return [{ 值: data ?? "" }];
}

function formatCell(value: unknown) {
  if (value === null || value === undefined) return "-";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function isNumeric(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function downloadFile(content: string, filename: string, type: string) {
  const blob = new Blob([content], { type });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

function safeName(text: string) {
  return (text || "query").replace(/[\\/:*?"<>|\s]+/g, "_").slice(0, 30);
}

export function ResultTable({ data, query = "", sql, messageId }: ResultTableProps) {
  const [feedback, setFeedback] = useState<"up" | "down" | null>(null);
  const [sending, setSending] = useState(false);
  const [showExport, setShowExport] = useState(false);
  // 图表与表格互斥：默认表格（精确数值优先），可切到图形视图
  const [view, setView] = useState<"table" | "chart">("table");

  // 京东等级与类型是分类编码，不能作为图表数值或求和。原始接口数据保持不变。
  const rows = useMemo(() => {
    const raw = normalizeRows(data);
    if (!isJD) return raw;
    const labels = new Set(["会员身份", "城市等级", "用户等级", "商品类型", "交易归属", "赠品标识", "品牌编码", "商品编码"]);
    return raw.map((row) => Object.fromEntries(Object.entries(row).map(([key, value]) =>
      [key, key === "会员身份" ? (value === 1 ? "PLUS" : value === 0 ? "非 PLUS" : "未知")
        : key === "交易归属" ? (String(value) === "1" ? "自营" : String(value) === "2" ? "第三方" : "未知")
        : labels.has(key) ? String(value ?? "未知") : value],
    )));
  }, [data]);
  const columns = useMemo(
    () =>
      Array.from(
        rows.reduce((keys, row) => {
          Object.keys(row).forEach((key) => keys.add(key));
          return keys;
        }, new Set<string>()),
      ),
    [rows],
  );

  const numericColumns = useMemo(
    () => columns.filter((col) => rows.some((row) => isNumeric(row[col]))),
    [columns, rows],
  );

  const maxByColumn = useMemo(() => {
    const map: Record<string, number> = {};
    numericColumns.forEach((col) => {
      const values = rows.map((row) => row[col]).filter(isNumeric);
      map[col] = values.length ? Math.max(...values.map((v) => Math.abs(v))) : 0;
    });
    return map;
  }, [numericColumns, rows]);

  if (columns.length === 0) return null;

  const exportCsv = () => {
    const header = columns.join(",");
    const body = rows
      .map((row) => columns.map((col) => `"${formatCell(row[col]).replace(/"/g, '""')}"`).join(","))
      .join("\n");
    downloadFile("\uFEFF" + header + "\n" + body, `${safeName(query)}.csv`, "text/csv;charset=utf-8");
    setShowExport(false);
  };

  const exportJson = () => {
    const payload = {
      query,
      sql: sql ?? null,
      exported_at: new Date().toISOString(),
      result: data,
    };
    downloadFile(
      JSON.stringify(payload, null, 2),
      `${safeName(query)}.json`,
      "application/json;charset=utf-8",
    );
    setShowExport(false);
  };

  const exportSql = () => {
    if (!sql) return;
    downloadFile(sql, `${safeName(query)}.sql`, "text/plain;charset=utf-8");
    setShowExport(false);
  };

  const submitFeedback = async (verdict: "up" | "down") => {
    if (feedback || sending) return;
    setSending(true);
    try {
      const response = await fetch("/api/feedback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          query,
          sql,
          result: data,
          verdict,
          message_id: messageId,
        }),
      });
      if (response.ok) setFeedback(verdict);
    } catch {
      // 反馈是非关键路径，失败时静默处理，不打扰主查询体验
    } finally {
      setSending(false);
    }
  };

  return (
    <section className="relative mt-4 overflow-hidden rounded-xl border border-line bg-base/40">
      {/* 工具行：左侧视图切换，右侧反馈 + 导出；同一文档流避免压盖 */}
      <div className="flex items-center justify-between gap-2 border-b border-line bg-raised/40 px-3 py-1.5">
        <div className="flex rounded-md border border-line bg-base/60 p-0.5">
          <button
            type="button"
            onClick={() => setView("table")}
            className={cn(
              "flex items-center gap-1 rounded px-2 py-1 text-[10px] transition",
              view === "table" ? "bg-brand/10 text-brand-soft" : "text-faint hover:text-subtle",
            )}
            title="以表格查看精确数值"
          >
            <Table2 className="h-3 w-3" aria-hidden="true" />
            表格
          </button>
          <button
            type="button"
            onClick={() => setView("chart")}
            className={cn(
              "flex items-center gap-1 rounded px-2 py-1 text-[10px] transition",
              view === "chart" ? "bg-brand/10 text-brand-soft" : "text-faint hover:text-subtle",
            )}
            title="以图形查看分布与排序"
          >
            <BarChart3 className="h-3 w-3" aria-hidden="true" />
            图表
          </button>
        </div>
        <div className="flex items-center gap-0.5">
        {feedback ? (
          <span className="flex items-center gap-1 rounded-md bg-success/10 px-2 py-1 text-[10px] text-success">
            <Check className="h-3 w-3" aria-hidden="true" />
            已记录
          </span>
        ) : (
          <>
            <button
              type="button"
              onClick={() => submitFeedback("up")}
              disabled={sending}
              className="rounded-md p-1.5 text-faint transition hover:bg-success/10 hover:text-success disabled:opacity-40"
              title="结果正确"
              aria-label="结果正确"
            >
              <ThumbsUp className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
            <button
              type="button"
              onClick={() => submitFeedback("down")}
              disabled={sending}
              className="rounded-md p-1.5 text-faint transition hover:bg-danger/10 hover:text-danger disabled:opacity-40"
              title="结果有误"
              aria-label="结果有误"
            >
              <ThumbsDown className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
          </>
        )}
        <div className="relative">
          <button
            type="button"
            onClick={() => setShowExport((value) => !value)}
            className="flex items-center gap-1 rounded-md p-1.5 text-[10px] text-faint transition hover:bg-wash-strong hover:text-ink"
            title="导出"
            aria-label="导出"
          >
            <Download className="h-3.5 w-3.5" aria-hidden="true" />
            导出
          </button>
          {showExport && (
            <div className="absolute right-0 top-8 z-30 w-36 overflow-hidden rounded-lg border border-line bg-surface shadow-card">
              <button
                type="button"
                onClick={exportCsv}
                className="flex w-full items-center gap-2 px-3 py-2 text-left text-[11px] text-subtle transition hover:bg-wash"
              >
                <Table2 className="h-3.5 w-3.5" aria-hidden="true" />
                结果 CSV
              </button>
              <button
                type="button"
                onClick={exportJson}
                className="flex w-full items-center gap-2 px-3 py-2 text-left text-[11px] text-subtle transition hover:bg-wash"
              >
                <FileJson2 className="h-3.5 w-3.5" aria-hidden="true" />
                问题+结果 JSON
              </button>
              <button
                type="button"
                onClick={exportSql}
                disabled={!sql}
                className="flex w-full items-center gap-2 px-3 py-2 text-left text-[11px] text-subtle transition hover:bg-wash disabled:cursor-not-allowed disabled:opacity-40"
              >
                <FileCode2 className="h-3.5 w-3.5" aria-hidden="true" />
                SQL 文件
              </button>
            </div>
          )}
        </div>
        </div>
      </div>

      <div className="px-4 pt-4">
        {!isJD && <KpiCards data={data} />}
      </div>

      {/* 图表与表格互斥：避免同一份数据在两处重复展示 */}
      {view === "chart" ? (
        <div className="px-2 pb-2">
          <ResultChart data={isJD ? rows : data} />
        </div>
      ) : (
        <div className="max-h-[380px] overflow-auto">
        <table className="min-w-full border-separate border-spacing-0 text-left text-[13px]">
          <thead className="sticky top-0 z-10 bg-raised/95 backdrop-blur">
            <tr>
              {columns.map((column) => (
                <th
                  key={column}
                  scope="col"
                  className={isJD && columns.includes("周期")
                    ? "whitespace-nowrap border-b border-line px-4 py-3 font-semibold text-subtle"
                    : "border-b border-line px-4 py-3 pr-24 font-semibold text-subtle/80"}
                >
                  {column}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, rowIndex) => (
              <tr key={rowIndex} className="transition hover:bg-wash/60">
                {columns.map((column) => {
                  const value = row[column];
                  const numeric = isNumeric(value);
                  const max = maxByColumn[column] || 1;
                  const ratio = numeric ? Math.max(4, (Math.abs(value) / max) * 100) : 0;
                  const isTop = numeric && Math.abs(value) === max && rows.length > 1;

                  return (
                    <td key={column} className="relative border-b border-line/70 px-4 py-3">
                      {numeric && (
                        <span
                          className="animate-bar-grow absolute inset-y-1 left-0 origin-left rounded-r bg-brand/10"
                          style={{ width: `${ratio}%` }}
                          aria-hidden="true"
                        />
                      )}
                      <span
                        className={cn(
                          "relative font-mono tabular-nums",
                          numeric ? "text-ink" : "text-subtle/85",
                          isTop && "font-semibold text-accent",
                        )}
                      >
                        {isJD && typeof value === "number" && ["商品成交额", "客单价", "件均价"].includes(column)
                          ? value.toFixed(2) : formatCell(value)}
                        {isTop && <span className="ml-1.5 text-[10px]">▲</span>}
                      </span>
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
        </div>
      )}
    </section>
  );
}

function cn(...classes: Array<string | false | null | undefined>) {
  return classes.filter(Boolean).join(" ");
}
