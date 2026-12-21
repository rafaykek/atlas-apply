import { useCallback, useMemo } from "react";
import { useSearchParams } from "react-router";

/**
 * Filter state that lives in the URL (shareable, back-button friendly, the basis of saved views).
 * Empty values are removed. Changing any filter except `page` resets `page`.
 */
export function useUrlState() {
  const [params, setParams] = useSearchParams();

  const get = useCallback((key: string) => params.get(key) ?? "", [params]);
  const getList = useCallback(
    (key: string) => (params.get(key) ?? "").split(",").map((s) => s.trim()).filter(Boolean),
    [params],
  );

  const set = useCallback(
    (patch: Record<string, string | number | string[] | null | undefined>, opts: { replace?: boolean } = {}) => {
      setParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          for (const [k, v] of Object.entries(patch)) {
            const s = Array.isArray(v) ? v.join(",") : v === null || v === undefined ? "" : String(v);
            if (s === "") next.delete(k);
            else next.set(k, s);
          }
          if (!("page" in patch)) next.delete("page");
          return next;
        },
        { replace: opts.replace ?? true },
      );
    },
    [setParams],
  );

  const clear = useCallback(
    (keep: string[] = []) => {
      setParams(
        (prev) => {
          const next = new URLSearchParams();
          for (const k of keep) {
            const v = prev.get(k);
            if (v) next.set(k, v);
          }
          return next;
        },
        { replace: true },
      );
    },
    [setParams],
  );

  const snapshot = useMemo(() => params.toString(), [params]);

  return { params, get, getList, set, clear, snapshot };
}
