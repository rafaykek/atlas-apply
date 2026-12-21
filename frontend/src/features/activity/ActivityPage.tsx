import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, CalendarClock, Play, RotateCcw, X } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useNavigate } from "react-router";
import { useActivityStream } from "@/app/ActivityStream";
import { useSettings } from "@/app/queries";
import { BarList, ColumnChart, TableTwin, ViewToggle } from "@/components/charts/charts";
import { TaskStatusPill } from "@/components/domain/labels";
import {
  Button,
  DataTable,
  Dot,
  Drawer,
  DrawerSection,
  EmptyState,
  ErrorState,
  FilterSelect,
  Meter,
  Pagination,
  Panel,
  RelativeTime,
  SegmentedControl,
  Skeleton,
  StatusPill,
  Switch,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  Toolbar,
  Tooltip,
  ClearFilters,
  type Column,
} from "@/components/ui";
import { useUrlState } from "@/hooks/useUrlState";
import { useEnqueue } from "@/features/shared/hooks";
import { api, type Query } from "@/lib/api";
import { cn } from "@/lib/cn";
import { AGENTS, CORE_AGENTS, EVENT_LEVEL, TASK_STATUS, agentLabel, meta, options } from "@/lib/enums";
import { formatDateTime, formatInterval, formatNumber, formatTime, formatUsd } from "@/lib/format";
import { qk } from "@/lib/queryKeys";
import type { AgentEvent, AgentStatus, Schedule, TaskOut } from "@/lib/types";

const TABS = ["feed", "agents", "tasks", "schedules", "costs"] as const;
type Tab = (typeof TABS)[number];

const AGENT_OPTIONS = Object.entries(AGENTS).map(([value, label]) => ({ value, label }));

export function entityHref(type: string | null, id: number | null): string | null {
  if (!type || id === null) return null;
  switch (type) {
    case "job":
      return `/jobs/${id}`;
    case "company":
      return `/companies/${id}`;
    case "application":
      return `/applications/${id}`;
    case "contact":
      return `/contacts?contact=${id}`;
    case "document":
      return `/documents/${id}`;
    case "outreach":
      return `/approvals?tab=outreach`;
    case "human_request":
      return `/approvals?tab=questions`;
    default:
      return null;
  }
}

export default function ActivityPage() {
  const url = useUrlState();
  const tab = (TABS as readonly string[]).includes(url.get("tab")) ? (url.get("tab") as Tab) : "feed";
  const stream = useActivityStream();
  const agents = useQuery({ queryKey: qk.agents, queryFn: api.agents, refetchInterval: 10_000 });
  const running = agents.data?.reduce((s, a) => s + a.running, 0) ?? 0;
  const failed = agents.data?.reduce((s, a) => s + a.failed_24h, 0) ?? 0;

  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-wrap items-start justify-between gap-3 px-6 pt-5">
        <div>
          <h1 className="text-lg font-semibold tracking-[-0.015em] text-fg">Agent activity</h1>
          <p className="mt-0.5 max-w-[760px] text-sm text-fg-3">
            Everything the agents do is logged here: what ran, what it cost and what failed. Nothing is submitted or sent without your approval.
          </p>
        </div>
        <div className="flex items-center gap-3 text-xs text-fg-3">
          <span className="inline-flex items-center gap-1.5">
            <Dot tone={stream.status === "live" ? "good" : stream.status === "polling" ? "warn" : "muted"} pulse={stream.status === "live"} />
            {stream.status === "live" ? "Live stream" : stream.status === "polling" ? "Polling every 10 s" : stream.status === "connecting" ? "Connecting…" : "Offline"}
          </span>
          {agents.data && (
            <span className="tnum">
              {running} running · {failed} failed in 24 h
            </span>
          )}
        </div>
      </div>
      <Tabs value={tab} onValueChange={(v) => url.set({ tab: v === "feed" ? null : v })} className="flex min-h-0 flex-1 flex-col">
        <div className="px-6 pt-3">
          <TabsList>
            <TabsTrigger value="feed">Feed</TabsTrigger>
            <TabsTrigger value="agents">Agents</TabsTrigger>
            <TabsTrigger value="tasks" count={failed || undefined}>
              Tasks
            </TabsTrigger>
            <TabsTrigger value="schedules">Schedules</TabsTrigger>
            <TabsTrigger value="costs">Costs</TabsTrigger>
          </TabsList>
        </div>
        <TabsContent value="feed" className="min-h-0 flex-1">
          <Feed />
        </TabsContent>
        <TabsContent value="agents" className="min-h-0 flex-1 overflow-y-auto px-6 py-5">
          <AgentsGrid data={agents.data} loading={agents.isLoading} error={agents.error} retry={() => agents.refetch()} />
        </TabsContent>
        <TabsContent value="tasks" className="flex min-h-0 flex-1 flex-col">
          <TasksTable />
        </TabsContent>
        <TabsContent value="schedules" className="min-h-0 flex-1 overflow-y-auto px-6 py-5">
          <Schedules />
        </TabsContent>
        <TabsContent value="costs" className="min-h-0 flex-1 overflow-y-auto px-6 py-5">
          <CostsView agents={agents.data} />
        </TabsContent>
      </Tabs>
    </div>
  );
}

