import { ArrowRight, Bot, CalendarClock, Circle, CircleCheck, Inbox, Mail, Telescope } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Link, useNavigate } from "react-router";
import { useActivityStream } from "@/app/ActivityStream";
import { useOverview } from "@/app/queries";
import { BarList, Funnel, Legend, TableTwin, TrendChart, ViewToggle, useChartColors } from "@/components/charts/charts";
import { CategoryLabel, SponsorshipLabel, categoryIcon } from "@/components/domain/labels";
import {
  Dot,
  EmptyState,
  ErrorState,
  KpiGrid,
  KpiTile,
  Meter,
  Money,
  PageHeader,
  Panel,
  RelativeTime,
  ScoreBar,
  Skeleton,
} from "@/components/ui";
import { cn } from "@/lib/cn";
import { CATEGORY_RANK, EVENT_LEVEL, JOB_CATEGORY, agentLabel, meta, type JobCategory } from "@/lib/enums";
import { formatCompact, formatNumber, formatPercent, formatUsd } from "@/lib/format";
import type { AgentEvent, Overview } from "@/lib/types";

export default function OverviewPage() {
  const { data, isLoading, error, refetch, dataUpdatedAt } = useOverview();

  return (
    <div className="mx-auto max-w-[1440px] pb-12">
      <PageHeader
        title="Overview"
        description="What the agents found, what's moving, and what needs you."
        actions={dataUpdatedAt ? <span className="text-xs text-fg-3">Updated <RelativeTime iso={new Date(dataUpdatedAt).toISOString()} /></span> : null}
      />
      {error ? (
        <ErrorState error={error} what="the overview" onRetry={() => refetch()} />
      ) : (
        <div className="space-y-6 px-6 pt-5">
          {data && <SetupChecklist setup={data.setup} />}
          <Kpis data={data} loading={isLoading} />
          <div className="grid gap-6 xl:grid-cols-3">
            <ChartPanel className="xl:col-span-2" title="Discovery, last 30 days" description="New postings found vs. those that passed qualification">
              {isLoading ? <Skeleton className="h-[220px] w-full" /> : <DiscoveryTrend data={data!} />}
            </ChartPanel>
            <ChartPanel title="Opportunity mix" description="Active jobs by category, in priority order">
              {isLoading ? <Skeleton className="h-[220px] w-full" /> : <CategoryMix data={data!} />}
            </ChartPanel>
          </div>
          <div className="grid gap-6 xl:grid-cols-2">
            <ChartPanel title="Application funnel" description="Count per stage · % converted from the previous stage">
              {isLoading ? (
                <Skeleton className="h-[220px] w-full" />
              ) : data!.funnel.every((f) => f.count === 0) ? (
                <EmptyState compact icon={<Telescope />} title="The funnel fills as jobs are discovered" description="Discovery runs every few hours; qualified roles flow into preparation automatically." />
              ) : (
                <Funnel stages={data!.funnel.map((f) => ({ key: f.stage, label: f.label, count: f.count }))} />
              )}
            </ChartPanel>
            <TopOpportunities data={data} loading={isLoading} />
          </div>
          <div className="grid gap-6 lg:grid-cols-2 xl:grid-cols-3">
            <FollowUps data={data} loading={isLoading} />
            <LiveActivity fallback={data?.recent_activity} loading={isLoading} />
            <Spend data={data} loading={isLoading} />
          </div>
        </div>
      )}
    </div>
  );
}

function ChartPanel({
  title,
  description,
  actions,
  children,
  className,
}: {
  title: string;
  description?: string;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <Panel className={cn("flex min-w-0 flex-col", className)}>
      <div className="flex items-start justify-between gap-3 px-4 pt-3.5">
        <div className="min-w-0">
          <h2 className="text-sm font-semibold text-fg">{title}</h2>
          {description && <p className="mt-0.5 text-xs text-fg-3">{description}</p>}
        </div>
        {actions}
      </div>
      <div className="flex-1 px-4 pt-3 pb-4">{children}</div>
    </Panel>
  );
}

