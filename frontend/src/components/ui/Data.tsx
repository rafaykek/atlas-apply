import { ExternalLink, Quote } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { Link } from "react-router";
import { cn } from "@/lib/cn";
import {
  countryName,
  formatDate,
  formatDateTime,
  formatSalaryRaw,
  formatScore,
  formatUsd,
  formatUsdAnnual,
  hostname,
  relativeTime,
  scoreBand,
  shortAge,
} from "@/lib/format";
import { Tooltip } from "./Tooltip";

// --- clock -----------------------------------------------------------------------------------------

let nowListeners = new Set<(n: number) => void>();
let nowTimer: number | null = null;

/** Shared 30s ticker so relative times stay fresh without one interval per cell. */
export function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    nowListeners.add(setNow);
    if (nowTimer === null) {
      nowTimer = window.setInterval(() => {
        const n = Date.now();
        nowListeners.forEach((l) => l(n));
      }, 30_000);
    }
    return () => {
      nowListeners.delete(setNow);
      if (nowListeners.size === 0 && nowTimer !== null) {
        window.clearInterval(nowTimer);
        nowTimer = null;
        nowListeners = new Set();
      }
    };
  }, []);
  return now;
}

export function RelativeTime({
  iso,
  short,
  className,
  prefix,
}: {
  iso: string | null | undefined;
  short?: boolean;
  className?: string;
  prefix?: string;
}) {
  const now = useNow();
  if (!iso) return <span className={cn("text-fg-4", className)}>—</span>;
  return (
    <Tooltip content={formatDateTime(iso)}>
      <time dateTime={iso} className={cn("tnum whitespace-nowrap", className)}>
        {prefix}
        {short ? shortAge(iso, now) : relativeTime(iso, now)}
      </time>
    </Tooltip>
  );
}

export function DateText({ iso, className }: { iso: string | null | undefined; className?: string }) {
  if (!iso) return <span className={cn("text-fg-4", className)}>—</span>;
  return (
    <time dateTime={iso} title={formatDateTime(iso)} className={cn("tnum whitespace-nowrap", className)}>
      {formatDate(iso)}
    </time>
  );
}

// --- money -------------------------------------------------------------------------------------------

export interface SalaryLike {
  salary_min: number | null;
  salary_max: number | null;
  salary_currency: string | null;
  salary_period: string | null;
  salary_usd_annual_min: number | null;
  salary_usd_annual_max: number | null;
}

/**
 * Salary: normalised USD/yr first (comparable across postings), raw posting value second.
 * `layout="inline"` for table cells (raw value in tooltip), `"stacked"` for detail views.
 */
export function Money({
  value,
  layout = "inline",
  className,
  emptyLabel = "Not listed",
}: {
  value: SalaryLike;
  layout?: "inline" | "stacked";
  className?: string;
  emptyLabel?: string;
}) {
  const usd = formatUsdAnnual(value.salary_usd_annual_min, value.salary_usd_annual_max);
  const raw = formatSalaryRaw(value.salary_min, value.salary_max, value.salary_currency, value.salary_period);
  const rawIsUsdAnnual = value.salary_currency === "USD" && (value.salary_period === "year" || !value.salary_period);
  if (!usd && !raw) return <span className={cn("text-fg-4", className)}>{emptyLabel}</span>;
  if (layout === "stacked") {
    return (
      <div className={cn("min-w-0", className)}>
        <div className="tnum text-sm font-medium text-fg">{usd ? `${usd} / yr` : raw}</div>
        {raw && usd && !rawIsUsdAnnual && <div className="tnum text-xs text-fg-3">Posted as {raw}</div>}
        {!usd && raw && <div className="text-xs text-fg-3">No USD conversion yet</div>}
      </div>
    );
  }
  const content = usd ?? raw;
  const tip = raw && usd && !rawIsUsdAnnual ? `Posted as ${raw} · normalised to USD per year` : usd ? "USD per year" : "As posted";
  return (
    <Tooltip content={tip}>
      <span className={cn("tnum whitespace-nowrap text-fg", className)}>{content}</span>
    </Tooltip>
  );
}

export function Usd({ value, className }: { value: number | null | undefined; className?: string }) {
  return <span className={cn("tnum", className)}>{formatUsd(value)}</span>;
}

// --- scores --------------------------------------------------------------------------------------------

/**
 * 0–100 score: tabular numeral + a short single-hue bar (sequential encoding: stronger = more ink).
 * Text stays in text tokens; only the mark carries colour.
 */
export function ScoreBar({
  score,
  className,
  showBar = true,
  width = 36,
  label,
  high = 70,
  mid = 50,
}: {
  score: number | null | undefined;
  className?: string;
  showBar?: boolean;
  width?: number;
  label?: string;
  high?: number;
  mid?: number;
}) {
  const band = scoreBand(score, high, mid);
  const pct = score === null || score === undefined ? 0 : Math.max(0, Math.min(100, score));
  const fill =
    band === "high" ? "bg-chart-1" : band === "mid" ? "bg-chart-1 opacity-55" : band === "low" ? "bg-fg-4" : "bg-transparent";
  return (
    <span
      className={cn("inline-flex items-center gap-2", className)}
      aria-label={label ? `${label}: ${formatScore(score)}` : undefined}
    >
      <span className={cn("tnum w-6 text-right text-sm", band === "none" ? "text-fg-4" : band === "low" ? "text-fg-3" : "text-fg")}>
        {formatScore(score)}
      </span>
      {showBar && (
        <span className="relative h-1 overflow-hidden rounded-full bg-surface-3" style={{ width }} aria-hidden>
          <span className={cn("absolute inset-y-0 left-0 rounded-full", fill)} style={{ width: `${pct}%` }} />
        </span>
      )}
    </span>
  );
}

