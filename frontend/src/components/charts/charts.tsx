/**
 * Chart kit (dataviz method): one accent hue for the series that matters, de-emphasis gray for
 * context, hairline solid grid, 2px lines, ≤24px bars with 4px rounded data ends, crosshair tooltips
 * on time series, legends for ≥2 series, and a table twin for every plotted chart.
 */
import { useEffect, useState, type ReactNode } from "react";
import {
  Area,
  Bar,
  BarChart,
  CartesianGrid,
  ComposedChart,
  Line,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip as RTooltip,
  XAxis,
  YAxis,
} from "recharts";
import { useTheme } from "@/hooks/useTheme";
import { cn } from "@/lib/cn";
import { formatCompact, formatNumber } from "@/lib/format";
import { Tooltip } from "@/components/ui";

export interface ChartColors {
  series1: string;
  series1Soft: string;
  muted: string;
  grid: string;
  axis: string;
  ink: string;
  surface: string;
  fg: string;
  warn: string;
  crit: string;
}

function read(): ChartColors {
  const s = getComputedStyle(document.documentElement);
  const v = (n: string) => s.getPropertyValue(n).trim();
  return {
    series1: v("--chart-1"),
    series1Soft: v("--chart-1-soft"),
    muted: v("--chart-muted"),
    grid: v("--chart-grid"),
    axis: v("--chart-axis"),
    ink: v("--chart-ink"),
    surface: v("--surface"),
    fg: v("--fg"),
    warn: v("--warn"),
    crit: v("--crit"),
  };
}

/** Resolved token colours (SVG attributes need concrete values); re-read on theme change. */
export function useChartColors(): ChartColors {
  const { resolved } = useTheme();
  const [c, setC] = useState<ChartColors>(read);
  useEffect(() => {
    // data-theme is applied in an effect; read on the next frame.
    const id = requestAnimationFrame(() => setC(read()));
    return () => cancelAnimationFrame(id);
  }, [resolved]);
  return c;
}

const shortDate = (d: string) => {
  const dt = new Date(`${d}T00:00:00`);
  return Number.isNaN(dt.getTime()) ? d : dt.toLocaleDateString("en-GB", { day: "numeric", month: "short" });
};

// --- tooltip -----------------------------------------------------------------------------------------

interface TipPayload {
  name?: string;
  value?: number;
  color?: string;
  dataKey?: string | number;
}

function ChartTip({
  active,
  payload,
  label,
  series,
  format = formatNumber,
}: {
  active?: boolean;
  payload?: TipPayload[];
  label?: string;
  series: { key: string; label: string; color: string; dashed?: boolean }[];
  format?: (n: number) => string;
}) {
  if (!active || !payload?.length) return null;
  return (
    <div className="min-w-[140px] rounded-md border border-line bg-surface px-2.5 py-2 text-xs shadow-pop">
      <div className="mb-1.5 text-fg-3">{label ? shortDate(label) : ""}</div>
      {series.map((s) => {
        const p = payload.find((x) => x.dataKey === s.key);
        if (!p) return null;
        return (
          <div key={s.key} className="flex items-center gap-2 py-0.5">
            <span className="h-0.5 w-3 rounded-full" style={{ background: s.color }} />
            <span className="tnum font-semibold text-fg">{format(Number(p.value ?? 0))}</span>
            <span className="text-fg-3">{s.label}</span>
          </div>
        );
      })}
    </div>
  );
}

export function Legend({ items }: { items: { label: string; color: string; kind?: "line" | "rect" }[] }) {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-fg-3">
      {items.map((i) => (
        <span key={i.label} className="inline-flex items-center gap-1.5">
          {i.kind === "rect" ? (
            <span className="size-2 rounded-[2px]" style={{ background: i.color }} />
          ) : (
            <span className="h-0.5 w-3 rounded-full" style={{ background: i.color }} />
          )}
          {i.label}
        </span>
      ))}
    </div>
  );
}

/** Small "Chart | Table" switch for the table twin. */
export function ViewToggle({ value, onChange }: { value: "chart" | "table"; onChange: (v: "chart" | "table") => void }) {
  return (
    <div className="inline-flex items-center rounded-md border border-line p-0.5 text-2xs">
      {(["chart", "table"] as const).map((v) => (
        <button
          key={v}
          type="button"
          onClick={() => onChange(v)}
          aria-pressed={value === v}
          className={cn("rounded px-1.5 py-0.5 capitalize", value === v ? "bg-surface-3 text-fg" : "text-fg-3 hover:text-fg")}
        >
          {v}
        </button>
      ))}
    </div>
  );
}