// --- setup ------------------------------------------------------------------------------------------

function SetupChecklist({ setup }: { setup: Overview["setup"] }) {
  const items = [
    {
      ok: setup.llm_configured,
      title: "Claude isn't configured",
      body: "AI research, scoring explanations and writing are paused until Claude Code is installed and signed in with your Claude subscription. Rules-based discovery and heuristic scoring still run.",
      to: "/settings/integrations",
      cta: "Check Claude",
    },
    {
      ok: setup.email_configured,
      title: "Email sending isn't set up",
      body: "Approved outreach can't be sent from your mailbox — you'd send it manually.",
      to: "/settings/integrations",
      cta: "Connect SMTP",
    },
    {
      ok: setup.inbox_configured,
      title: "Inbox sync is off",
      body: "Recruiter replies, interview invites and job-alert emails (LinkedIn, Indeed) aren't read.",
      to: "/settings/integrations",
      cta: "Connect IMAP",
    },
    {
      ok: setup.telegram_configured,
      title: "Telegram alerts aren't connected",
      body: "Urgent items (CAPTCHAs, interview invites) only show here in the dashboard.",
      to: "/settings/integrations",
      cta: "Connect",
    },
    {
      ok: setup.open_confirmations === 0,
      title: `${setup.open_confirmations} profile fact${setup.open_confirmations === 1 ? "" : "s"} need${setup.open_confirmations === 1 ? "s" : ""} your confirmation`,
      body: "Agents won't use unconfirmed facts in your CV or answers.",
      to: "/settings/profile",
      cta: "Review",
    },
  ];
  const open = items.filter((i) => !i.ok);
  if (open.length === 0) return null;
  return (
    <Panel>
      <div className="flex items-center justify-between gap-3 border-b border-line px-4 py-2.5">
        <p className="text-sm font-semibold text-fg">Finish setup</p>
        <span className="tnum text-xs text-fg-3">
          {items.length - open.length} of {items.length} done
        </span>
      </div>
      <ul className="divide-y divide-line">
        {items.map((i) =>
          i.ok ? null : (
            <li key={i.title} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-2.5">
              <Circle className="size-3.5 shrink-0 text-fg-4" />
              <div className="min-w-0 flex-1">
                <span className="text-sm text-fg">{i.title}</span>
                <span className="text-sm text-fg-3"> — {i.body}</span>
              </div>
              <Link to={i.to} className="inline-flex items-center gap-1 text-sm font-medium text-accent-text hover:underline">
                {i.cta} <ArrowRight className="size-3.5" />
              </Link>
            </li>
          ),
        )}
      </ul>
    </Panel>
  );
}

// --- KPIs -----------------------------------------------------------------------------------------------

