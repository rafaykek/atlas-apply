import { useEffect, useRef } from "react";

export function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  const tag = target.tagName;
  if (tag === "TEXTAREA" || tag === "SELECT") return true;
  if (tag === "INPUT") {
    const type = (target as HTMLInputElement).type;
    return !["checkbox", "radio", "button", "submit", "reset", "range"].includes(type);
  }
  return Boolean(target.closest("[role='combobox'], [cmdk-input]"));
}

type Handler = (e: KeyboardEvent) => void;

/**
 * Single-key shortcuts (j, k, x, a, e, Escape…) that never fire while typing or with modifiers,
 * plus "mod+k" style combos. Handlers are read from a ref, so callers can pass inline functions.
 */
export function useHotkeys(map: Record<string, Handler>, opts: { enabled?: boolean; allowInInputs?: string[] } = {}) {
  const ref = useRef(map);
  ref.current = map;
  const enabled = opts.enabled ?? true;
  const allow = opts.allowInInputs ?? [];

  useEffect(() => {
    if (!enabled) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented) return;
      const mod = e.metaKey || e.ctrlKey;
      const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
      const combo = `${mod ? "mod+" : ""}${e.shiftKey && e.key.length > 1 ? "shift+" : ""}${key}`;
      const handler = ref.current[combo];
      if (!handler) return;
      if (!mod && (e.altKey || e.metaKey || e.ctrlKey)) return;
      if (isTypingTarget(e.target) && !allow.includes(combo)) return;
      // Don't hijack keys while a Radix dialog/menu that isn't ours is open.
      handler(e);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [enabled, allow.join("|")]); // eslint-disable-line react-hooks/exhaustive-deps
}