export function TableTwin({ columns, rows }: { columns: string[]; rows: (string | number)[][] }) {
  return (
    <div className="max-h-[240px] overflow-y-auto rounded-md border border-line">
      <table className="w-full text-xs">
        <thead className="sticky top-0 bg-surface">
          <tr>
            {columns.map((c, i) => (
              <th key={c} className={cn("border-b border-line px-2.5 py-1.5 font-medium text-fg-3", i === 0 ? "text-left" : "text-right")}>
                {c}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, ri) => (
            <tr key={ri}>
              {r.map((cell, ci) => (
                <td key={ci} className={cn("tnum border-b border-line px-2.5 py-1 last:border-b-0", ci === 0 ? "text-left text-fg-2" : "text-right text-fg")}>
                  {cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// --- time series -------------------------------------------------------------------------------------------

/**
 * Emphasis time series: `primary` in the accent (with a 10% wash), optional `context` series in gray.
 */
export function TrendChart({
  data,
  primary,
  context,
  height = 200,
  format = formatNumber,
  reference,
}: {
  data: Record<string, string | number>[];
  primary: { key: string; label: string };
  context?: { key: string; label: string };
  height?: number;
  format?: (n: number) => string;
  reference?: { value: number; label: string };
}) {
  const c = useChartColors();
  const series = [
    ...(context ? [{ key: context.key, label: context.label, color: c.muted }] : []),
    { key: primary.key, label: primary.label, color: c.series1 },
  ];
  return (
    <div style={{ height }} className="w-full">
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: -12 }}>
          <defs>
            <linearGradient id="wash-1" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={c.series1} stopOpacity={0.12} />
              <stop offset="100%" stopColor={c.series1} stopOpacity={0.02} />
            </linearGradient>
          </defs>
          <CartesianGrid vertical={false} stroke={c.grid} strokeWidth={1} />
          <XAxis
            dataKey="date"
            tickFormatter={shortDate}
            tick={{ fill: c.ink, fontSize: 11 }}
            tickLine={false}
            axisLine={{ stroke: c.axis }}
            minTickGap={28}
            interval="preserveStartEnd"
          />
          <YAxis
            tick={{ fill: c.ink, fontSize: 11 }}
            tickLine={false}
            axisLine={false}
            allowDecimals={false}
            width={44}
            tickFormatter={(v: number) => (Math.abs(v) >= 10000 ? formatCompact(v) : format(v))}
          />
          <RTooltip
            cursor={{ stroke: c.axis, strokeWidth: 1 }}
            content={<ChartTip series={series} format={format} />}
            isAnimationActive={false}
          />
          {reference && (
            <ReferenceLine y={reference.value} stroke={c.warn} strokeWidth={1} ifOverflow="extendDomain" label={{ value: reference.label, position: "insideTopRight", fill: c.ink, fontSize: 10 }} />
          )}
          {context && (
            <Line
              type="monotone"
              dataKey={context.key}
              name={context.label}
              stroke={c.muted}
              strokeWidth={2}
              dot={false}
              activeDot={{ r: 4, fill: c.muted, stroke: c.surface, strokeWidth: 2 }}
              isAnimationActive={false}
            />
          )}
          <Area
            type="monotone"
            dataKey={primary.key}
            name={primary.label}
            stroke={c.series1}
            strokeWidth={2}
            fill="url(#wash-1)"
            dot={false}
            activeDot={{ r: 4, fill: c.series1, stroke: c.surface, strokeWidth: 2 }}
            isAnimationActive={false}
          />
        </ComposedChart>
      </ResponsiveContainer>
    </div>
  );
}

/** Single-series column chart (e.g. spend per day) with an optional same-scale reference line. */
export function ColumnChart({
  data,
  dataKey,
  label,
  height = 180,
  format = formatNumber,
  reference,
}: {
  data: Record<string, string | number>[];
  dataKey: string;
  label: string;
  height?: number;
  format?: (n: number) => string;
  reference?: { value: number; label: string };
}) {
  const c = useChartColors();
  return (
    <div style={{ height }} className="w-full">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: -8 }} barCategoryGap={2}>
          <CartesianGrid vertical={false} stroke={c.grid} />
          <XAxis dataKey="date" tickFormatter={shortDate} tick={{ fill: c.ink, fontSize: 11 }} tickLine={false} axisLine={{ stroke: c.axis }} minTickGap={24} />
          <YAxis tick={{ fill: c.ink, fontSize: 11 }} tickLine={false} axisLine={false} width={48} tickFormatter={(v: number) => format(v)} />
          <RTooltip cursor={{ fill: c.grid, opacity: 0.6 }} content={<ChartTip series={[{ key: dataKey, label, color: c.series1 }]} format={format} />} isAnimationActive={false} />
          {reference && (
            <ReferenceLine y={reference.value} stroke={c.warn} strokeWidth={1} ifOverflow="extendDomain" label={{ value: reference.label, position: "insideTopRight", fill: c.ink, fontSize: 10 }} />
          )}
          <Bar dataKey={dataKey} name={label} fill={c.series1} radius={[4, 4, 0, 0]} maxBarSize={24} isAnimationActive={false} />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

// --- HTML bar lists ------------------------------------------------------------------------------------------

/**
 * Ranked horizontal bars, one hue, value at the tip. Rows keep the order given (e.g. category rank).
 */
export function BarList({
  items,
  format = formatNumber,
  className,
  emphasis,
}: {
  items: { key: string; label: ReactNode; value: number; hint?: string; href?: string; onClick?: () => void; icon?: ReactNode }[];
  format?: (n: number) => string;
  className?: string;
  /** Keys rendered in the accent; others in de-emphasis gray. Defaults to all accent. */
  emphasis?: string[];
}) {
  const max = Math.max(1, ...items.map((i) => i.value));
  return (
    <ul className={cn("space-y-2", className)}>
      {items.map((i) => {
        const pct = (i.value / max) * 100;
        const accent = !emphasis || emphasis.includes(i.key);
        const row = (
          <>
            <div className="flex items-center justify-between gap-3 text-sm">
              <span className="flex min-w-0 items-center gap-1.5 truncate text-fg-2 [&_svg]:size-3.5 [&_svg]:shrink-0 [&_svg]:text-fg-3">
                {i.icon}
                {i.label}
              </span>
              <span className="tnum shrink-0 text-fg">{format(i.value)}</span>
            </div>
            <div className="mt-1 h-2 w-full">
              {i.value > 0 && (
                <div
                  className={cn("h-full rounded-r-[4px] transition-[width] duration-500", accent ? "bg-chart-1" : "bg-chart-muted")}
                  style={{ width: `max(${pct}%, 3px)` }}
                />
              )}
            </div>
          </>
        );
        return (
          <li key={i.key}>
            <Tooltip content={i.hint}>
              {i.onClick ? (
                <button type="button" onClick={i.onClick} className="block w-full rounded-sm text-left hover:opacity-80">
                  {row}
                </button>
              ) : (
                <div>{row}</div>
              )}
            </Tooltip>
          </li>
        );
      })}
    </ul>
  );
}

/** Funnel: ordered stages, one hue, count at the tip and conversion from the previous stage. */
export function Funnel({ stages }: { stages: { key: string; label: string; count: number }[] }) {
  const max = Math.max(1, ...stages.map((s) => s.count));
  return (
    <ol className="space-y-1.5">
      {stages.map((s, idx) => {
        const prev = idx > 0 ? stages[idx - 1]!.count : null;
        const conv = prev && prev > 0 ? s.count / prev : null;
        return (
          <li key={s.key} className="grid grid-cols-[minmax(84px,120px)_1fr_auto] items-center gap-3">
            <span className="truncate text-sm text-fg-2">{s.label}</span>
            <div className="h-5">
              {s.count > 0 && (
                <div className="h-full rounded-r-[4px] bg-chart-1" style={{ width: `max(${(s.count / max) * 100}%, 3px)` }} title={`${s.label}: ${formatNumber(s.count)}`} />
              )}
            </div>
            <span className="flex w-[92px] items-baseline justify-end gap-2">
              <span className="tnum text-sm text-fg">{formatNumber(s.count)}</span>
              <span className="tnum w-9 text-right text-2xs text-fg-3">{conv !== null ? `${Math.round(conv * 100)}%` : ""}</span>
            </span>
          </li>
        );
      })}
    </ol>
  );
}