/** Labelled dimension bar for match breakdowns. */
export function DimensionBar({ label, score, note }: { label: ReactNode; score: number; note?: string }) {
  const pct = Math.max(0, Math.min(100, score));
  const band = scoreBand(score);
  return (
    <div className="grid grid-cols-[minmax(0,140px)_1fr_32px] items-center gap-3">
      <span className="truncate text-sm text-fg-2" title={typeof label === "string" ? label : undefined}>
        {label}
      </span>
      <Tooltip content={note}>
        <span className="relative h-1.5 overflow-hidden rounded-full bg-surface-3">
          <span
            className={cn("absolute inset-y-0 left-0 rounded-full", band === "high" ? "bg-chart-1" : band === "mid" ? "bg-chart-1 opacity-55" : "bg-fg-4")}
            style={{ width: `${pct}%` }}
          />
        </span>
      </Tooltip>
      <span className="tnum text-right text-sm text-fg">{Math.round(score)}</span>
    </div>
  );
}

// --- meter -----------------------------------------------------------------------------------------------

/** Ratio against a limit (budget). Fill carries severity; track is a lighter step of the same ramp. */
export function Meter({
  value,
  max,
  className,
  height = 6,
  label,
}: {
  value: number;
  max: number;
  className?: string;
  height?: number;
  label?: string;
}) {
  const ratio = max > 0 ? value / max : 0;
  const pct = Math.max(0, Math.min(100, ratio * 100));
  const fill = ratio >= 1 ? "bg-crit" : ratio >= 0.8 ? "bg-warn" : "bg-chart-1";
  return (
    <div
      role="meter"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={max}
      aria-valuenow={value}
      className={cn("relative w-full overflow-hidden rounded-full bg-chart-1-soft", className)}
      style={{ height }}
    >
      <div className={cn("absolute inset-y-0 left-0 rounded-full transition-[width] duration-500", fill)} style={{ width: `${pct}%` }} />
    </div>
  );
}

// --- evidence ----------------------------------------------------------------------------------------------

export function EvidenceQuote({
  quote,
  source,
  url,
  className,
}: {
  quote: string;
  source?: string | null;
  url?: string | null;
  className?: string;
}) {
  return (
    <figure className={cn("group relative rounded-md border border-line bg-surface-2/60 py-2 pr-3 pl-8", className)}>
      <Quote className="absolute top-2.5 left-2.5 size-3 text-fg-4" aria-hidden />
      <blockquote className="text-sm leading-5 text-fg-2">{quote}</blockquote>
      {(source || url) && (
        <figcaption className="mt-1 flex items-center gap-1 text-xs text-fg-3">
          <span>{source}</span>
          {url && (
            <a
              href={url}
              target="_blank"
              rel="noreferrer noopener"
              className="inline-flex items-center gap-0.5 text-accent-text hover:underline"
            >
              {source ? "·" : ""} {hostname(url)}
              <ExternalLink className="size-3" />
            </a>
          )}
        </figcaption>
      )}
    </figure>
  );
}

// --- geography ------------------------------------------------------------------------------------------------

export function CountryChip({ code, showName, className }: { code: string; showName?: boolean; className?: string }) {
  const name = countryName(code);
  const chip = (
    <span
      className={cn(
        "inline-flex h-5 items-center gap-1 rounded-[4px] border border-line bg-surface px-1 font-mono text-[10.5px] font-medium tracking-tight text-fg-2",
        className,
      )}
    >
      {code.toUpperCase()}
      {showName && <span className="font-sans text-2xs font-normal tracking-normal text-fg-3">{name}</span>}
    </span>
  );
  return showName ? chip : <Tooltip content={name}>{chip}</Tooltip>;
}

export function CountryList({ codes, max = 3, className }: { codes: string[]; max?: number; className?: string }) {
  if (!codes || codes.length === 0) return <span className="text-fg-4">—</span>;
  const shown = codes.slice(0, max);
  const rest = codes.slice(max);
  return (
    <span className={cn("inline-flex items-center gap-1", className)}>
      {shown.map((c) => (
        <CountryChip key={c} code={c} />
      ))}
      {rest.length > 0 && (
        <Tooltip content={rest.map(countryName).join(", ")}>
          <span className="text-2xs text-fg-3">+{rest.length}</span>
        </Tooltip>
      )}
    </span>
  );
}

// --- links ----------------------------------------------------------------------------------------------------

export function ExternalA({ href, children, className }: { href: string; children?: ReactNode; className?: string }) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noreferrer noopener"
      onClick={(e) => e.stopPropagation()}
      className={cn("inline-flex items-center gap-1 text-accent-text hover:underline [&_svg]:size-3", className)}
    >
      {children ?? hostname(href)}
      <ExternalLink />
    </a>
  );
}

export function EntityLink({ to, children, className }: { to: string; children: ReactNode; className?: string }) {
  return (
    <Link
      to={to}
      onClick={(e) => e.stopPropagation()}
      className={cn("text-fg underline-offset-4 decoration-line-strong hover:underline", className)}
    >
      {children}
    </Link>
  );
}
