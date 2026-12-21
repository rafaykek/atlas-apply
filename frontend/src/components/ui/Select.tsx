import * as RS from "@radix-ui/react-select";
import { Check, ChevronDown } from "lucide-react";
import type { ReactNode } from "react";
import { cn } from "@/lib/cn";

export interface SelectOption {
  value: string;
  label: ReactNode;
  hint?: ReactNode;
  disabled?: boolean;
}

const EMPTY = "__empty__";

export function Select({
  value,
  onValueChange,
  options,
  placeholder = "Select…",
  className,
  size = "md",
  disabled,
  id,
  allowEmpty,
  emptyLabel = "Any",
  align = "start",
  ...aria
}: {
  value: string;
  onValueChange: (v: string) => void;
  options: SelectOption[];
  placeholder?: string;
  className?: string;
  size?: "sm" | "md";
  disabled?: boolean;
  id?: string;
  /** Adds a first option that maps to "" (e.g. "Any"). */
  allowEmpty?: boolean;
  emptyLabel?: string;
  align?: "start" | "end";
  "aria-label"?: string;
}) {
  const v = value === "" && allowEmpty ? EMPTY : value;
  return (
    <RS.Root value={v || undefined} onValueChange={(nv) => onValueChange(nv === EMPTY ? "" : nv)} disabled={disabled}>
      <RS.Trigger
        id={id}
        className={cn(
          "inline-flex w-full min-w-0 items-center justify-between gap-2 rounded-md border border-line-strong bg-surface px-2.5 text-sm text-fg",
          "shadow-[0_1px_1px_rgba(0,0,0,0.02)] transition-[border-color,box-shadow] hover:border-fg-4/60",
          "focus:border-accent focus:ring-3 focus:ring-accent-soft focus:outline-none data-[placeholder]:text-fg-4",
          "disabled:cursor-not-allowed disabled:opacity-60",
          size === "sm" ? "h-7" : "h-8",
          className,
        )}
        {...aria}
      >
        <span className="truncate">
          <RS.Value placeholder={placeholder} />
        </span>
        <RS.Icon>
          <ChevronDown className="size-3.5 text-fg-3" />
        </RS.Icon>
      </RS.Trigger>
      <RS.Portal>
        <RS.Content
          position="popper"
          sideOffset={4}
          align={align}
          collisionPadding={8}
          className="z-[60] max-h-[min(360px,var(--radix-select-content-available-height))] min-w-[var(--radix-select-trigger-width)] animate-pop-in overflow-hidden rounded-lg border border-line bg-surface shadow-pop"
        >
          <RS.Viewport className="p-1">
            {allowEmpty && <Item value={EMPTY} label={<span className="text-fg-3">{emptyLabel}</span>} />}
            {options.map((o) => (
              <Item key={o.value} value={o.value} label={o.label} hint={o.hint} disabled={o.disabled} />
            ))}
          </RS.Viewport>
        </RS.Content>
      </RS.Portal>
    </RS.Root>
  );
}

function Item({ value, label, hint, disabled }: { value: string; label: ReactNode; hint?: ReactNode; disabled?: boolean }) {
  return (
    <RS.Item
      value={value}
      disabled={disabled}
      className="relative flex cursor-default items-center gap-2 rounded-md py-1.5 pr-2 pl-7 text-sm text-fg outline-none select-none data-[disabled]:opacity-50 data-[highlighted]:bg-surface-2"
    >
      <RS.ItemIndicator className="absolute left-2 inline-flex">
        <Check className="size-3.5 text-fg" strokeWidth={2.5} />
      </RS.ItemIndicator>
      <div className="min-w-0">
        <RS.ItemText>{label}</RS.ItemText>
        {hint && <div className="text-xs text-fg-3">{hint}</div>}
      </div>
    </RS.Item>
  );
}
