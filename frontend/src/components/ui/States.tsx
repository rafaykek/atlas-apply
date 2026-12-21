import { CircleAlert, CloudOff, RefreshCw } from "lucide-react";
import type { ReactNode } from "react";
import { ApiError, errorMessage } from "@/lib/api";
import { cn } from "@/lib/cn";
import { Button } from "./Button";

/** Explains what the agents are doing and when results will appear — never a bare "No data". */
export function EmptyState({
  icon,
  title,
  description,
  action,
  className,
  compact,
}: {
  icon?: ReactNode;
  title: ReactNode;
  description?: ReactNode;
  action?: ReactNode;
  className?: string;
  compact?: boolean;
}) {
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center text-center",
        compact ? "gap-2 px-4 py-8" : "gap-3 px-6 py-16",
        className,
      )}
    >
      {icon && (
        <div className="flex size-9 items-center justify-center rounded-lg border border-line bg-surface text-fg-3 shadow-[0_1px_2px_rgba(0,0,0,0.04)] [&_svg]:size-4">
          {icon}
        </div>
      )}
      <div className="max-w-[420px] space-y-1">
        <p className="text-sm font-medium text-fg">{title}</p>
        {description && <div className="text-sm leading-5 text-fg-3">{description}</div>}
      </div>
      {action && <div className="mt-1 flex items-center gap-2">{action}</div>}
    </div>
  );
}

export function ErrorState({
  error,
  onRetry,
  className,
  compact,
  what,
}: {
  error: unknown;
  onRetry?: () => void;
  className?: string;
  compact?: boolean;
  /** What failed to load, e.g. "jobs". */
  what?: string;
}) {
  const notLive = error instanceof ApiError && error.isNotFound;
  const offline = error instanceof ApiError && error.status === 0;
  return (
    <EmptyState
      compact={compact}
      className={className}
      icon={notLive || offline ? <CloudOff /> : <CircleAlert />}
      title={
        notLive
          ? `${what ? capitalize(what) : "This view"} isn't available yet`
          : offline
            ? "Can't reach the Atlas Apply API"
            : `Couldn't load ${what ?? "this view"}`
      }
      description={
        notLive
          ? "The API endpoint behind this view isn't live on this server yet. It will appear automatically once the backend ships it."
          : offline
            ? "The server isn't responding. Check that the API process is running."
            : errorMessage(error)
      }
      action={
        onRetry ? (
          <Button size="sm" onClick={onRetry} leading={<RefreshCw />}>
            Try again
          </Button>
        ) : undefined
      }
    />
  );
}

function capitalize(s: string) {
  return s.charAt(0).toUpperCase() + s.slice(1);
}

export function Callout({
  tone = "neutral",
  icon,
  title,
  children,
  action,
  className,
}: {
  tone?: "neutral" | "accent" | "warn" | "crit" | "good";
  icon?: ReactNode;
  title?: ReactNode;
  children?: ReactNode;
  action?: ReactNode;
  className?: string;
}) {
  const tones = {
    neutral: "border-line bg-surface-2/70 [&_.callout-icon]:text-fg-3",
    accent: "border-transparent bg-accent-soft [&_.callout-icon]:text-accent-text",
    warn: "border-transparent bg-warn-soft [&_.callout-icon]:text-warn-text",
    crit: "border-transparent bg-crit-soft [&_.callout-icon]:text-crit-text",
    good: "border-transparent bg-good-soft [&_.callout-icon]:text-good-text",
  }[tone];
  return (
    <div className={cn("flex items-start gap-2.5 rounded-lg border px-3 py-2.5 text-sm", tones, className)}>
      {icon && <span className="callout-icon mt-0.5 flex shrink-0 [&_svg]:size-4">{icon}</span>}
      <div className="min-w-0 flex-1">
        {title && <p className="font-medium text-fg">{title}</p>}
        {children && <div className={cn("text-fg-2", title && "mt-0.5")}>{children}</div>}
      </div>
      {action && <div className="shrink-0 self-center">{action}</div>}
    </div>
  );
}
