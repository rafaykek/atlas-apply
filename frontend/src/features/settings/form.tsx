import { useMutation, useQueryClient } from "@tanstack/react-query";
import { X } from "lucide-react";
import { useState, type ReactNode } from "react";
import { useSettings } from "@/app/queries";
import { Button, ErrorState, Input, Skeleton } from "@/components/ui";
import { api } from "@/lib/api";
import { cn } from "@/lib/cn";
import { qk } from "@/lib/queryKeys";
import type { Settings, SettingsSection } from "@/lib/types";

/**
 * Draft-and-save state for one settings section. The server copy stays authoritative until
 * the user edits; saving PUTs the whole section and writes the response back into the cache.
 */
export function useSectionForm<K extends SettingsSection>(section: K) {
  const qc = useQueryClient();
  const settings = useSettings();
  const server = settings.data?.[section];
  const [draft, setDraft] = useState<Settings[K] | null>(null);
  const value = (draft ?? server) as Settings[K] | undefined;
  const dirty = draft !== null && JSON.stringify(draft) !== JSON.stringify(server);
  const save = useMutation({
    mutationFn: (body: Settings[K]) => api.settings.update(section, body),
    onSuccess: (res) => {
      qc.setQueryData<Settings>(qk.settings, (old) => (old ? { ...old, [section]: res } : old));
      setDraft(null);
    },
    meta: { successMessage: "Settings saved" },
  });
  const set = (patch: Partial<Settings[K]>) => {
    if (!value) return;
    setDraft({ ...value, ...patch });
  };
  return {
    value,
    set,
    dirty,
    reset: () => setDraft(null),
    save: () => draft && save.mutate(draft),
    saving: save.isPending,
    loading: settings.isLoading,
    error: settings.error,
    refetch: settings.refetch,
  };
}

type Form = ReturnType<typeof useSectionForm>;

/** Loading/error wrapper + sticky save bar for a section form. */
export function SectionForm({ form, children }: { form: Pick<Form, "value" | "loading" | "error" | "refetch" | "dirty" | "reset" | "save" | "saving">; children: ReactNode }) {
  if (form.loading) {
    return (
      <div className="space-y-4">
        {Array.from({ length: 5 }, (_, i) => (
          <Skeleton key={i} className="h-10 w-full" />
        ))}
      </div>
    );
  }
  if (form.error || !form.value) return <ErrorState error={form.error} what="settings" onRetry={() => form.refetch()} />;
  return (
    <div className="pb-20">
      {children}
      <SaveBar dirty={form.dirty} saving={form.saving} onSave={form.save} onReset={form.reset} />
    </div>
  );
}

export function SaveBar({ dirty, saving, onSave, onReset, label = "Save changes" }: { dirty: boolean; saving: boolean; onSave: () => void; onReset: () => void; label?: string }) {
  if (!dirty) return null;
  return (
    <div className="sticky bottom-4 z-20 mt-6 flex animate-[pop-in_140ms_ease-out] items-center justify-between gap-3 rounded-lg border border-line-strong bg-surface px-4 py-2.5 shadow-pop">
      <span className="text-sm text-fg-2">You have unsaved changes</span>
      <div className="flex gap-2">
        <Button size="sm" variant="ghost" onClick={onReset} disabled={saving}>
          Discard
        </Button>
        <Button size="sm" variant="primary" loading={saving} onClick={onSave}>
          {label}
        </Button>
      </div>
    </div>
  );
}

/** Group of settings rows under a heading, on a hairline panel. */
export function FormGroup({ title, description, children, className }: { title: ReactNode; description?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={cn("mb-8", className)}>
      <h2 className="text-sm font-semibold text-fg">{title}</h2>
      {description && <p className="mt-0.5 max-w-[680px] text-xs text-fg-3">{description}</p>}
      <div className="mt-3 divide-y divide-line rounded-lg border border-line bg-surface px-4">{children}</div>
    </section>
  );
}