// --- Feed ----------------------------------------------------------------------------------------------

function Feed() {
  const url = useUrlState();
  const stream = useActivityStream();
  const agent = url.get("agent");
  const level = url.get("level");
  const [showDebug, setShowDebug] = useState(false);
  const query: Query = { agent: agent || undefined, level: level || undefined, limit: 300 };
  const history = useQuery({ queryKey: qk.activity(query), queryFn: () => api.activity.list(query), placeholderData: keepPreviousData });

  const events = useMemo(() => {
    const byId = new Map<number, AgentEvent>();
    for (const e of history.data?.items ?? []) byId.set(e.id, e);
    for (const e of stream.events) {
      if (agent && e.agent !== agent) continue;
      if (level && e.level !== level) continue;
      byId.set(e.id, e);
    }
    return [...byId.values()].filter((e) => showDebug || level === "debug" || e.level !== "debug").sort((a, b) => b.id - a.id);
  }, [history.data, stream.events, agent, level, showDebug]);

  const groups = useMemo(() => {
    const out: { day: string; items: AgentEvent[] }[] = [];
    for (const e of events) {
      const day = new Date(e.ts).toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" });
      const last = out[out.length - 1];
      if (last && last.day === day) last.items.push(e);
      else out.push({ day, items: [e] });
    }
    return out;
  }, [events]);

  return (
    <div className="flex h-full flex-col">
      <div className="px-6 py-3">
        <Toolbar>
          <FilterSelect label="Agent" multiple={false} options={AGENT_OPTIONS} value={agent ? [agent] : []} onChange={(v) => url.set({ agent: v[0] ?? null })} />
          <FilterSelect label="Level" multiple={false} options={options(EVENT_LEVEL)} value={level ? [level] : []} onChange={(v) => url.set({ level: v[0] ?? null })} />
          <label className="flex items-center gap-2 text-xs text-fg-3">
            <Switch checked={showDebug} onCheckedChange={setShowDebug} aria-label="Show debug events" /> Debug events
          </label>
          <ClearFilters show={Boolean(agent || level)} onClear={() => url.clear(["tab"])} />
          <span className="ml-auto tnum text-xs text-fg-3">{formatNumber(events.length)} events</span>
        </Toolbar>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto border-t border-line bg-surface">
        {history.error && events.length === 0 ? (
          <ErrorState error={history.error} what="the activity log" onRetry={() => history.refetch()} />
        ) : history.isLoading ? (
          <div className="space-y-3 px-6 py-4">
            {Array.from({ length: 8 }, (_, i) => (
              <Skeleton key={i} className="h-5 w-full" />
            ))}
          </div>
        ) : events.length === 0 ? (
          <EmptyState
            icon={<Activity />}
            title="No activity yet"
            description="Agents log each step here as they run — discovery scans, scoring, research, document generation, QA and submissions."
          />
        ) : (
          groups.map((g) => (
            <section key={g.day}>
              <h3 className="sticky top-0 z-10 border-b border-line bg-surface-2/95 px-6 py-1.5 text-2xs font-medium tracking-wide text-fg-3 uppercase backdrop-blur-sm">{g.day}</h3>
              <ul className="divide-y divide-line">
                {g.items.map((e) => (
                  <FeedRow key={e.id} e={e} />
                ))}
              </ul>
            </section>
          ))
        )}
      </div>
    </div>
  );
}

