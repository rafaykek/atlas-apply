import * as RP from "@radix-ui/react-popover";
import { Check, ChevronDown, Plus, X } from "lucide-react";
import { useMemo, useState, type ReactNode } from "react";
import { cn } from "@/lib/cn";
import { formatNumber } from "@/lib/format";
import { Checkbox } from "./Checkbox";
import { Input } from "./Input";
import { PopoverContent } from "./Popover";

export interface FilterOption {
  value: string;
  label: ReactNode;
  /** Plain-text label used for search + summaries. */
  text?: string;
  count?: number;
  hint?: ReactNode;
}

function optionText(o: FilterOption): string {
  return o.text ?? (typeof o.label === "string" ? o.label : o.value);
}

/** Row of filters above the content they scope. */
export function Toolbar({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cn("flex flex-wrap items-center gap-1.5", className)}>{children}</div>;
}

function triggerClass(active: boolean) {
  return cn(
    "group inline-flex h-7 max-w-[280px] items-center gap-1.5 rounded-md border px-2 text-xs font-medium whitespace-nowrap transition-colors duration-100",
    "[&_svg]:size-3.5 [&_svg]:shrink-0 data-[state=open]:bg-surface-2",
    active
      ? "border-line-strong bg-surface text-fg shadow-[0_1px_1px_rgba(0,0,0,0.03)] hover:bg-surface-2"
      : "border-dashed border-line-strong text-fg-3 hover:border-fg-4 hover:text-fg",
  );
}

function ClearX({ onClear, label }: { onClear: () => void; label: string }) {
  return (
    <span
      role="button"
      tabIndex={0}
      aria-label={`Clear ${label} filter`}
      onClick={(e) => {
        e.stopPropagation();
        e.preventDefault();
        onClear();
      }}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          e.stopPropagation();
          onClear();
        }
      }}
      className="-mr-1 ml-0.5 flex size-4 items-center justify-center rounded text-fg-3 hover:bg-surface-3 hover:text-fg [&_svg]:!size-3"
    >
      <X />
    </span>
  );
}

/**
 * Multi- or single-select filter in a popover. Shows facet counts and a search box for long lists.
 */
export function FilterSelect({
  label,
  options,
  value,
  onChange,
  multiple = true,
  searchable,
  icon,
  summary,
  align = "start",
}: {
  label: string;
  options: FilterOption[];
  value: string[];
  onChange: (v: string[]) => void;
  multiple?: boolean;
  searchable?: boolean;
  icon?: ReactNode;
  /** Custom text when active. */
  summary?: string;
  align?: "start" | "end";
}) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const active = value.length > 0;
  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase();
    if (!needle) return options;
    return options.filter((o) => optionText(o).toLowerCase().includes(needle) || o.value.toLowerCase().includes(needle));
  }, [options, q]);
  const showSearch = searchable ?? options.length > 8;

  const selectedText =
    summary ??
    (value.length === 1
      ? optionText(options.find((o) => o.value === value[0]) ?? { value: value[0]!, label: value[0]! })
      : `${value.length} selected`);

  const toggle = (v: string) => {
    if (!multiple) {
      onChange(value[0] === v ? [] : [v]);
      setOpen(false);
      return;
    }
    onChange(value.includes(v) ? value.filter((x) => x !== v) : [...value, v]);
  };

  return (
    <RP.Root
      open={open}
      onOpenChange={(o) => {
        setOpen(o);
        if (!o) setQ("");
      }}
    >
      <RP.Trigger className={triggerClass(active)}>
        {active ? icon : <Plus />}
        <span className={cn(active && "text-fg-3")}>{label}</span>
        {active && (
          <>
            <span className="h-3 w-px bg-line-strong" />
            <span className="truncate">{selectedText}</span>
            <ClearX onClear={() => onChange([])} label={label} />
          </>
        )}
      </RP.Trigger>
      <PopoverContent align={align} className="w-[260px] p-0">
        {showSearch && (
          <div className="border-b border-line p-1.5">
            <Input
              autoFocus
              inputSize="sm"
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder={`Filter ${label.toLowerCase()}…`}
              className="border-transparent shadow-none focus:ring-0"
            />
          </div>
        )}
        <div role="listbox" aria-multiselectable={multiple} className="max-h-[300px] overflow-y-auto p-1">
          {filtered.length === 0 && <p className="px-2 py-6 text-center text-xs text-fg-3">No matches</p>}
          {filtered.map((o) => {
            const checked = value.includes(o.value);
            return (
              <button
                key={o.value}
                type="button"
                role="option"
                aria-selected={checked}
                onClick={() => toggle(o.value)}
                className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm text-fg hover:bg-surface-2 focus-visible:bg-surface-2 focus-visible:outline-none"
              >
                {multiple ? (
                  <Checkbox checked={checked} onCheckedChange={() => toggle(o.value)} aria-label={optionText(o)} />
                ) : (
                  <Check className={cn("size-3.5", checked ? "text-fg" : "text-transparent")} strokeWidth={2.5} />
                )}
                <span className="min-w-0 flex-1">
                  <span className="block truncate">{o.label}</span>
                  {o.hint && <span className="block truncate text-xs text-fg-3">{o.hint}</span>}
                </span>
                {o.count !== undefined && <span className="tnum text-xs text-fg-3">{formatNumber(o.count)}</span>}
              </button>
            );
          })}
        </div>
        {multiple && value.length > 0 && (
          <div className="flex items-center justify-between border-t border-line px-2 py-1.5">
            <span className="text-xs text-fg-3">{value.length} selected</span>
            <button type="button" onClick={() => onChange([])} className="text-xs text-fg-2 hover:text-fg">
              Clear
            </button>
          </div>
        )}
      </PopoverContent>
    </RP.Root>
  );
}

