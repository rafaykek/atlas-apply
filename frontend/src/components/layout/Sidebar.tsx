import {
  Activity,
  Building2,
  ClipboardList,
  FileText,
  Globe,
  Inbox,
  LayoutDashboard,
  Plane,
  Settings,
  Telescope,
  Users,
  type LucideIcon,
} from "lucide-react";
import { NavLink, useLocation } from "react-router";
import { useApprovals, useOverview, useSystemStatus } from "@/app/queries";
import { useActivityStream } from "@/app/ActivityStream";
import { Count } from "@/components/ui";
import { cn } from "@/lib/cn";
import { relativeTime } from "@/lib/format";
import { Logo } from "./Logo";

export interface NavItem {
  to: string;
  label: string;
  icon: LucideIcon;
  count?: number | null;
  accentCount?: boolean;
  end?: boolean;
  keywords?: string;
}

export function useNavGroups(): { label?: string; items: NavItem[] }[] {
  const overview = useOverview();
  const approvals = useApprovals();
  const k = overview.data?.kpis;
  const c = approvals.data?.counts;
  const approvalTotal = c ? c.applications + c.outreach + c.human_requests : null;
  return [
    {
      items: [
        { to: "/", label: "Overview", icon: LayoutDashboard, end: true, keywords: "home dashboard kpi" },
        {
          to: "/approvals",
          label: "Approval Center",
          icon: Inbox,
          count: approvalTotal || null,
          accentCount: true,
          keywords: "approve review queue questions",
        },
      ],
    },
    {
      label: "Opportunities",
      items: [
        { to: "/jobs", label: "Discover jobs", icon: Telescope, count: k?.jobs_total, keywords: "jobs search postings" },
        { to: "/relocation", label: "Relocation", icon: Plane, count: k?.relocation, keywords: "visa sponsorship relocate" },
        { to: "/remote", label: "Remote", icon: Globe, count: k?.international_remote, keywords: "remote international contractor" },
        { to: "/companies", label: "Companies", icon: Building2, keywords: "company intelligence research" },
      ],
    },
    {
      label: "Pipeline",
      items: [
        { to: "/applications", label: "Applications", icon: ClipboardList, keywords: "applied submitted kanban" },
        { to: "/contacts", label: "Recruiters & contacts", icon: Users, count: k?.recruiters, keywords: "crm recruiters outreach people" },
      ],
    },
    {
      label: "Workspace",
      items: [
        { to: "/documents", label: "Documents", icon: FileText, keywords: "cv resume cover letter" },
        { to: "/activity", label: "Agent activity", icon: Activity, keywords: "agents tasks logs costs schedules" },
        { to: "/settings", label: "Settings", icon: Settings, keywords: "preferences integrations profile" },
      ],
    },
  ];
}

export function Sidebar({ onNavigate }: { onNavigate?: () => void }) {
  const groups = useNavGroups();
  const location = useLocation();
  return (
    <nav aria-label="Primary" className="flex h-full w-full flex-col">
      <div className="flex h-12 shrink-0 items-center px-4">
        <Logo />
      </div>
      <div className="flex-1 overflow-y-auto px-2 pt-1 pb-4">
        {groups.map((g, gi) => (
          <div key={gi} className={cn(gi > 0 && "mt-5")}>
            {g.label && <div className="mb-1 px-2 text-2xs font-medium text-fg-4">{g.label}</div>}
            <ul className="space-y-px">
              {g.items.map((item) => {
                const Icon = item.icon;
                return (
                  <li key={item.to}>
                    <NavLink
                      to={item.to}
                      end={item.end}
                      onClick={onNavigate}
                      className={({ isActive }) =>
                        cn(
                          "group flex h-7 items-center gap-2.5 rounded-md px-2 text-sm transition-colors duration-100",
                          isActive || (item.to === "/settings" && location.pathname.startsWith("/settings"))
                            ? "bg-surface-3 font-medium text-fg"
                            : "text-fg-2 hover:bg-surface-2 hover:text-fg",
                        )
                      }
                    >
                      {({ isActive }) => (
                        <>
                          <Icon className={cn("size-4 shrink-0", isActive ? "text-fg" : "text-fg-3 group-hover:text-fg-2")} strokeWidth={1.75} />
                          <span className="flex-1 truncate">{item.label}</span>
                          {item.count ? (
                            item.accentCount ? (
                              <Count value={item.count} tone="accent" />
                            ) : (
                              <span className="tnum text-xs text-fg-4">{item.count > 9999 ? "9.9k+" : item.count}</span>
                            )
                          ) : null}
                        </>
                      )}
                    </NavLink>
                  </li>
                );
              })}
            </ul>
          </div>
        ))}
      </div>
      <AgentsFooter onNavigate={onNavigate} />
    </nav>
  );
}

function AgentsFooter({ onNavigate }: { onNavigate?: () => void }) {
  const status = useSystemStatus();
  const stream = useActivityStream();
  const q = status.data?.queue;
  const alive = status.data?.worker.alive;
  const running = q?.running ?? 0;
  const queued = q?.queued ?? 0;
  // Tasks deferred on purpose (budget used up, plan limit, Claude busy): an idle worker isn't the whole story.
  const waiting = status.data?.waiting;
  const held = running === 0 && (waiting?.count ?? 0) > 0;
  const forBudget = (waiting?.for_budget ?? 0) > 0;
  const headline = status.isLoading
    ? "Checking agents…"
    : !alive
      ? "Worker offline"
      : running > 0
        ? `${running} agent task${running === 1 ? "" : "s"} running`
        : held
          ? forBudget
            ? "Waiting for Claude budget"
            : "Agents waiting"
          : "Agents idle";
  const feed = stream.status === "live" ? "live" : stream.status === "polling" ? "polling" : stream.status === "connecting" ? "connecting" : "offline";
  return (
    <NavLink
      to="/activity"
      onClick={onNavigate}
      title={
        held && forBudget
          ? "Today's Claude budget is used up. Waiting tasks resume when it resets, or right away if you raise it in Settings → Budgets & models."
          : undefined
      }
      className="mx-2 mb-2 flex items-center gap-2.5 rounded-md border border-line bg-surface px-2.5 py-2 text-xs transition-colors hover:bg-surface-2"
    >
      <span className="relative flex size-2 shrink-0">
        {alive && running > 0 && <span className="absolute inset-0 animate-ping rounded-full bg-good opacity-40" />}
        <span className={cn("relative size-2 rounded-full", status.isLoading ? "bg-fg-4" : !alive ? "bg-serious" : held ? "bg-warn" : "bg-good")} />
      </span>
      <span className="min-w-0 flex-1">
        <span className="block truncate font-medium text-fg">{headline}</span>
        <span className="block truncate text-fg-3">
          {status.isLoading
            ? " "
            : held && alive
              ? `${waiting?.count ?? 0} waiting · resumes ${relativeTime(waiting?.resumes_at)}`
              : `${queued} queued · feed ${feed}`}
        </span>
      </span>
    </NavLink>
  );
}
