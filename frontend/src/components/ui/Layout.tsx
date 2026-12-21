import type { ReactNode } from "react";
import { cn } from "@/lib/cn";

/** Page title row. Deliberately small: the data is the hero, not the header. */
export function PageHeader({
  title,
  description,
  actions,
  children,
  className,
  meta,
}: {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  children?: ReactNode;
  className?: string;
  meta?: ReactNode;
}) {
  return (
    <div className={cn("px-6 pt-5", className)}>
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2.5">
            <h1 className="text-lg font-semibold tracking-[-0.015em] text-fg">{title}</h1>
            {meta}
          </div>
          {description && <p className="mt-0.5 max-w-[720px] text-sm text-fg-3">{description}</p>}
        </div>
        {actions && <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div>}
      </div>
      {children}
    </div>
  );
}

/** A titled region separated by whitespace + hairline — not a floating card. */
export function Section({
  title,
  description,
  actions,
  children,
  className,
  bodyClassName,
}: {
  title?: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  bodyClassName?: string;
}) {
  return (
    <section className={cn("min-w-0", className)}>
      {(title || actions) && (
        <div className="mb-3 flex items-end justify-between gap-3">
          <div className="min-w-0">
            {title && <h2 className="text-sm font-semibold text-fg">{title}</h2>}
            {description && <p className="mt-0.5 text-xs text-fg-3">{description}</p>}
          </div>
          {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
        </div>
      )}
      <div className={bodyClassName}>{children}</div>
    </section>
  );
}

/** Bordered surface for grouped content (tables, chart frames, forms). */
export function Panel({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cn("rounded-lg border border-line bg-surface", className)}>{children}</div>;
}

/** Label/value pairs in a two-column grid. */
export function DefinitionList({
  items,
  className,
  cols = 2,
}: {
  items: { label: ReactNode; value: ReactNode; hidden?: boolean }[];
  className?: string;
  cols?: 1 | 2 | 3;
}) {
  return (
    <dl
      className={cn(
        "grid gap-x-6 gap-y-3",
        cols === 1 ? "grid-cols-1" : cols === 2 ? "grid-cols-1 sm:grid-cols-2" : "grid-cols-2 sm:grid-cols-3",
        className,
      )}
    >
      {items
        .filter((i) => !i.hidden)
        .map((i, idx) => (
          <div key={idx} className="min-w-0">
            <dt className="text-xs text-fg-3">{i.label}</dt>
            <dd className="mt-0.5 min-w-0 text-sm text-fg">{i.value}</dd>
          </div>
        ))}
    </dl>
  );
}

export function Avatar({ name, className }: { name: string | null | undefined; className?: string }) {
  const parts = (name ?? "?").trim().split(/\s+/).filter(Boolean);
  const text = ((parts[0]?.[0] ?? "?") + (parts.length > 1 ? (parts[parts.length - 1]?.[0] ?? "") : "")).toUpperCase();
  return (
    <span
      aria-hidden
      className={cn(
        "inline-flex size-6 shrink-0 items-center justify-center rounded-full border border-line bg-surface-2 text-[10px] font-semibold text-fg-2",
        className,
      )}
    >
      {text}
    </span>
  );
}

export function SegmentedControl<T extends string>({
  value,
  onChange,
  options,
  className,
  size = "sm",
}: {
  value: T;
  onChange: (v: T) => void;
  options: { value: T; label: ReactNode; icon?: ReactNode; title?: string }[];
  className?: string;
  size?: "xs" | "sm";
}) {
  return (
    <div
      role="radiogroup"
      className={cn("inline-flex items-center gap-0.5 rounded-md border border-line bg-surface-2 p-0.5", className)}
    >
      {options.map((o) => {
        const active = o.value === value;
        return (
          <button
            key={o.value}
            type="button"
            role="radio"
            aria-checked={active}
            title={o.title}
            onClick={() => onChange(o.value)}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-[5px] px-2 font-medium transition-[background-color,color,box-shadow] duration-150 [&_svg]:size-3.5",
              size === "xs" ? "h-5 text-xs" : "h-6 text-xs",
              active
                ? "bg-surface text-fg shadow-[0_1px_2px_rgba(0,0,0,0.08),0_0_0_1px_var(--line)]"
                : "text-fg-3 hover:text-fg",
            )}
          >
            {o.icon}
            {o.label}
          </button>
        );
      })}
    </div>
  );
}
