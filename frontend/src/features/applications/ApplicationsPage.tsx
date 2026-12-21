import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ClipboardList, Columns3, MoreHorizontal, Rows3 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router";
import { AppStatusPill, CategoryLabel } from "@/components/domain/labels";
import {
  Button,
  ClearFilters,
  Count,
  DataTable,
  EmptyState,
  ErrorState,
  FilterSelect,
  Menu,
  MenuContent,
  MenuItem,
  MenuLabel,
  MenuSeparator,
  MenuTrigger,
  Money,
  Pagination,
  RelativeTime,
  ScoreBar,
  SearchInput,
  SegmentedControl,
  Skeleton,
  StatusPill,
  Switch,
  Toolbar,
  type Column,
  type SortOrder,
} from "@/components/ui";
import { useDebounced } from "@/hooks/useDebounced";
import { useUrlState } from "@/hooks/useUrlState";
import { api, type Query } from "@/lib/api";
import { cn } from "@/lib/cn";
import { APPLICATION_STATUS, MANUAL_APPLICATION_STATUSES, POST_SUBMISSION_STATUSES, SUBMISSION_METHOD, meta, options } from "@/lib/enums";
import { formatNumber } from "@/lib/format";
import { qk } from "@/lib/queryKeys";
import type { ApplicationSummary } from "@/lib/types";
import { useApplicationActions } from "./actions";

const CLOSED = new Set(["rejected", "withdrawn", "closed", "discarded", "failed", "paused"]);

export default function ApplicationsPage() {
  const url = useUrlState();
  const view = url.get("view") === "table" ? "table" : "board";
  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-wrap items-start justify-between gap-3 px-6 pt-5 pb-4">
        <div>
          <h1 className="text-lg font-semibold tracking-[-0.015em] text-fg">Applications</h1>
          <p className="mt-0.5 text-sm text-fg-3">From preparation to offer. Submissions only happen after your approval and are confirmed with evidence.</p>
        </div>
        <SegmentedControl
          value={view}
          onChange={(v) => url.set({ view: v === "board" ? null : v })}
          options={[
            { value: "board", label: "Board", icon: <Columns3 /> },
            { value: "table", label: "Table", icon: <Rows3 /> },
          ]}
        />
      </div>
      <div className="min-h-0 flex-1 border-t border-line">{view === "board" ? <Board /> : <TableView />}</div>
    </div>
  );
}

function StatusMenu({ app }: { app: ApplicationSummary }) {
  const actions = useApplicationActions();
  const navigate = useNavigate();
  const post = POST_SUBMISSION_STATUSES.includes(app.status as never);
  return (
    <Menu>
      <MenuTrigger asChild>
        <Button size="xs" variant="ghost" icon aria-label="Application actions" onClick={(e) => e.stopPropagation()}>
          <MoreHorizontal />
        </Button>
      </MenuTrigger>
      <MenuContent align="end" className="w-[220px]">
        <MenuItem onSelect={() => navigate(`/applications/${app.id}`)}>Open application</MenuItem>
        {app.status === "needs_review" && <MenuItem onSelect={() => navigate(`/approvals?id=${app.id}`)}>Review in Approval Center</MenuItem>}
        {(app.status === "drafting" || app.status === "needs_review" || app.status === "approved") && (
          <MenuItem onSelect={() => actions.pause.mutate(app.id)}>Pause</MenuItem>
        )}
        {app.status === "paused" && <MenuItem onSelect={() => actions.resume.mutate(app.id)}>Resume</MenuItem>}
        {(app.status === "needs_human" || app.status === "failed") && (
          <MenuItem onSelect={() => actions.retrySubmit.mutate(app.id)}>Retry submission</MenuItem>
        )}
        {post && (
          <>
            <MenuSeparator />
            <MenuLabel>Move to</MenuLabel>
            {MANUAL_APPLICATION_STATUSES.filter((s) => s !== app.status).map((s) => (
              <MenuItem key={s} onSelect={() => actions.setStatus.mutate({ id: app.id, status: s })}>
                <StatusPill tone={APPLICATION_STATUS[s].tone} label={APPLICATION_STATUS[s].label} />
              </MenuItem>
            ))}
          </>
        )}
      </MenuContent>
    </Menu>
  );
}