function FeedRow({ e }: { e: AgentEvent }) {
  const [open, setOpen] = useState(false);
  const lvl = meta(EVENT_LEVEL, e.level);
  const href = entityHref(e.entity_type, e.entity_id);
  const hasData = e.data && Object.keys(e.data).length > 0;
  return (
    <li className="px-6 py-2">
      <div className="flex items-start gap-3">
        <span className="w-[64px] shrink-0 pt-px tnum text-xs text-fg-3">{formatTime(e.ts)}</span>
        <Dot tone={lvl.tone === "neutral" ? "accent" : lvl.tone} className="mt-[6px]" />
        <div className="min-w-0 flex-1">
          <p className={cn("text-sm", e.level === "error" ? "text-crit-text" : e.level === "debug" ? "text-fg-3" : "text-fg")}>{e.message}</p>
          <p className="mt-0.5 flex flex-wrap items-center gap-x-2 text-2xs text-fg-3">
            <span>{agentLabel(e.agent)}</span>
            {e.task_id && <span className="tnum">task #{e.task_id}</span>}
            {href && (
              <Link to={href} className="text-accent-text hover:underline">
                {e.entity_type?.replace("_", " ")} #{e.entity_id}
              </Link>
            )}
            {hasData && (
              <button type="button" onClick={() => setOpen((o) => !o)} className="text-fg-3 underline-offset-2 hover:text-fg hover:underline">
                {open ? "Hide details" : "Details"}
              </button>
            )}
          </p>
          {open && <pre className="mt-1.5 max-h-64 overflow-auto rounded-md border border-line bg-surface-2 p-2 font-mono text-2xs text-fg-2">{JSON.stringify(e.data, null, 2)}</pre>}
        </div>
      </div>
    </li>
  );
}

// --- Agents --------------------------------------------------------------------------------------------

function AgentsGrid({ data, loading, error, retry }: { data: AgentStatus[] | undefined; loading: boolean; error: unknown; retry: () => void }) {
  const settings = useSettings();
  const caps = settings.data?.budgets.per_agent_daily_usd ?? {};
  const navigate = useNavigate();
  if (error && !data) return <ErrorState error={error} what="agent status" onRetry={retry} />;
  const byName = new Map((data ?? []).map((a) => [a.agent, a]));
  const extra = (data ?? []).filter((a) => !(CORE_AGENTS as readonly string[]).includes(a.agent));
  const list: AgentStatus[] = [
    ...CORE_AGENTS.map(
      (name) =>
        byName.get(name) ?? { agent: name, label: agentLabel(name), running: 0, queued: 0, failed_24h: 0, succeeded_24h: 0, last_activity_at: null, cost_today_usd: 0, current: [] },
    ),
    ...extra,
  ];
  return (
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
      {list.map((a) => {
        const cap = caps[a.agent];
        const state = a.running > 0 ? { tone: "accent" as const, label: `Running${a.running > 1 ? ` · ${a.running}` : ""}` } : a.queued > 0 ? { tone: "neutral" as const, label: `${a.queued} queued` } : { tone: "muted" as const, label: "Idle" };
        return (
          <button
            key={a.agent}
            type="button"
            onClick={() => navigate(`/activity?tab=tasks&agent=${a.agent}`)}
            className="flex flex-col rounded-lg border border-line bg-surface p-3.5 text-left transition-colors hover:border-line-strong focus-visible:outline-2 focus-visible:outline-accent"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="text-sm font-semibold text-fg">{a.label || agentLabel(a.agent)}</span>
              {loading ? <Skeleton className="h-4 w-14" /> : <StatusPill tone={state.tone} label={state.label} pulse={a.running > 0} />}
            </div>
            <p className="mt-1.5 min-h-[18px] truncate text-xs text-fg-3">
              {a.current[0] ? (a.current[0].title ?? a.current[0].kind) : a.last_activity_at ? <>Last active <RelativeTime iso={a.last_activity_at} /></> : "No runs yet"}
            </p>
            <div className="mt-3 grid grid-cols-3 gap-2 border-t border-line pt-2.5 text-xs">
              <div>
                <p className="text-2xs text-fg-3">Done 24 h</p>
                <p className="tnum text-fg">{formatNumber(a.succeeded_24h)}</p>
              </div>
              <div>
                <p className="text-2xs text-fg-3">Failed 24 h</p>
                <p className={cn("tnum", a.failed_24h > 0 ? "font-medium text-crit-text" : "text-fg")}>{formatNumber(a.failed_24h)}</p>
              </div>
              <div>
                <p className="text-2xs text-fg-3">Spend today</p>
                <p className="tnum text-fg">
                  {formatUsd(a.cost_today_usd, { cents: true })}
                  {cap ? <span className="text-fg-4"> / {formatUsd(cap, { cents: true })}</span> : null}
                </p>
              </div>
            </div>
            {cap ? <Meter value={a.cost_today_usd} max={cap} className="mt-2" height={4} label={`${agentLabel(a.agent)} spend vs daily cap`} /> : null}
          </button>
        );
      })}
    </div>
  );
}

// --- Tasks ---------------------------------------------------------------------------------------------

function TasksTable() {
  const url = useUrlState();
  const qc = useQueryClient();
  const [openId, setOpenId] = useState<number | null>(null);
  const page = Number(url.get("page")) || 1;
  const query: Query = { status: url.get("status") || undefined, agent: url.get("agent") || undefined, page, page_size: 50 };
  const list = useQuery({ queryKey: qk.tasks(query), queryFn: () => api.tasks.list(query), placeholderData: keepPreviousData, refetchInterval: 10_000 });
  const onDone = () => {
    void qc.invalidateQueries({ queryKey: ["tasks"] });
    void qc.invalidateQueries({ queryKey: qk.agents });
  };
  const retry = useMutation({ mutationFn: (id: number) => api.tasks.retry(id), onSuccess: onDone, meta: { successMessage: "Task re-queued" } });
  const cancel = useMutation({ mutationFn: (id: number) => api.tasks.cancel(id), onSuccess: onDone, meta: { successMessage: "Task cancelled" } });
  const open = list.data?.items.find((t) => t.id === openId) ?? null;

  const actions = (t: TaskOut) => (
    <span className="flex justify-end gap-1" onClick={(e) => e.stopPropagation()}>
      {(t.status === "dead" || t.status === "cancelled") && (
        <Button size="xs" variant="ghost" leading={<RotateCcw />} loading={retry.isPending && retry.variables === t.id} onClick={() => retry.mutate(t.id)}>
          Retry
        </Button>
      )}
      {(t.status === "queued" || t.status === "running") && (
        <Button size="xs" variant="ghost" leading={<X />} loading={cancel.isPending && cancel.variables === t.id} onClick={() => cancel.mutate(t.id)}>
          Cancel
        </Button>
      )}
    </span>
  );

  const columns: Column<TaskOut>[] = [
    { id: "id", header: "#", width: 64, align: "right", cell: (t) => <span className="tnum text-fg-3">{t.id}</span> },
    {
      id: "title",
      header: "Task",
      minWidth: 240,
      cell: (t) => (
        <div className="min-w-0 max-w-[520px]">
          <div className="truncate text-fg">{t.title ?? t.kind}</div>
          <div className={cn("truncate text-xs", t.error ? "text-crit-text" : "text-fg-3")}>{t.error ? t.error.split("\n")[0] : t.kind}</div>
        </div>
      ),
    },
    { id: "agent", header: "Agent", width: 160, hideBelow: "md", cell: (t) => <span className="text-fg-2">{agentLabel(t.agent)}</span> },
    { id: "status", header: "Status", width: 120, cell: (t) => <TaskStatusPill status={t.status} /> },
    { id: "attempts", header: "Attempts", width: 90, align: "right", hideBelow: "lg", cell: (t) => <span className="tnum text-fg-2">{t.attempts}/{t.max_attempts}</span> },
    { id: "duration", header: "Duration", width: 90, align: "right", hideBelow: "lg", cell: (t) => <span className="tnum text-fg-2">{duration(t)}</span> },
    { id: "cost", header: "Cost", width: 80, align: "right", hideBelow: "xl", cell: (t) => <span className="tnum text-fg-2">{t.cost_usd ? formatUsd(t.cost_usd, { cents: true }) : "—"}</span> },
    { id: "when", header: "Created", width: 90, align: "right", cell: (t) => <RelativeTime iso={t.created_at} short className="text-fg-3" /> },
    { id: "actions", header: "", width: 110, align: "right", cell: actions },
  ];

  return (
    <>
      <div className="px-6 py-3">
        <Toolbar>
          <FilterSelect label="Status" multiple={false} options={options(TASK_STATUS)} value={url.get("status") ? [url.get("status")] : []} onChange={(v) => url.set({ status: v[0] ?? null })} />
          <FilterSelect label="Agent" multiple={false} options={AGENT_OPTIONS} value={url.get("agent") ? [url.get("agent")] : []} onChange={(v) => url.set({ agent: v[0] ?? null })} />
          <ClearFilters show={Boolean(url.get("status") || url.get("agent"))} onClear={() => url.clear(["tab"])} />
          {list.data && <span className="ml-auto tnum text-xs text-fg-3">{formatNumber(list.data.total)} tasks</span>}
        </Toolbar>
      </div>
      <div className="min-h-0 flex-1 overflow-auto border-t border-line bg-surface">
        {list.error && !list.data ? (
          <ErrorState error={list.error} what="tasks" onRetry={() => list.refetch()} />
        ) : (
          <DataTable
            columns={columns}
            rows={list.data?.items}
            rowKey={(t) => t.id}
            loading={list.isLoading}
            fetching={list.isFetching && !list.isLoading}
            activeKey={openId}
            onRowClick={(t) => setOpenId(t.id)}
            empty={<EmptyState icon={<Activity />} title="No tasks match" description="Agents create tasks for every unit of work — scans, scoring, research, documents, submissions." />}
          />
        )}
      </div>
      {list.data && list.data.total > 0 && <Pagination page={page} pageSize={list.data.page_size} total={list.data.total} onPage={(n) => url.set({ page: n })} noun="tasks" />}
      <Drawer
        open={Boolean(open)}
        onOpenChange={(v) => !v && setOpenId(null)}
        title={open ? (open.title ?? open.kind) : ""}
        subtitle={open ? `Task #${open.id} · ${agentLabel(open.agent)}` : undefined}
        actions={open ? actions(open) : undefined}
      >
        {open && <TaskDetail t={open} />}
      </Drawer>
    </>
  );
}

function duration(t: TaskOut): string {
  if (!t.started_at) return "—";
  const end = t.finished_at ? new Date(t.finished_at).getTime() : Date.now();
  const s = Math.max(0, Math.round((end - new Date(t.started_at).getTime()) / 1000));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

function TaskDetail({ t }: { t: TaskOut }) {
  const href = entityHref(t.entity_type, t.entity_id);
  const rows: [string, React.ReactNode][] = [
    ["Status", <TaskStatusPill key="s" status={t.status} />],
    ["Kind", <span key="k" className="font-mono text-xs">{t.kind}</span>],
    ["Priority", t.priority],
    ["Attempts", `${t.attempts} of ${t.max_attempts}`],
    ["Scheduled", formatDateTime(t.run_at)],
    ["Started", formatDateTime(t.started_at)],
    ["Finished", formatDateTime(t.finished_at)],
    ["Duration", duration(t)],
    ["Cost", t.cost_usd ? formatUsd(t.cost_usd, { cents: true }) : "—"],
    ["Subject", href ? <Link key="e" to={href} className="text-accent-text hover:underline">{t.entity_type} #{t.entity_id}</Link> : "—"],
  ];
  return (
    <>
      <DrawerSection title="Details">
        <dl className="grid grid-cols-[110px_1fr] gap-x-3 gap-y-2 text-sm">
          {rows.map(([k, v]) => (
            <div key={k} className="contents">
              <dt className="text-fg-3">{k}</dt>
              <dd className="tnum text-fg">{v}</dd>
            </div>
          ))}
        </dl>
      </DrawerSection>
      {t.error && (
        <DrawerSection title="Error">
          <pre className="max-h-80 overflow-auto rounded-md border border-crit/30 bg-crit-soft p-2.5 font-mono text-2xs whitespace-pre-wrap text-crit-text">{t.error}</pre>
        </DrawerSection>
      )}
      {Object.keys(t.result ?? {}).length > 0 && (
        <DrawerSection title="Result">
          <pre className="max-h-80 overflow-auto rounded-md border border-line bg-surface-2 p-2.5 font-mono text-2xs text-fg-2">{JSON.stringify(t.result, null, 2)}</pre>
        </DrawerSection>
      )}
    </>
  );
}

// --- Schedules -----------------------------------------------------------------------------------------

export function SchedulesList() {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: qk.schedules, queryFn: api.schedules.list, refetchInterval: 30_000 });
  const toggle = useMutation({
    mutationFn: (v: { name: string; enabled: boolean }) => api.schedules.update(v.name, { enabled: v.enabled }),
    onMutate: (v) => {
      qc.setQueryData<Schedule[]>(qk.schedules, (old) => old?.map((s) => (s.name === v.name ? { ...s, enabled: v.enabled } : s)));
    },
    onSettled: () => qc.invalidateQueries({ queryKey: qk.schedules }),
  });
  const run = useEnqueue((name: string) => api.schedules.run(name), { success: (n) => `Started “${n.replaceAll("_", " ")}”`, invalidate: [qk.schedules] });

  if (list.error && !list.data) return <ErrorState error={list.error} what="schedules" onRetry={() => list.refetch()} />;
  return (
    <Panel>
      {list.isLoading ? (
        <div className="space-y-3 p-4">
          {Array.from({ length: 6 }, (_, i) => (
            <Skeleton key={i} className="h-8 w-full" />
          ))}
        </div>
      ) : (list.data ?? []).length === 0 ? (
        <EmptyState icon={<CalendarClock />} title="No schedules" description="Recurring jobs (discovery, verification, follow-up checks, inbox sync) appear here once the scheduler starts." />
      ) : (
        <ul className="divide-y divide-line">
          {list.data!.map((s) => (
            <li key={s.name} className="flex flex-wrap items-center gap-x-6 gap-y-2 px-4 py-3">
              <div className="min-w-[220px] flex-1">
                <p className="text-sm font-medium text-fg">{s.name.replaceAll("_", " ").replace(/^./, (c) => c.toUpperCase())}</p>
                <p className="text-xs text-fg-3">{s.description ?? s.task_kind}</p>
              </div>
              <div className="w-[120px] text-xs">
                <p className="text-2xs text-fg-3">Interval</p>
                <p className="tnum text-fg">{formatInterval(s.interval_seconds)}</p>
              </div>
              <div className="w-[110px] text-xs">
                <p className="text-2xs text-fg-3">Last run</p>
                <p className="text-fg">{s.last_run_at ? <RelativeTime iso={s.last_run_at} /> : "Never"}</p>
              </div>
              <div className="w-[110px] text-xs">
                <p className="text-2xs text-fg-3">Next run</p>
                <p className="text-fg">{s.enabled && s.next_run_at ? <RelativeTime iso={s.next_run_at} /> : "—"}</p>
              </div>
              <div className="flex items-center gap-3">
                <Tooltip content="Run once now">
                  <Button size="xs" variant="ghost" icon aria-label={`Run ${s.name} now`} loading={run.isPending && run.variables === s.name} onClick={() => run.mutate(s.name)}>
                    <Play />
                  </Button>
                </Tooltip>
                <Switch checked={s.enabled} onCheckedChange={(v) => toggle.mutate({ name: s.name, enabled: v })} aria-label={`Enable ${s.name}`} />
              </div>
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}

function Schedules() {
  return (
    <div className="max-w-[1100px] space-y-3">
      <p className="text-sm text-fg-3">
        Recurring jobs run by the orchestrator. Change intervals in{" "}
        <Link to="/settings/schedules" className="text-accent-text hover:underline">
          Settings → Schedules
        </Link>
        .
      </p>
      <SchedulesList />
    </div>
  );
}

// --- Costs ---------------------------------------------------------------------------------------------

function CostsView({ agents }: { agents: AgentStatus[] | undefined }) {
  const [days, setDays] = useState<"7" | "30" | "90">("30");
  const [view, setView] = useState<"chart" | "table">("chart");
  const costs = useQuery({ queryKey: qk.costs(Number(days)), queryFn: () => api.costs(Number(days)), placeholderData: keepPreviousData });
  if (costs.error && !costs.data) return <ErrorState error={costs.error} what="LLM costs" onRetry={() => costs.refetch()} />;
  const c = costs.data;
  const b = c?.budgets;
  const total = c?.by_day.reduce((s, d) => s + d.usd, 0) ?? 0;
  return (
    <div className="max-w-[1200px] space-y-5">
      <div className="grid gap-3 md:grid-cols-3">
        <SpendTile label="Today" value={c?.today_usd} cap={b?.daily_llm_usd} loading={costs.isLoading} />
        <SpendTile label="This month" value={c?.month_usd} cap={b?.monthly_llm_usd} loading={costs.isLoading} />
        <Panel className="p-3.5">
          <p className="text-xs text-fg-3">Last {days} days</p>
          {c ? <p className="mt-1 text-xl font-semibold tracking-[-0.02em] text-fg">{formatUsd(total, { cents: true })}</p> : <Skeleton className="mt-1 h-6 w-20" />}
          <p className="mt-1 text-xs text-fg-3">
            {c ? `${formatNumber(c.by_agent.reduce((s, a) => s + a.calls, 0))} model calls` : " "}
          </p>
        </Panel>
      </div>

      <Panel>
        <div className="flex items-center justify-between gap-3 px-4 pt-3.5">
          <div>
            <h2 className="text-sm font-semibold text-fg">Daily LLM spend</h2>
            <p className="text-xs text-fg-3">Against the daily budget{b ? ` of ${formatUsd(b.daily_llm_usd, { cents: true })}` : ""}. Agents pause new LLM work when the budget is reached.</p>
          </div>
          <div className="flex items-center gap-2">
            <SegmentedControl
              size="xs"
              value={days}
              onChange={setDays}
              options={[
                { value: "7", label: "7d" },
                { value: "30", label: "30d" },
                { value: "90", label: "90d" },
              ]}
            />
            <ViewToggle value={view} onChange={setView} />
          </div>
        </div>
        <div className="px-2 pt-3 pb-3">
          {costs.isLoading ? (
            <Skeleton className="mx-2 h-[200px]" />
          ) : view === "chart" ? (
            <ColumnChart
              data={c?.by_day ?? []}
              dataKey="usd"
              label="Spend"
              height={200}
              format={(n) => formatUsd(n, { cents: true })}
              reference={b ? { value: b.daily_llm_usd, label: "Daily budget" } : undefined}
            />
          ) : (
            <div className="px-2">
              <TableTwin columns={["Date", "Spend"]} rows={(c?.by_day ?? []).map((d) => [d.date, formatUsd(d.usd, { cents: true })])} />
            </div>
          )}
        </div>
      </Panel>

      <div className="grid gap-5 lg:grid-cols-2">
        <Panel className="p-4">
          <h2 className="text-sm font-semibold text-fg">By agent</h2>
          <p className="mb-3 text-xs text-fg-3">Last {days} days</p>
          {c && c.by_agent.length > 0 ? (
            <BarList
              items={[...c.by_agent]
                .sort((x, y) => y.usd - x.usd)
                .map((a) => ({ key: a.agent, label: agentLabel(a.agent), value: a.usd, hint: `${formatNumber(a.calls)} calls` }))}
              format={(n) => formatUsd(n, { cents: true })}
            />
          ) : (
            <p className="text-sm text-fg-3">{costs.isLoading ? "Loading…" : "No LLM spend in this period."}</p>
          )}
        </Panel>
        <Panel className="p-4">
          <h2 className="text-sm font-semibold text-fg">Today vs per-agent caps</h2>
          <p className="mb-3 text-xs text-fg-3">An agent stops calling the model when it reaches its cap.</p>
          <ul className="space-y-2.5">
            {CORE_AGENTS.map((name) => {
              const spent = agents?.find((a) => a.agent === name)?.cost_today_usd ?? 0;
              const cap = b?.per_agent_daily_usd[name];
              return (
                <li key={name} className="grid grid-cols-[150px_1fr_110px] items-center gap-3 text-xs">
                  <span className="truncate text-fg-2">{agentLabel(name)}</span>
                  {cap ? <Meter value={spent} max={cap} height={5} label={`${agentLabel(name)} spend vs cap`} /> : <span className="text-fg-4">No cap</span>}
                  <span className="text-right tnum text-fg">
                    {formatUsd(spent, { cents: true })}
                    {cap ? <span className="text-fg-4"> / {formatUsd(cap, { cents: true })}</span> : null}
                  </span>
                </li>
              );
            })}
          </ul>
        </Panel>
      </div>

      <Panel>
        <h2 className="px-4 pt-3.5 text-sm font-semibold text-fg">By model</h2>
        <div className="overflow-x-auto px-4 pt-2 pb-3">
          {c && c.by_model.length > 0 ? (
            <TableTwin
              columns={["Model", "Spend", "Input tokens", "Output tokens"]}
              rows={c.by_model.map((m) => [m.model, formatUsd(m.usd, { cents: true }), formatNumber(m.input_tokens), formatNumber(m.output_tokens)])}
            />
          ) : (
            <p className="py-2 text-sm text-fg-3">{costs.isLoading ? "Loading…" : "No model usage in this period."}</p>
          )}
        </div>
      </Panel>
    </div>
  );
}

function SpendTile({ label, value, cap, loading }: { label: string; value: number | undefined; cap: number | undefined; loading: boolean }) {
  const over = value !== undefined && cap ? value >= cap : false;
  return (
    <Panel className="p-3.5">
      <p className="text-xs text-fg-3">{label}</p>
      {loading ? (
        <Skeleton className="mt-1 h-6 w-24" />
      ) : (
        <p className="mt-1 text-xl font-semibold tracking-[-0.02em] text-fg">
          {formatUsd(value, { cents: true })}
          {cap ? <span className="ml-1 text-sm font-normal text-fg-3">/ {formatUsd(cap, { cents: true })}</span> : null}
        </p>
      )}
      {cap ? <Meter value={value ?? 0} max={cap} className="mt-2" height={5} label={`${label} spend vs budget`} /> : null}
      {over && <p className="mt-1.5 text-xs text-warn-text">Budget reached — LLM work is paused until it resets.</p>}
    </Panel>
  );
}