function Kpis({ data, loading }: { data: Overview | undefined; loading: boolean }) {
  const k = data?.kpis;
  const n = (v: number | undefined) => (v === undefined ? "—" : formatCompact(v));
  return (
    <KpiGrid className="grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-6">
      <KpiTile loading={loading} label="Jobs discovered" value={n(k?.jobs_total)} sub={k ? `+${formatNumber(k.jobs_new_7d)} in 7 days` : undefined} to="/jobs" />
      <KpiTile loading={loading} label="High-quality" value={n(k?.high_quality)} sub="Priority above your threshold" to="/jobs?view=high_priority" />
      <KpiTile loading={loading} label="Relocation" value={n(k?.relocation)} sub="Visa / relocation roles" to="/relocation" />
      <KpiTile loading={loading} label="International remote" value={n(k?.international_remote)} sub="PK-eligible + contractor" to="/remote" />
      <KpiTile
        loading={loading}
        label="Awaiting approval"
        value={n(k?.awaiting_approval)}
        sub={k && k.awaiting_approval > 0 ? "Review in Approval Center" : "Queue is clear"}
        attention={!!k && k.awaiting_approval > 0}
        to="/approvals"
      />
      <KpiTile
        loading={loading}
        label="Outreach awaiting"
        value={n(k?.outreach_awaiting_approval)}
        sub="Drafted messages"
        attention={!!k && k.outreach_awaiting_approval > 0}
        to="/approvals?tab=outreach"
      />
      <KpiTile loading={loading} label="Submitted" value={n(k?.submitted)} sub="With confirmation evidence" to="/applications?view=table&status=submitted" />
      <KpiTile loading={loading} label="Response rate" value={formatPercent(k?.response_rate)} sub="Responses ÷ submitted" />
      <KpiTile loading={loading} label="Interviews" value={n(k?.interviews)} sub="Any interview stage" to="/applications" />
      <KpiTile loading={loading} label="Offers" value={n(k?.offers)} to="/applications?view=table&status=offer" />
      <KpiTile loading={loading} label="Conversion rate" value={formatPercent(k?.conversion_rate)} sub="Interview+ ÷ submitted" />
      <KpiTile loading={loading} label="Recruiters & contacts" value={n(k?.recruiters)} sub="In your CRM" to="/contacts" />
    </KpiGrid>
  );
}

// --- charts -----------------------------------------------------------------------------------------------

function DiscoveryTrend({ data }: { data: Overview }) {
  const [view, setView] = useState<"chart" | "table">("chart");
  const c = useChartColors();
  const ts = data.discovery_timeseries;
  const total = ts.reduce((s, d) => s + d.discovered, 0);
  const relevant = ts.reduce((s, d) => s + d.relevant, 0);
  if (ts.length === 0 || total === 0) {
    return (
      <EmptyState
        compact
        icon={<Telescope />}
        title="No discovery runs in the last 30 days"
        description="The discovery agent polls company boards and job feeds on its schedule. Results appear here after the first run."
      />
    );
  }
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-baseline gap-5">
          <div>
            <span className="text-xl font-semibold tracking-[-0.02em] text-fg">{formatNumber(relevant)}</span>
            <span className="ml-1.5 text-xs text-fg-3">relevant</span>
          </div>
          <div>
            <span className="text-xl font-semibold tracking-[-0.02em] text-fg-2">{formatNumber(total)}</span>
            <span className="ml-1.5 text-xs text-fg-3">discovered</span>
          </div>
        </div>
        <div className="flex items-center gap-3">
          <Legend
            items={[
              { label: "Relevant", color: c.series1 },
              { label: "Discovered", color: c.muted },
            ]}
          />
          <ViewToggle value={view} onChange={setView} />
        </div>
      </div>
      {view === "chart" ? (
        <TrendChart data={ts} primary={{ key: "relevant", label: "Relevant" }} context={{ key: "discovered", label: "Discovered" }} height={200} />
      ) : (
        <TableTwin columns={["Date", "Discovered", "Relevant"]} rows={[...ts].reverse().map((d) => [d.date, d.discovered, d.relevant])} />
      )}
    </div>
  );
}

function CategoryMix({ data }: { data: Overview }) {
  const navigate = useNavigate();
  const items = [...data.categories]
    .filter((c) => c.count > 0)
    .sort((a, b) => (CATEGORY_RANK[a.category as JobCategory] ?? 50) - (CATEGORY_RANK[b.category as JobCategory] ?? 50));
  if (items.length === 0) {
    return <EmptyState compact icon={<Telescope />} title="No active jobs yet" description="Categories appear once jobs are qualified." />;
  }
  return (
    <BarList
      items={items.map((c) => ({
        key: c.category,
        label: meta(JOB_CATEGORY, c.category).label,
        icon: categoryIcon(c.category),
        value: c.count,
        hint: meta(JOB_CATEGORY, c.category).hint,
        onClick: () => navigate(`/jobs?category=${c.category}`),
      }))}
    />
  );
}