function Board() {
  const navigate = useNavigate();
  const [showClosed, setShowClosed] = useState(false);
  const { data, isLoading, error, refetch } = useQuery({ queryKey: qk.applicationBoard, queryFn: api.applications.board, refetchInterval: 60_000 });
  if (error) return <ErrorState error={error} what="the application board" onRetry={() => refetch()} />;
  if (isLoading) {
    return (
      <div className="flex gap-3 overflow-hidden p-4">
        {[0, 1, 2, 3].map((i) => (
          <div key={i} className="w-[284px] shrink-0 space-y-2">
            <Skeleton className="h-5 w-24" />
            <Skeleton className="h-24 w-full rounded-lg" />
            <Skeleton className="h-24 w-full rounded-lg" />
          </div>
        ))}
      </div>
    );
  }
  const columns = (data?.columns ?? []).filter((c) => showClosed || !CLOSED.has(c.status));
  const total = (data?.columns ?? []).reduce((s, c) => s + c.items.length, 0);
  if (total === 0) {
    return (
      <EmptyState
        className="mt-6"
        icon={<ClipboardList />}
        title="No applications yet"
        description="High-priority jobs are prepared automatically (tailored CV, cover letter, form answers) and land in the Approval Center. You can also prepare one from any job's detail panel."
        action={
          <Button asChild size="sm">
            <Link to="/jobs?sort=priority">Find a job to prepare</Link>
          </Button>
        }
      />
    );
  }
  const closedCount = (data?.columns ?? []).filter((c) => CLOSED.has(c.status)).reduce((s, c) => s + c.items.length, 0);
  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center justify-end gap-2 px-6 py-2 text-xs text-fg-3">
        <label className="flex items-center gap-2">
          <Switch checked={showClosed} onCheckedChange={setShowClosed} aria-label="Show closed columns" />
          Show paused & closed ({closedCount})
        </label>
      </div>
      <div className="flex min-h-0 flex-1 gap-3 overflow-x-auto px-6 pb-4">
        {columns.map((col) => (
          <section key={col.status} className="flex w-[284px] shrink-0 flex-col rounded-lg bg-surface-2/60">
            <header className="flex items-center justify-between px-3 pt-2.5 pb-2">
              <AppStatusPill status={col.status} />
              <Count value={col.items.length} />
            </header>
            <ul className="min-h-0 flex-1 space-y-2 overflow-y-auto px-2 pb-2">
              {col.items.length === 0 && <li className="px-2 py-6 text-center text-xs text-fg-4">Empty</li>}
              {col.items.map((a) => (
                <li key={a.id}>
                  <div
                    role="button"
                    tabIndex={0}
                    onClick={() => navigate(`/applications/${a.id}`)}
                    onKeyDown={(e) => e.key === "Enter" && navigate(`/applications/${a.id}`)}
                    className="group rounded-md border border-line bg-surface p-2.5 shadow-[0_1px_1px_rgba(0,0,0,0.03)] transition-[border-color,box-shadow] hover:border-line-strong hover:shadow-[0_2px_6px_-2px_rgba(0,0,0,0.08)]"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <p className="line-clamp-2 text-sm font-medium text-fg">{a.job_title}</p>
                        <p className="truncate text-xs text-fg-3">{a.company_name}</p>
                      </div>
                      <StatusMenu app={a} />
                    </div>
                    <div className="mt-2 flex flex-wrap items-center gap-x-2.5 gap-y-1">
                      <CategoryLabel category={a.category} plain />
                    </div>
                    <div className="mt-2 flex items-center justify-between gap-2 text-xs">
                      <Money value={a} className="text-xs text-fg-2" emptyLabel="" />
                      <ScoreBar score={a.priority_score} width={24} />
                    </div>
                    {(a.unresolved_count > 0 || a.next_follow_up_at || a.status_reason) && (
                      <div className="mt-2 border-t border-line pt-2 text-xs">
                        {a.unresolved_count > 0 ? (
                          <StatusPill tone="warn" soft label={`${a.unresolved_count} question${a.unresolved_count === 1 ? "" : "s"}`} />
                        ) : a.next_follow_up_at ? (
                          <span className="text-fg-3">
                            Follow-up <RelativeTime iso={a.next_follow_up_at} />
                          </span>
                        ) : (
                          <span className="line-clamp-2 text-fg-3">{a.status_reason}</span>
                        )}
                      </div>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          </section>
        ))}
      </div>
    </div>
  );
}

function TableView() {
  const url = useUrlState();
  const navigate = useNavigate();
  const [search, setSearch] = useState(url.get("q"));
  const dq = useDebounced(search, 300);
  const setUrl = url.set;
  const urlQ = url.get("q");
  useEffect(() => {
    if (dq !== urlQ) setUrl({ q: dq });
  }, [dq]); // eslint-disable-line react-hooks/exhaustive-deps
  const page = Number(url.get("page")) || 1;
  const sort = url.get("sort") || "updated";
  const query: Query = { status: url.get("status") || undefined, q: url.get("q") || undefined, sort, page, page_size: 50 };
  const list = useQuery({ queryKey: qk.applicationList(query), queryFn: ({ signal }) => api.applications.list(query, signal), placeholderData: keepPreviousData });

  const columns: Column<ApplicationSummary>[] = useMemo(
    () => [
      {
        id: "role",
        header: "Role",
        minWidth: 240,
        cell: (a) => (
          <div className="min-w-0 max-w-[380px]">
            <div className="truncate font-medium text-fg">{a.job_title}</div>
            <div className="truncate text-xs text-fg-3">
              {a.company_name}
              {a.location ? ` · ${a.location}` : ""}
            </div>
          </div>
        ),
      },
      {
        id: "status",
        header: "Status",
        width: 170,
        cell: (a) => (
          <span className="flex items-center gap-2">
            <AppStatusPill status={a.status} />
            {a.unresolved_count > 0 && <span className="tnum text-2xs text-warn-text">{a.unresolved_count}?</span>}
          </span>
        ),
      },
      { id: "category", header: "Category", width: 160, hideBelow: "lg", cell: (a) => <CategoryLabel category={a.category} plain /> },
      { id: "salary", header: "Salary (USD/yr)", align: "right", width: 130, hideBelow: "md", cell: (a) => <Money value={a} emptyLabel="—" /> },
      { id: "priority", header: "Priority", sortKey: "priority", align: "right", width: 96, cell: (a) => <ScoreBar score={a.priority_score} /> },
      { id: "method", header: "Method", width: 110, hideBelow: "xl", cell: (a) => <span className="text-fg-2">{meta(SUBMISSION_METHOD, a.method).label}</span> },
      {
        id: "submitted",
        header: "Submitted",
        sortKey: "submitted",
        align: "right",
        width: 100,
        hideBelow: "md",
        cell: (a) => <RelativeTime iso={a.submitted_at} short className="text-fg-3" />,
      },
      {
        id: "followup",
        header: "Next follow-up",
        align: "right",
        width: 120,
        hideBelow: "xl",
        cell: (a) => <RelativeTime iso={a.next_follow_up_at} className="text-fg-3" />,
      },
      { id: "updated", header: "Updated", sortKey: "updated", align: "right", width: 90, cell: (a) => <RelativeTime iso={a.updated_at} short className="text-fg-3" /> },
      { id: "menu", header: "", width: 44, align: "right", cell: (a) => <StatusMenu app={a} /> },
    ],
    [],
  );

  return (
    <div className="flex h-full flex-col">
      <div className="px-6 py-3">
        <Toolbar>
          <SearchInput value={search} onChange={setSearch} placeholder="Search role or company…" className="w-[240px]" />
          <FilterSelect label="Status" options={options(APPLICATION_STATUS)} value={url.getList("status")} onChange={(v) => url.set({ status: v })} />
          <ClearFilters
            show={!!url.get("status") || !!url.get("q")}
            onClear={() => {
              setSearch("");
              url.clear(["view"]);
            }}
          />
          {list.data && <span className={cn("ml-auto tnum text-xs text-fg-3")}>{formatNumber(list.data.total)} applications</span>}
        </Toolbar>
      </div>
      <div className="min-h-0 flex-1 overflow-auto border-t border-line bg-surface">
        {list.error && !list.data ? (
          <ErrorState error={list.error} what="applications" onRetry={() => list.refetch()} />
        ) : (
          <DataTable
            columns={columns}
            rows={list.data?.items}
            rowKey={(a) => a.id}
            loading={list.isLoading}
            fetching={list.isFetching && !list.isLoading}
            onRowClick={(a) => navigate(`/applications/${a.id}`)}
            sort={{ key: sort, order: "desc" as SortOrder }}
            onSortChange={(k) => url.set({ sort: k })}
            empty={<EmptyState icon={<ClipboardList />} title="No applications match" description="Applications appear here once the application agent prepares them." />}
          />
        )}
      </div>
      {list.data && list.data.total > 0 && (
        <Pagination page={page} pageSize={list.data.page_size} total={list.data.total} onPage={(n) => url.set({ page: n })} noun="applications" />
      )}
    </div>
  );
}