/**
 * Threshold filter ("Salary ≥ $60k", "Match ≥ 70"): presets + custom value.
 */
export function ThresholdFilter({
  label,
  value,
  onChange,
  presets,
  format,
  unit,
  icon,
  inputPrefix,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  presets: number[];
  format: (n: number) => string;
  unit?: string;
  icon?: ReactNode;
  inputPrefix?: string;
}) {
  const [open, setOpen] = useState(false);
  const [custom, setCustom] = useState("");
  const active = value !== "";
  const n = Number(value);
  return (
    <RP.Root open={open} onOpenChange={setOpen}>
      <RP.Trigger className={triggerClass(active)}>
        {active ? icon : <Plus />}
        <span className={cn(active && "text-fg-3")}>{label}</span>
        {active && (
          <>
            <span className="h-3 w-px bg-line-strong" />
            <span className="tnum">≥ {format(n)}</span>
            <ClearX onClear={() => onChange("")} label={label} />
          </>
        )}
      </RP.Trigger>
      <PopoverContent className="w-[220px] p-1">
        {presets.map((p) => (
          <button
            key={p}
            type="button"
            onClick={() => {
              onChange(String(p));
              setOpen(false);
            }}
            className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm text-fg hover:bg-surface-2"
          >
            <Check className={cn("size-3.5", active && n === p ? "text-fg" : "text-transparent")} strokeWidth={2.5} />
            <span className="tnum">≥ {format(p)}</span>
          </button>
        ))}
        <form
          className="mt-1 flex items-center gap-1.5 border-t border-line px-1 pt-2 pb-1"
          onSubmit={(e) => {
            e.preventDefault();
            const v = Number(custom);
            if (!Number.isNaN(v) && custom !== "") {
              onChange(String(v));
              setOpen(false);
              setCustom("");
            }
          }}
        >
          <Input
            inputSize="sm"
            type="number"
            inputMode="numeric"
            placeholder={`Custom${unit ? ` (${unit})` : ""}`}
            value={custom}
            onChange={(e) => setCustom(e.target.value)}
            leading={inputPrefix ? <span className="text-xs">{inputPrefix}</span> : undefined}
          />
        </form>
      </PopoverContent>
    </RP.Root>
  );
}

/** Small "Clear filters" text button shown when any filter is active. */
export function ClearFilters({ onClear, show }: { onClear: () => void; show: boolean }) {
  if (!show) return null;
  return (
    <button
      type="button"
      onClick={onClear}
      className="inline-flex h-7 items-center gap-1 rounded-md px-2 text-xs text-fg-3 hover:bg-surface-2 hover:text-fg"
    >
      Clear filters
    </button>
  );
}

export function FilterTriggerIcon() {
  return <ChevronDown />;
}