export function NumberInput({
  value,
  onChange,
  min,
  max,
  step = 1,
  prefix,
  suffix,
  className,
  id,
  nullable,
  "aria-label": ariaLabel,
}: {
  value: number | null;
  onChange: (v: number | null) => void;
  min?: number;
  max?: number;
  step?: number;
  prefix?: ReactNode;
  suffix?: ReactNode;
  className?: string;
  id?: string;
  nullable?: boolean;
  "aria-label"?: string;
}) {
  return (
    <span className={cn("relative flex w-[150px] items-center", className)}>
      {prefix && <span className="pointer-events-none absolute left-2.5 text-sm text-fg-3">{prefix}</span>}
      <input
        id={id}
        type="number"
        inputMode="decimal"
        aria-label={ariaLabel}
        value={value ?? ""}
        min={min}
        max={max}
        step={step}
        onChange={(e) => {
          const raw = e.target.value;
          if (raw === "") return onChange(nullable ? null : 0);
          const n = Number(raw);
          if (!Number.isNaN(n)) onChange(n);
        }}
        className={cn(
          "h-8 w-full rounded-md border border-line-strong bg-surface text-right tnum text-sm text-fg outline-none transition-colors placeholder:text-fg-4 focus:border-accent focus:ring-2 focus:ring-accent/20",
          prefix ? "pl-6" : "pl-2.5",
          suffix ? "pr-12" : "pr-2.5",
        )}
      />
      {suffix && <span className="pointer-events-none absolute right-2.5 text-xs text-fg-3">{suffix}</span>}
    </span>
  );
}

/** Chips + free text. Enter or comma adds; Backspace on an empty field removes the last chip. */
export function TagInput({
  value,
  onChange,
  placeholder,
  transform = (s) => s,
  className,
  "aria-label": ariaLabel,
}: {
  value: string[];
  onChange: (v: string[]) => void;
  placeholder?: string;
  transform?: (s: string) => string;
  className?: string;
  "aria-label"?: string;
}) {
  const [text, setText] = useState("");
  const add = (raw: string) => {
    const parts = raw
      .split(/[,\n]/)
      .map((s) => transform(s.trim()))
      .filter(Boolean)
      .filter((s) => !value.includes(s));
    if (parts.length) onChange([...value, ...parts]);
    setText("");
  };
  return (
    <div
      className={cn(
        "flex min-h-8 w-full flex-wrap items-center gap-1 rounded-md border border-line-strong bg-surface px-1.5 py-1 transition-colors focus-within:border-accent focus-within:ring-2 focus-within:ring-accent/20",
        className,
      )}
    >
      {value.map((v) => (
        <span key={v} className="inline-flex h-6 items-center gap-1 rounded border border-line bg-surface-2 pr-0.5 pl-1.5 text-xs text-fg-2">
          {v}
          <button type="button" aria-label={`Remove ${v}`} onClick={() => onChange(value.filter((x) => x !== v))} className="flex size-4 items-center justify-center rounded text-fg-3 hover:bg-surface-3 hover:text-fg">
            <X className="size-3" />
          </button>
        </span>
      ))}
      <input
        value={text}
        aria-label={ariaLabel}
        onChange={(e) => {
          const v = e.target.value;
          if (v.includes(",")) add(v);
          else setText(v);
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            add(text);
          } else if (e.key === "Backspace" && !text && value.length) {
            onChange(value.slice(0, -1));
          }
        }}
        onBlur={() => text && add(text)}
        placeholder={value.length ? "" : placeholder}
        className="h-6 min-w-[120px] flex-1 bg-transparent px-1 text-sm text-fg outline-none placeholder:text-fg-4"
      />
    </div>
  );
}

