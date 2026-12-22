/**
 * 结果自动图表
 *
 * 根据结果结构自动选择合适的可视化形态，无需用户配置：
 * - 有类别列 + 1~2 个数值列 → 柱状图（分组）
 * - 单行纯数值 → 指标卡
 * - 无法识别维度 → 回退表格（由 ResultTable 承担）
 *
 * 用纯 SVG 实现，避免引入图表库带来的体积与依赖风险。
 */
import { useMemo } from "react";
import { BarChart3 } from "lucide-react";
import { cn } from "../lib/format";

type ResultChartProps = {
  data: unknown;
};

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

function fmt(value: number): string {
  if (Math.abs(value) >= 1e8) return `${(value / 1e8).toFixed(2)}亿`;
  if (Math.abs(value) >= 1e4) return `${(value / 1e4).toFixed(2)}万`;
  return Number.isInteger(value) ? String(value) : value.toFixed(2);
}

const PALETTE = ["#414246", "#a38350", "#934039", "#777269", "#ddc9a8"];

export function ResultChart({ data }: ResultChartProps) {
  const rows = useMemo(() => normalizeRows(data), [data]);

  const { labelKey, valueKeys } = useMemo(() => {
    if (rows.length === 0) return { labelKey: "", valueKeys: [] as string[] };
    const keys = Array.from(rows.reduce((set, row) => {
      Object.keys(row).forEach((key) => set.add(key));
      return set;
    }, new Set<string>()));
    const values = keys.filter((key) => rows.some((row) => isNumeric(row[key])));
    const labels = keys.filter((key) => !values.includes(key));
    return { labelKey: labels[0] ?? "", valueKeys: values.slice(0, 2) };
  }, [rows]);

  // 单行纯数值：渲染指标卡
  const metricOnly = rows.length === 1 && valueKeys.length > 0 && !labelKey;
  const canChart = valueKeys.length > 0 && (labelKey || metricOnly);

  if (!canChart) return null;

  if (metricOnly) {
    const row = rows[0];
    return (
      <div className="mb-3">
        <div className="grid gap-2 sm:grid-cols-2">
          {valueKeys.map((key) => (
            <div key={key} className="rounded-xl border border-line bg-wash px-4 py-3">
              <div className="text-[11px] text-faint">{key}</div>
              <div className="mt-1 font-mono text-[22px] font-semibold tabular-nums text-ink">
                {fmt(Number(row[key]))}
              </div>
            </div>
          ))}
        </div>
      </div>
    );
  }

  // 柱状图：按第一个数值列排序，横向排列，SVG 绘制
  const primary = valueKeys[0];
  const sorted = rows
    .map((row) => ({
      label: String(row[labelKey] ?? "-"),
      values: valueKeys.map((key) => (isNumeric(row[key]) ? row[key] : 0)),
    }))
    .sort((a, b) => b.values[0] - a.values[0])
    .slice(0, 12);

  const maxValue = Math.max(...sorted.flatMap((item) => item.values.map(Math.abs)), 1);
  const barHeight = 22;
  const gap = 12;
  const labelWidth = 96;
  const valueWidth = 56;
  const height = sorted.length * (barHeight + gap) + 8;
  const svgWidth = 620;
  const plotWidth = svgWidth - labelWidth - valueWidth;

  return (
    <div className="mb-3">
      <div className="mb-2 flex items-center">
        <span className="flex items-center gap-1.5 text-[11px] text-faint">
          <BarChart3 className="h-3 w-3" aria-hidden="true" />
          自动图表 · {primary}
          {valueKeys.length > 1 && <span className="text-faint/70">（含 {valueKeys.length} 个指标）</span>}
        </span>
      </div>
      <div className="overflow-x-auto rounded-xl border border-line bg-surface px-3 py-2">
        <svg
          viewBox={`0 0 ${svgWidth} ${height}`}
          className="min-w-[520px]"
          role="img"
          aria-label={`${labelKey} 与 ${valueKeys.join("、")} 的柱状图`}
        >
          {sorted.map((item, rowIndex) => {
            const y = rowIndex * (barHeight + gap) + 4;
            const groupHeight = valueKeys.length > 1 ? barHeight / valueKeys.length - 2 : barHeight;
            return (
              <g key={`${item.label}-${rowIndex}`}>
                <text
                  x={labelWidth - 8}
                  y={y + barHeight / 2 + 4}
                  textAnchor="end"
                  className="fill-subtle"
                  fontSize="11"
                >
                  {item.label.length > 9 ? `${item.label.slice(0, 9)}…` : item.label}
                </text>
                {item.values.map((value, valueIndex) => {
                  const width = Math.max(2, (Math.abs(value) / maxValue) * plotWidth);
                  const barY = valueKeys.length > 1
                    ? y + valueIndex * (groupHeight + 2)
                    : y;
                  const bh = valueKeys.length > 1 ? groupHeight : barHeight;
                  return (
                    <g key={valueKeys[valueIndex]}>
                      <rect
                        x={labelWidth}
                        y={barY}
                        width={width}
                        height={bh}
                        rx={3}
                        fill={PALETTE[valueIndex % PALETTE.length]}
                        opacity="0.85"
                      />
                      <text
                        x={labelWidth + width + 6}
                        y={barY + bh / 2 + 4}
                        className="fill-subtle"
                        fontSize="10"
                      >
                        {fmt(value)}
                      </text>
                    </g>
                  );
                })}
              </g>
            );
          })}
        </svg>
        {valueKeys.length > 1 && (
          <div className="flex flex-wrap gap-3 border-t border-line pt-2">
            {valueKeys.map((key, index) => (
              <span key={key} className="flex items-center gap-1 text-[10px] text-faint">
                <span
                  className={cn("inline-block h-2 w-2 rounded-sm")}
                  style={{ backgroundColor: PALETTE[index % PALETTE.length] }}
                />
                {key}
              </span>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
