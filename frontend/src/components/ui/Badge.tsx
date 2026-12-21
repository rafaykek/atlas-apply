import type { ReactNode } from "react";
import { cn } from "@/lib/cn";
import type { Tone } from "@/lib/enums";

/** Quiet, neutral label (identity, not state). Hairline border, no fill. */
export function Badge({
  children,
  className,
  icon,
  title,
  mono,
}: {
  children: ReactNode;
  className?: string;
  icon?: ReactNode;
  title?: string;
  mono?: boolean;
}) {
  return (
    <span
      title={title}
      className={cn(
        "inline-flex h-5 max-w-full items-center gap-1 rounded-[5px] border border-line px-1.5 text-2xs font-medium whitespace-nowrap text-fg-2 [&_svg]:size-3 [&_svg]:shrink-0 [&_svg]:text-fg-3",
        mono && "font-mono text-[10.5px] tracking-tight",
        className,
      )}
    >
      {icon}
      <span className="truncate">{children}</span>
    </span>
  );
}

const dotTone: Record<Tone, string> = {
  neutral: "bg-neutral-dot",
  muted: "bg-fg-4",
  accent: "bg-chart-1",
  good: "bg-good",
  warn: "bg-warn",
  serious: "bg-serious",
  crit: "bg-crit",
};

const softTone: Record<Tone, string> = {
  neutral: "bg-surface-2 text-fg-2 border-line",
  muted: "bg-surface-2 text-fg-3 border-line",
  accent: "bg-accent-soft text-accent-text border-transparent",
  good: "bg-good-soft text-good-text border-transparent",
  warn: "bg-warn-soft text-warn-text border-transparent",
  serious: "bg-serious-soft text-serious-text border-transparent",
  crit: "bg-crit-soft text-crit-text border-transparent",
};

export const toneText: Record<Tone, string> = {
  neutral: "text-fg-2",
  muted: "text-fg-3",
  accent: "text-accent-text",
  good: "text-good-text",
  warn: "text-warn-text",
  serious: "text-serious-text",
  crit: "text-crit-text",
};

export function Dot({ tone, pulse, className }: { tone: Tone; pulse?: boolean; className?: string }) {
  return (
    <span
      aria-hidden
      className={cn("inline-block size-1.5 shrink-0 rounded-full", dotTone[tone], pulse && "animate-pulse-dot", className)}
    />
  );
}

/**
 * State indicator: coloured dot (or icon) + label. Colour never carries meaning alone.
 * `soft` adds a tinted wash for states that need attention.
 */
export function StatusPill({
  tone,
  label,
  icon,
  soft,
  pulse,
  title,
  className,
}: {
  tone: Tone;
  label: ReactNode;
  icon?: ReactNode;
  soft?: boolean;
  pulse?: boolean;
  title?: string;
  className?: string;
}) {
  if (soft) {
    return (
      <span
        title={title}
        className={cn(
          "inline-flex h-5 items-center gap-1 rounded-[5px] border px-1.5 text-2xs font-medium whitespace-nowrap [&_svg]:size-3",
          softTone[tone],
          className,
        )}
      >
        {icon ?? <Dot tone={tone} pulse={pulse} />}
        {label}
      </span>
    );
  }
  return (
    <span
      title={title}
      className={cn("inline-flex items-center gap-1.5 text-xs whitespace-nowrap text-fg-2 [&_svg]:size-3.5", className)}
    >
      {icon ? <span className={cn("inline-flex", toneText[tone])}>{icon}</span> : <Dot tone={tone} pulse={pulse} />}
      {label}
    </span>
  );
}

/** Small numeric counter for nav items, tabs, segments. */
export function Count({ value, tone = "neutral", className }: { value: number | null | undefined; tone?: "neutral" | "accent"; className?: string }) {
  if (value === null || value === undefined) return null;
  return (
    <span
      className={cn(
        "tnum inline-flex h-[18px] min-w-[18px] items-center justify-center rounded-full px-1.5 text-[11px] leading-none font-medium",
        tone === "accent" ? "bg-accent text-accent-fg" : "bg-surface-3 text-fg-2",
        className,
      )}
    >
      {value > 999 ? "999+" : value}
    </span>
  );
}
