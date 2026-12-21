/** Formatting helpers: money (raw + USD/yr), dates, relative time, numbers, scores, countries. */

const nf = new Intl.NumberFormat("en-US");
const compactNf = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });

export function formatNumber(n: number | null | undefined): string {
  if (n === null || n === undefined || Number.isNaN(n)) return "—";
  return nf.format(n);
}

export function formatCompact(n: number | null | undefined): string {
  if (n === null || n === undefined || Number.isNaN(n)) return "—";
  return Math.abs(n) < 10000 ? nf.format(n) : compactNf.format(n);
}

export function formatPercent(ratio: number | null | undefined, digits = 0): string {
  if (ratio === null || ratio === undefined || Number.isNaN(ratio)) return "—";
  return `${(ratio * 100).toFixed(digits)}%`;
}

export function formatUsd(n: number | null | undefined, opts: { cents?: boolean } = {}): string {
  if (n === null || n === undefined || Number.isNaN(n)) return "—";
  const cents = opts.cents ?? Math.abs(n) < 100;
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: cents ? 2 : 0,
    maximumFractionDigits: cents ? 2 : 0,
  }).format(n);
}

const PERIOD_LABEL: Record<string, string> = { year: "yr", month: "mo", week: "wk", day: "day", hour: "hr" };

function currencySymbol(currency: string): string {
  try {
    const parts = new Intl.NumberFormat("en-US", { style: "currency", currency, currencyDisplay: "narrowSymbol" }).formatToParts(0);
    return parts.find((p) => p.type === "currency")?.value ?? `${currency} `;
  } catch {
    return `${currency} `;
  }
}

/** 85000 → "85k", 1250 → "1,250", 1_200_000 → "1.2M" */
function shortAmount(n: number, period: string | null): string {
  if (period === "hour" || period === "day" || n < 1000) return nf.format(Math.round(n));
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(n % 1_000_000 === 0 ? 0 : 1)}M`;
  const k = n / 1000;
  return `${k >= 100 || Number.isInteger(k) ? Math.round(k) : k.toFixed(1)}k`;
}

/** Raw posting salary: "€70k–90k / yr". Returns null when no salary data. */
export function formatSalaryRaw(
  min: number | null,
  max: number | null,
  currency: string | null,
  period: string | null,
): string | null {
  if (min === null && max === null) return null;
  const sym = currency ? currencySymbol(currency) : "";
  const per = period ? ` / ${PERIOD_LABEL[period] ?? period}` : "";
  if (min !== null && max !== null && min !== max) {
    return `${sym}${shortAmount(min, period)}–${shortAmount(max, period)}${per}`;
  }
  const v = (min ?? max) as number;
  return `${sym}${shortAmount(v, period)}${per}`;
}

/** Normalised USD/yr: "$76k–98k". */
export function formatUsdAnnual(min: number | null, max: number | null): string | null {
  if (min === null && max === null) return null;
  if (min !== null && max !== null && Math.round(min / 1000) !== Math.round(max / 1000)) {
    return `$${shortAmount(min, "year")}–${shortAmount(max, "year")}`;
  }
  return `$${shortAmount((min ?? max) as number, "year")}`;
}

// --- dates --------------------------------------------------------------------------------------

export function parseDate(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? null : d;
}

const rtf = new Intl.RelativeTimeFormat("en", { numeric: "auto", style: "narrow" });

export function relativeTime(iso: string | null | undefined, now = Date.now()): string {
  const d = parseDate(iso);
  if (!d) return "—";
  const diff = d.getTime() - now;
  const abs = Math.abs(diff);
  const sec = 1000, min = 60 * sec, hour = 60 * min, day = 24 * hour;
  if (abs < 45 * sec) return diff < 0 ? "just now" : "in a moment";
  if (abs < hour) return rtf.format(Math.round(diff / min), "minute");
  if (abs < day) return rtf.format(Math.round(diff / hour), "hour");
  if (abs < 30 * day) return rtf.format(Math.round(diff / day), "day");
  if (abs < 365 * day) return rtf.format(Math.round(diff / (30 * day)), "month");
  return rtf.format(Math.round(diff / (365 * day)), "year");
}

/** Compact age for dense tables: "3h", "2d", "5mo". */
export function shortAge(iso: string | null | undefined, now = Date.now()): string {
  const d = parseDate(iso);
  if (!d) return "—";
  const abs = Math.abs(now - d.getTime());
  const m = abs / 60000;
  if (m < 60) return `${Math.max(1, Math.round(m))}m`;
  const h = m / 60;
  if (h < 24) return `${Math.round(h)}h`;
  const days = h / 24;
  if (days < 30) return `${Math.round(days)}d`;
  const mo = days / 30;
  if (mo < 12) return `${Math.round(mo)}mo`;
  return `${Math.round(mo / 12)}y`;
}

export function formatDate(iso: string | null | undefined, opts: Intl.DateTimeFormatOptions = {}): string {
  const d = parseDate(iso);
  if (!d) return "—";
  const sameYear = d.getFullYear() === new Date().getFullYear();
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: sameYear ? undefined : "numeric", ...opts });
}

export function formatDateTime(iso: string | null | undefined): string {
  const d = parseDate(iso);
  if (!d) return "—";
  return d.toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

export function formatTime(iso: string | null | undefined): string {
  const d = parseDate(iso);
  if (!d) return "—";
  return d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export function formatInterval(seconds: number): string {
  if (seconds % 86400 === 0) return seconds === 86400 ? "Daily" : `Every ${seconds / 86400} days`;
  if (seconds % 3600 === 0) return seconds === 3600 ? "Hourly" : `Every ${seconds / 3600} h`;
  if (seconds % 60 === 0) return `Every ${seconds / 60} min`;
  return `Every ${seconds}s`;
}

// --- scores ---------------------------------------------------------------------------------------

export type ScoreBand = "high" | "mid" | "low" | "none";

export function scoreBand(score: number | null | undefined, high = 70, mid = 50): ScoreBand {
  if (score === null || score === undefined) return "none";
  if (score >= high) return "high";
  if (score >= mid) return "mid";
  return "low";
}

export function formatScore(score: number | null | undefined): string {
  if (score === null || score === undefined) return "—";
  return String(Math.round(score));
}

// --- countries -------------------------------------------------------------------------------------

let regionNames: Intl.DisplayNames | null = null;
try {
  regionNames = new Intl.DisplayNames(["en"], { type: "region" });
} catch {
  regionNames = null;
}

export function countryName(code: string | null | undefined): string {
  if (!code) return "—";
  const upper = code.toUpperCase();
  if (upper.length !== 2) return code;
  try {
    return regionNames?.of(upper) ?? upper;
  } catch {
    return upper;
  }
}

export function pluralize(n: number, one: string, many = `${one}s`): string {
  return `${formatNumber(n)} ${n === 1 ? one : many}`;
}

export function hostname(url: string | null | undefined): string {
  if (!url) return "";
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}

export function initials(name: string | null | undefined): string {
  if (!name) return "?";
  const parts = name.trim().split(/\s+/).filter(Boolean);
  return ((parts[0]?.[0] ?? "") + (parts.length > 1 ? (parts[parts.length - 1]?.[0] ?? "") : "")).toUpperCase() || "?";
}
