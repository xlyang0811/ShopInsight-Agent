/**
 * 结果 KPI 指标卡（方案 C 数据工作台）
 *
 * 从查询结果动态推导摘要指标，不硬编码字段名或数值：
 * - 类别数：结果行数（分组查询的分组数量）
 * - 主数值合计：第一个数值列的总和
 * - 峰值类别：主数值列最大行对应的第一个文本列值
 * - 空值/单值结果自动跳过无法推导的卡片
 *
 * 全部为派生展示，不参与答案判定；答案仍以原始 SQL 结果表为准。
 */
import { useMemo } from "react";
import { formatCompact } from "../lib/format";

type Row = Record<string, unknown>;

function normalizeRows(data: unknown): Row[] {
  if (Array.isArray(data)) {
    return data.filter((item) => item && typeof item === "object" && !Array.isArray(item)) as Row[];
  }
  if (data && typeof data === "object") return [data as Row];
  return [];
}

function isNumeric(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

type Kpi = { label: string; value: string; hint?: string };

function deriveKpis(data: unknown): Kpi[] {
  const rows = normalizeRows(data);
  if (rows.length === 0) return [];

  const keys = Array.from(
    rows.reduce((set, row) => {
      Object.keys(row).forEach((key) => set.add(key));
      return set;
    }, new Set<string>()),
  );
  const numericKeys = keys.filter((key) => rows.some((row) => isNumeric(row[key])));
  const textKeys = keys.filter((key) => !numericKeys.includes(key));

  const kpis: Kpi[] = [];

  // 类别数：多行分组结果才有意义；单行结果用它表达"1 条"
  if (rows.length >= 1) {
    kpis.push({ label: textKeys[0] ? `${textKeys[0]}数` : "结果行数", value: String(rows.length) });
  }

  if (numericKeys.length > 0) {
    const primary = numericKeys[0];
    const numbers = rows.map((row) => row[primary]).filter(isNumeric);
    const sum = numbers.reduce((acc, value) => acc + value, 0);

    if (numbers.length > 1) {
      kpis.push({
        label: `${primary}合计`,
        value: formatCompact(sum),
        hint: `${numbers.length} 项求和`,
      });
    }

    // 峰值类别：主数值最大行 + 第一个文本列
    let maxRow: Row | null = null;
    let maxValue = -Infinity;
    rows.forEach((row) => {
      const value = row[primary];
      if (isNumeric(value) && value > maxValue) {
        maxValue = value;
        maxRow = row;
      }
    });
    if (maxRow && rows.length > 1) {
      const labelKey = textKeys[0];
      const category = labelKey ? String(maxRow[labelKey] ?? "-") : "";
      kpis.push({
        label: `最高${labelKey ? labelKey : primary}`,
        value: category || formatCompact(maxValue),
        hint: `${primary} ${formatCompact(maxValue)}`,
      });
    }
  }

  return kpis.slice(0, 3);
}

export function KpiCards({ data }: { data: unknown }) {
  const kpis = useMemo(() => deriveKpis(data), [data]);
  if (kpis.length === 0) return null;

  return (
    <div className="mb-3 grid gap-2 sm:grid-cols-3">
      {kpis.map((kpi) => (
        <div key={kpi.label} className="rounded-lg bg-wash px-3 py-2.5">
          <div className="text-[11px] text-faint">{kpi.label}</div>
          <div className="mt-1 truncate font-mono text-[19px] font-semibold tabular-nums text-ink" title={kpi.value}>
            {kpi.value}
          </div>
          {kpi.hint && <div className="mt-0.5 truncate text-[10px] text-faint">{kpi.hint}</div>}
        </div>
      ))}
    </div>
  );
}
