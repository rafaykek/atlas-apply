/**
 * One live connection to the agent activity feed for the whole app.
 * SSE (`/api/activity/stream`, event `agent_event`) with polling fallback (`/api/activity?after_id`).
 * Incoming events also invalidate the queries for the entities they touch (batched).
 */
import { useQueryClient, type QueryKey } from "@tanstack/react-query";
import { createContext, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { api } from "@/lib/api";
import type { AgentEvent } from "@/lib/types";

export type StreamStatus = "connecting" | "live" | "polling" | "offline";

interface StreamCtx {
  events: AgentEvent[];
  status: StreamStatus;
  subscribe: (fn: (e: AgentEvent) => void) => () => void;
}

const Ctx = createContext<StreamCtx>({ events: [], status: "offline", subscribe: () => () => undefined });

const MAX_EVENTS = 400;

const ENTITY_KEYS: Record<string, QueryKey[]> = {
  job: [["jobs"], ["overview"]],
  company: [["companies"]],
  contact: [["contacts"]],
  application: [["applications"], ["approvals"], ["overview"]],
  outreach: [["outreach"], ["approvals"], ["contacts"]],
  document: [["documents"], ["applications"]],
  human_request: [["approvals"]],
  profile: [["profile"]],
  master_cv: [["master-cv"], ["profile"]],
  source: [["sources"]],
  notification: [["notifications"]],
};

export function ActivityStreamProvider({ children, enabled }: { children: ReactNode; enabled: boolean }) {
  const qc = useQueryClient();
  const [events, setEvents] = useState<AgentEvent[]>([]);
  const [status, setStatus] = useState<StreamStatus>("connecting");
  const listeners = useRef(new Set<(e: AgentEvent) => void>());
  const lastId = useRef<number>(0);
  const pending = useRef(new Set<string>());
  const flushTimer = useRef<number | null>(null);

  useEffect(() => {
    if (!enabled) return;
    let es: EventSource | null = null;
    let pollTimer: number | null = null;
    let disposed = false;
    let sseFailures = 0;

    const scheduleFlush = () => {
      if (flushTimer.current !== null) return;
      flushTimer.current = window.setTimeout(() => {
        flushTimer.current = null;
        const types = [...pending.current];
        pending.current.clear();
        const keys: QueryKey[] = [["agents"], ["tasks"], ["notifications"]];
        for (const t of types) keys.push(...(ENTITY_KEYS[t] ?? []));
        const seen = new Set<string>();
        for (const k of keys) {
          const s = JSON.stringify(k);
          if (seen.has(s)) continue;
          seen.add(s);
          void qc.invalidateQueries({ queryKey: k });
        }
      }, 2500);
    };

    const ingest = (incoming: AgentEvent[]) => {
      const fresh = incoming.filter((e) => e.id > lastId.current).sort((a, b) => a.id - b.id);
      if (fresh.length === 0) return;
      lastId.current = fresh[fresh.length - 1]!.id;
      setEvents((prev) => [...fresh.slice().reverse(), ...prev].slice(0, MAX_EVENTS));
      for (const e of fresh) {
        listeners.current.forEach((l) => l(e));
        if (e.entity_type) pending.current.add(e.entity_type);
      }
      scheduleFlush();
    };

    const poll = async () => {
      try {
        const page = await api.activity.list({ after_id: lastId.current || undefined, limit: 100 });
        ingest(page.items);
        if (!disposed) setStatus("polling");
      } catch {
        if (!disposed) setStatus("offline");
      }
    };

    const startPolling = () => {
      if (pollTimer !== null) return;
      void poll();
      pollTimer = window.setInterval(poll, 10_000);
    };

    const connect = async () => {
      // Seed with recent history so the feed isn't empty on load.
      try {
        const page = await api.activity.list({ limit: 100 });
        ingest(page.items);
      } catch {
        /* endpoint may not exist yet */
      }
      if (disposed) return;
      es = new EventSource(api.activity.streamUrl(lastId.current || undefined), { withCredentials: true });
      es.addEventListener("open", () => {
        sseFailures = 0;
        setStatus("live");
      });
      es.addEventListener("agent_event", (msg) => {
        try {
          ingest([JSON.parse((msg as MessageEvent<string>).data) as AgentEvent]);
        } catch {
          /* ignore malformed frame */
        }
      });
      es.addEventListener("error", () => {
        sseFailures += 1;
        if (es && (es.readyState === EventSource.CLOSED || sseFailures >= 3)) {
          es.close();
          es = null;
          startPolling();
        } else {
          setStatus("connecting");
        }
      });
    };

    void connect();
    return () => {
      disposed = true;
      es?.close();
      if (pollTimer !== null) window.clearInterval(pollTimer);
      if (flushTimer.current !== null) window.clearTimeout(flushTimer.current);
      flushTimer.current = null;
    };
  }, [enabled, qc]);

  const value = useMemo<StreamCtx>(
    () => ({
      events,
      status,
      subscribe: (fn) => {
        listeners.current.add(fn);
        return () => listeners.current.delete(fn);
      },
    }),
    [events, status],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useActivityStream() {
  return useContext(Ctx);
}