/** Range slider in the single accent; value label is tabular. */
export function Slider({ value, onChange, min = 0, max = 100, step = 1, label, format = (n) => String(n) }: { value: number; onChange: (v: number) => void; min?: number; max?: number; step?: number; label: string; format?: (n: number) => string }) {
  return (
    <span className="flex items-center gap-3">
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        aria-label={label}
        onChange={(e) => onChange(Number(e.target.value))}
        className="h-1.5 w-[180px] cursor-pointer accent-[var(--accent)]"
      />
      <span className="w-10 text-right tnum text-sm text-fg">{format(value)}</span>
    </span>
  );
}

/**
 * Weights that must sum to 100 %. Moving one slider rescales the others proportionally so the
 * total stays at exactly 100. Values in/out are fractions (0–1), as stored by the backend.
 */
export function WeightsEditor({ weights, labels, onChange }: { weights: Record<string, number>; labels: Record<string, string>; onChange: (w: Record<string, number>) => void }) {
  const keys = [...Object.keys(labels).filter((k) => k in weights), ...Object.keys(weights).filter((k) => !(k in labels))];
  const pct = Object.fromEntries(keys.map((k) => [k, Math.round((weights[k] ?? 0) * 100)]));
  const total = keys.reduce((s, k) => s + pct[k], 0);

  const change = (key: string, v: number) => {
    const next: Record<string, number> = { ...pct, [key]: v };
    const others = keys.filter((k) => k !== key);
    const remaining = 100 - v;
    const sumOthers = others.reduce((s, k) => s + pct[k], 0);
    for (const k of others) next[k] = sumOthers === 0 ? remaining / others.length : (pct[k] / sumOthers) * remaining;
    // Round, then push any rounding drift onto the largest other weight.
    for (const k of others) next[k] = Math.max(0, Math.round(next[k]));
    const drift = 100 - keys.reduce((s, k) => s + next[k], 0);
    if (drift !== 0 && others.length) {
      const largest = others.reduce((a, b) => (next[a] >= next[b] ? a : b));
      next[largest] = Math.max(0, next[largest] + drift);
    }
    onChange(Object.fromEntries(keys.map((k) => [k, next[k] / 100])));
  };

  return (
    <div className="py-2">
      {keys.map((k) => (
        <div key={k} className="flex items-center justify-between gap-4 py-1.5">
          <span className="text-sm text-fg-2">{labels[k] ?? k}</span>
          <Slider value={pct[k]} onChange={(v) => change(k, v)} label={`${labels[k] ?? k} weight`} format={(n) => `${n}%`} />
        </div>
      ))}
      <div className="mt-1 flex items-center justify-between border-t border-line pt-2 text-xs">
        <span className="text-fg-3">Total</span>
        <span className={cn("tnum font-medium", total === 100 ? "text-good-text" : "text-warn-text")}>{total}%</span>
      </div>
    </div>
  );
}

export function HourRange({ value, onChange, label }: { value: [number, number]; onChange: (v: [number, number]) => void; label: string }) {
  return (
    <span className="flex items-center gap-2 text-sm text-fg-3">
      <NumberInput className="w-[72px]" value={value[0]} min={0} max={23} onChange={(v) => onChange([clampHour(v), value[1]])} aria-label={`${label} start hour`} />
      to
      <NumberInput className="w-[72px]" value={value[1]} min={0} max={24} onChange={(v) => onChange([value[0], clampHour(v, 24)])} aria-label={`${label} end hour`} />
      <span className="text-xs">h</span>
    </span>
  );
}

function clampHour(v: number | null, max = 23) {
  return Math.min(max, Math.max(0, Math.round(v ?? 0)));
}

export { Input };

/** Stacked settings row for wide controls (tag lists, text areas). */
export function WideRow({ title, description, children }: { title: ReactNode; description?: ReactNode; children: ReactNode }) {
  return (
    <div className="py-4">
      <p className="text-sm font-medium text-fg">{title}</p>
      {description && <p className="mt-0.5 text-xs leading-[18px] text-fg-3">{description}</p>}
      <div className="mt-2.5">{children}</div>
    </div>
  );
}
