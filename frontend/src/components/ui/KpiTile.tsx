import { ArrowUpRight } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router";
import { cn } from "@/lib/cn";
import { Skeleton } from "./Skeleton";

/**
 * Stat tile: label · value (semibold, proportional figures, auto-compact) · optional context line.
 * Tiles sit in a hairline grid (see KpiGrid) rather than floating cards.
 */
export function KpiTile({
  label,
  value,
  sub,
  to,
  attention,
  loading,
  hint,
}: {
  label: string;
  value: ReactNode;
  sub?: ReactNode;
  to?: string;
  /** Marks a tile that wants the user's action (e.g. awaiting approval > 0). */
  attention?: boolean;
  loading?: boolean;
  hint?: string;
}) {
  const body = (
    <>
      <div className="flex items-center justify-between gap-2">
        <span className="flex items-center gap-1.5 truncate text-xs text-fg-3" title={hint}>
          {attention && <span className="size-1.5 shrink-0 rounded-full bg-accent" aria-hidden />}
          {label}
        </span>
        {to && (
          <ArrowUpRight className="size-3.5 shrink-0 text-fg-4 opacity-0 transition-opacity duration-150 group-hover/kpi:opacity-100" />
        )}
      </div>
      {loading ? (
        <Skeleton className="mt-2 h-6 w-14" />
      ) : (
        <div className="mt-1 text-[22px] leading-7 font-semibold tracking-[-0.02em] text-fg">{value}</div>
      )}
      <div className="mt-0.5 h-4 truncate text-xs text-fg-3">{loading ? null : sub}</div>
    </>
  );
  const cls = "group/kpi block min-w-0 px-4 py-3.5 transition-colors duration-100";
  if (to) {
    return (
      <Link to={to} className={cn(cls, "hover:bg-surface-2/70 focus-visible:-outline-offset-2")}>
        {body}
      </Link>
    );
  }
  return <div className={cls}>{body}</div>;
}

/** Hairline-divided grid of KPI tiles inside one bordered surface. */
export function KpiGrid({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div
      className={cn(
        "grid overflow-hidden rounded-lg border border-line bg-line [gap:1px]",
        "[&>*]:bg-surface",
        className,
      )}
    >
      {children}
    </div>
  );
}