// --- lists ----------------------------------------------------------------------------------------------------

function TopOpportunities({ data, loading }: { data: Overview | undefined; loading: boolean }) {
  const navigate = useNavigate();
  const items = data?.top_opportunities ?? [];
  return (
    <Panel className="flex min-w-0 flex-col">
      <div className="flex items-center justify-between gap-3 px-4 pt-3.5 pb-2">
        <div>
          <h2 className="text-sm font-semibold text-fg">Top opportunities</h2>
          <p className="mt-0.5 text-xs text-fg-3">Highest priority without an application yet</p>
        </div>
        <Link to="/jobs?sort=priority" className="text-xs text-accent-text hover:underline">
          View all
        </Link>
      </div>
      {loading ? (
        <div className="space-y-3 px-4 py-3">
          {[0, 1, 2, 3, 4].map((i) => (
            <Skeleton key={i} className="h-8 w-full" />
          ))}
        </div>
      ) : items.length === 0 ? (
        <EmptyState compact icon={<Telescope />} title="Nothing waiting" description="Every high-priority job already has an application in progress, or none have been scored yet." />
      ) : (
        <ul className="divide-y divide-line border-t border-line">
          {items.map((j) => (
            <li key={j.id}>
              <button
                type="button"
                onClick={() => navigate(`/jobs?job=${j.id}`)}
                className="grid w-full grid-cols-[1fr_auto] items-center gap-3 px-4 py-2.5 text-left transition-colors hover:bg-surface-2/60"
              >
                <span className="min-w-0">
                  <span className="block truncate text-sm font-medium text-fg">{j.title}</span>
                  <span className="mt-0.5 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-fg-3">
                    <span className="truncate">{j.company_name}</span>
                    <CategoryLabel category={j.category} plain />
                    {(j.category === "relocation_visa" || j.category === "remote_to_relocation") && <SponsorshipLabel value={j.visa_sponsorship} short />}
                    <Money value={j} className="text-xs text-fg-2" emptyLabel="" />
                  </span>
                </span>
                <ScoreBar score={j.priority_score} />
              </button>
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}

function FollowUps({ data, loading }: { data: Overview | undefined; loading: boolean }) {
  const items = data?.upcoming_followups ?? [];
  return (
    <Panel className="flex min-w-0 flex-col">
      <div className="px-4 pt-3.5 pb-2">
        <h2 className="text-sm font-semibold text-fg">Upcoming follow-ups</h2>
        <p className="mt-0.5 text-xs text-fg-3">The follow-up agent drafts these for your approval</p>
      </div>
      {loading ? (
        <div className="space-y-3 px-4 py-3">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-6 w-full" />
          ))}
        </div>
      ) : items.length === 0 ? (
        <EmptyState compact icon={<CalendarClock />} title="No follow-ups scheduled" description="Follow-ups are scheduled 5 and 10 business days after a submission or message without reply." />
      ) : (
        <ul className="divide-y divide-line border-t border-line">
          {items.slice(0, 7).map((f) => (
            <li key={`${f.type}-${f.id}`}>
              <Link
                to={f.type === "application" ? `/applications/${f.id}` : `/contacts?contact=${f.id}`}
                className="flex items-center gap-3 px-4 py-2.5 transition-colors hover:bg-surface-2/60"
              >
                {f.type === "application" ? <Inbox className="size-3.5 shrink-0 text-fg-3" /> : <Mail className="size-3.5 shrink-0 text-fg-3" />}
                <span className="min-w-0 flex-1 truncate text-sm text-fg">{f.title}</span>
                <span className={cn("shrink-0 text-xs", new Date(f.due_at).getTime() < Date.now() ? "text-warn-text" : "text-fg-3")}>
                  <RelativeTime iso={f.due_at} />
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}

export function EventLine({ e, compact }: { e: AgentEvent; compact?: boolean }) {
  const lvl = meta(EVENT_LEVEL, e.level);
  return (
    <div className={cn("flex items-start gap-2.5", compact ? "py-1.5" : "py-2")}>
      <Dot tone={lvl.tone === "neutral" ? "accent" : lvl.tone} className="mt-[7px]" />
      <div className="min-w-0 flex-1">
        <p className="text-sm text-fg">{e.message}</p>
        <p className="text-2xs text-fg-3">
          {agentLabel(e.agent)} · <RelativeTime iso={e.ts} />
        </p>
      </div>
    </div>
  );
}

function LiveActivity({ fallback, loading }: { fallback: AgentEvent[] | undefined; loading: boolean }) {
  const stream = useActivityStream();
  const events = (stream.events.length > 0 ? stream.events : (fallback ?? [])).filter((e) => e.level !== "debug").slice(0, 7);
  return (
    <Panel className="flex min-w-0 flex-col">
      <div className="flex items-center justify-between px-4 pt-3.5 pb-2">
        <div>
          <h2 className="flex items-center gap-2 text-sm font-semibold text-fg">
            Live agent activity
            {stream.status === "live" && <span className="inline-flex items-center gap-1 text-2xs font-normal text-good-text"><Dot tone="good" pulse /> live</span>}
          </h2>
          <p className="mt-0.5 text-xs text-fg-3">What the agents are doing right now</p>
        </div>
        <Link to="/activity" className="text-xs text-accent-text hover:underline">
          Open feed
        </Link>
      </div>
      {loading && events.length === 0 ? (
        <div className="space-y-3 px-4 py-3">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-6 w-full" />
          ))}
        </div>
      ) : events.length === 0 ? (
        <EmptyState compact icon={<Bot />} title="Quiet for now" description="Events stream in here as agents discover, score, research and prepare." />
      ) : (
        <div className="divide-y divide-line border-t border-line px-4">
          {events.map((e) => (
            <EventLine key={e.id} e={e} compact />
          ))}
        </div>
      )}
    </Panel>
  );
}

function Spend({ data, loading }: { data: Overview | undefined; loading: boolean }) {
  const c = data?.costs;
  return (
    <Panel className="flex min-w-0 flex-col">
      <div className="flex items-center justify-between px-4 pt-3.5 pb-2">
        <div>
          <h2 className="text-sm font-semibold text-fg">LLM spend vs budget</h2>
          <p className="mt-0.5 text-xs text-fg-3">Agents pause AI work when a budget is reached</p>
        </div>
        <Link to="/activity?tab=costs" className="text-xs text-accent-text hover:underline">
          Details
        </Link>
      </div>
      {loading || !c ? (
        <div className="space-y-4 px-4 py-3">
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-10 w-full" />
        </div>
      ) : (
        <div className="space-y-5 px-4 pt-2 pb-4">
          {[
            { label: "Today", value: c.today_usd, max: c.daily_budget_usd },
            { label: "This month", value: c.month_usd, max: c.monthly_budget_usd },
          ].map((r) => (
            <div key={r.label}>
              <div className="mb-1.5 flex items-baseline justify-between text-sm">
                <span className="text-fg-2">{r.label}</span>
                <span className="tnum">
                  <span className="font-medium text-fg">{formatUsd(r.value, { cents: true })}</span>
                  <span className="text-fg-3"> / {formatUsd(r.max, { cents: r.max < 100 })}</span>
                </span>
              </div>
              <Meter value={r.value} max={r.max} label={`${r.label} spend`} />
              <p className="mt-1 text-2xs text-fg-3">
                {r.max > 0 ? `${Math.round((r.value / r.max) * 100)}% used` : "No budget set"}
                {r.max > 0 && r.value >= r.max && " — AI work paused until the budget resets"}
              </p>
            </div>
          ))}
          <div className="flex items-center gap-2 text-2xs text-fg-3">
            <CircleCheck className="size-3" /> Every Claude call is logged with tokens and cost.
          </div>
        </div>
      )}
    </Panel>
  );
}
