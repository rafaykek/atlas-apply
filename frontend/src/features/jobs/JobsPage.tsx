import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Bookmark, BookmarkPlus, ChevronDown, Maximize2, Telescope, Trash2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router";
import {
  AppStatusPill,
  CategoryLabel,
  CompetitionLabel,
  EligibilityLabel,
  JobStagePill,
  RelocationLabel,
  SponsorRegisterBadges,
  SponsorshipLabel,
} from "@/components/domain/labels";
import {
  Badge,
  Button,
  ClearFilters,
  CountryList,
  DataTable,
  Dialog,
  Drawer,
  EmptyState,
  ErrorState,
  Field,
  FilterSelect,
  Input,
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
  ThresholdFilter,
  Toolbar,
  Tooltip,
  type Column,
  type SortOrder,
} from "@/components/ui";
import { useDebounced } from "@/hooks/useDebounced";
import { useLocalStorage } from "@/hooks/useLocalStorage";
import { useUrlState } from "@/hooks/useUrlState";
import { api, type Query } from "@/lib/api";
import {
  COMPETITION,
  ELIGIBILITY,
  JOB_CATEGORY,
  JOB_STAGE,
  RELOCATION,
  REMOTE_TYPE,
  SENIORITY,
  SPONSORSHIP,
  meta,
  options,
} from "@/lib/enums";
import { countryName, formatNumber } from "@/lib/format";
import { qk } from "@/lib/queryKeys";
import type { JobSummary } from "@/lib/types";
import { JobDetailView, JobHeaderActions, useJob } from "./JobDetail";

type Preset = "all" | "relocation" | "remote";

const PRESETS: Record<Preset, { title: string; description: string; storageKey: string }> = {
  all: {
    title: "Discover jobs",
    description: "Every posting the discovery agent found, qualified and scored against your profile and goals.",
    storageKey: "atlas-views-jobs",
  },
  relocation: {
    title: "Relocation opportunities",
    description: "Roles with visa sponsorship or relocation — your first priority. Sponsorship is shown as confirmed, likely or unknown, with evidence.",
    storageKey: "atlas-views-relocation",
  },
  remote: {
    title: "Remote opportunities",
    description: "International remote and contractor roles, with Pakistan eligibility and normalised USD compensation.",
    storageKey: "atlas-views-remote",
  },
};

const FILTER_KEYS = [
  "q", "category", "country", "remote_type", "eligible", "sponsorship", "relocation", "seniority", "stage", "source",
  "min_match", "min_priority", "competition", "min_salary_usd", "posted_within_days", "view",
];

const POSTED_OPTIONS = [
  { value: "1", label: "Last 24 hours" },
  { value: "3", label: "Last 3 days" },
  { value: "7", label: "Last 7 days" },
  { value: "14", label: "Last 14 days" },
  { value: "30", label: "Last 30 days" },
];

export default function JobsPage({ preset = "all" }: { preset?: string }) {
  const p = (["all", "relocation", "remote"].includes(preset) ? preset : "all") as Preset;
  const cfg = PRESETS[p];
  const url = useUrlState();
  const navigate = useNavigate();
  const [search, setSearch] = useState(url.get("q"));
  const dq = useDebounced(search, 300);
  const urlQ = url.get("q");
  const setUrl = url.set;
  useEffect(() => {
    if (dq !== urlQ) setUrl({ q: dq });
  }, [dq]); // eslint-disable-line react-hooks/exhaustive-deps

  const page = Number(url.get("page")) || 1;
  const sortKey = url.get("sort") || "priority";
  const order = (url.get("order") || "desc") as SortOrder;
  const view = p === "all" ? url.get("view") || "all" : p;

  const query: Query = {
    q: url.get("q") || undefined,
    view,
    category: url.get("category") || undefined,
    country: url.get("country") || undefined,
    remote_type: url.get("remote_type") || undefined,
    eligible: url.get("eligible") || undefined,
    sponsorship: url.get("sponsorship") || undefined,
    relocation: url.get("relocation") || undefined,
    seniority: url.get("seniority") || undefined,
    stage: url.get("stage") || undefined,
    source: url.get("source") || undefined,
    min_match: url.get("min_match") || undefined,
    min_priority: url.get("min_priority") || undefined,
    competition: url.get("competition") || undefined,
    min_salary_usd: url.get("min_salary_usd") || undefined,
    posted_within_days: url.get("posted_within_days") || undefined,
    include_filtered: view === "filtered" ? true : undefined,
    sort: sortKey,
    order,
    page,
    page_size: 50,
  };

  const list = useQuery({
    queryKey: qk.jobList(query),
    queryFn: ({ signal }) => api.jobs.list(query, signal),
    placeholderData: keepPreviousData,
  });
  const facets = useQuery({ queryKey: qk.jobFacets, queryFn: () => api.jobs.facets(), staleTime: 60_000 });
  const jobId = Number(url.get("job")) || null;
  const anyFilter = FILTER_KEYS.some((k) => k !== "view" && url.get(k));

  const columns = useMemo(() => buildColumns(p), [p]);

  const f = facets.data;
  const catOptions = (p === "relocation"
    ? (["relocation_visa", "remote_to_relocation"] as string[])
    : p === "remote"
      ? ["remote_pk_eligible", "contractor", "remote_unclear"]
      : options(JOB_CATEGORY).map((o) => o.value)
  ).map((v) => ({ value: v, label: meta(JOB_CATEGORY, v).label, count: f?.categories.find((c) => c.value === v)?.count }));
  const countryOptions = (f?.countries ?? []).map((c) => ({ value: c.code, label: `${countryName(c.code)}`, text: `${countryName(c.code)} ${c.code}`, count: c.count }));
  const sourceOptions = (f?.sources ?? []).map((s) => ({ value: s.name, label: s.name, count: s.count }));
  const stageOptions = options(JOB_STAGE).map((o) => ({ ...o, count: f?.stages.find((s) => s.value === o.value)?.count }));
  const seniorityOptions = options(SENIORITY).map((o) => ({ ...o, count: f?.seniority.find((s) => s.value === o.value)?.count }));

  const filters = (
    <Toolbar>
      <SearchInput value={search} onChange={setSearch} placeholder="Search title, company, skill…" className="w-[240px]" />
      <FilterSelect label="Category" options={catOptions} value={url.getList("category")} onChange={(v) => url.set({ category: v })} />
      <FilterSelect label="Country" options={countryOptions} value={url.getList("country")} onChange={(v) => url.set({ country: v })} searchable />
      <ThresholdFilter
        label="Salary"
        value={url.get("min_salary_usd")}
        onChange={(v) => url.set({ min_salary_usd: v })}
        presets={[40000, 60000, 80000, 100000, 120000]}
        format={(n) => `$${Math.round(n / 1000)}k/yr`}
        unit="USD/yr"
        inputPrefix="$"
      />
      {p !== "remote" && (
        <FilterSelect label="Sponsorship" options={options(SPONSORSHIP)} value={url.getList("sponsorship")} onChange={(v) => url.set({ sponsorship: v })} />
      )}
      {p !== "remote" && (
        <FilterSelect label="Relocation" options={options(RELOCATION)} value={url.getList("relocation")} onChange={(v) => url.set({ relocation: v })} />
      )}
      {p !== "relocation" && (
        <FilterSelect label="PK eligibility" options={options(ELIGIBILITY)} value={url.getList("eligible")} onChange={(v) => url.set({ eligible: v })} />
      )}
      <FilterSelect label="Work mode" options={options(REMOTE_TYPE)} value={url.getList("remote_type")} onChange={(v) => url.set({ remote_type: v })} />
      <ThresholdFilter label="Match" value={url.get("min_match")} onChange={(v) => url.set({ min_match: v })} presets={[80, 70, 60, 50]} format={String} />
      <ThresholdFilter label="Priority" value={url.get("min_priority")} onChange={(v) => url.set({ min_priority: v })} presets={[80, 70, 60, 50]} format={String} />
      <FilterSelect label="Competition" options={options(COMPETITION)} value={url.getList("competition")} onChange={(v) => url.set({ competition: v })} />
      <FilterSelect label="Seniority" options={seniorityOptions} value={url.getList("seniority")} onChange={(v) => url.set({ seniority: v })} />
      <FilterSelect
        label="Posted"
        multiple={false}
        options={POSTED_OPTIONS}
        value={url.get("posted_within_days") ? [url.get("posted_within_days")] : []}
        onChange={(v) => url.set({ posted_within_days: v[0] ?? null })}
      />
      <FilterSelect label="Source" options={sourceOptions} value={url.getList("source")} onChange={(v) => url.set({ source: v })} />
      <FilterSelect label="Stage" options={stageOptions} value={url.getList("stage")} onChange={(v) => url.set({ stage: v })} />
      <ClearFilters
        show={anyFilter}
        onClear={() => {
          setSearch("");
          url.clear(["view", "sort", "order"]);
        }}
      />
    </Toolbar>
  );

  return (
    <div className="flex h-full flex-col">
      <div className="px-6 pt-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2.5">
              <h1 className="text-lg font-semibold tracking-[-0.015em] text-fg">{cfg.title}</h1>
              {list.data && <span className="tnum text-sm text-fg-3">{formatNumber(list.data.total)}</span>}
            </div>
            <p className="mt-0.5 max-w-[760px] text-sm text-fg-3">{cfg.description}</p>
          </div>
          <div className="flex items-center gap-2">
            {p === "all" && (
              <SegmentedControl
                value={view as "all" | "high_priority" | "filtered"}
                onChange={(v) => url.set({ view: v === "all" ? null : v })}
                options={[
                  { value: "all", label: "Active" },
                  { value: "high_priority", label: "High priority" },
                  { value: "filtered", label: "Filtered out" },
                ]}
              />
            )}
            <SavedViews storageKey={cfg.storageKey} />
          </div>
        </div>
        <div className="mt-4 pb-3">{filters}</div>
      </div>

      <div className="min-h-0 flex-1 overflow-auto border-t border-line bg-surface">
        {list.error && !list.data ? (
          <ErrorState error={list.error} what="jobs" onRetry={() => list.refetch()} />
        ) : (
          <DataTable
            columns={columns}
            rows={list.data?.items}
            rowKey={(r) => r.id}
            loading={list.isLoading}
            fetching={list.isFetching && !list.isLoading}
            onRowClick={(r) => url.set({ job: r.id }, { replace: false })}
            activeKey={jobId}
            sort={{ key: sortKey, order }}
            onSortChange={(key, o) => url.set({ sort: key, order: o })}
            empty={
              anyFilter ? (
                <EmptyState
                  icon={<Telescope />}
                  title="No jobs match these filters"
                  description="Try widening the salary floor or removing a filter."
                  action={
                    <Button size="sm" onClick={() => { setSearch(""); url.clear(["view"]); }}>
                      Clear filters
                    </Button>
                  }
                />
              ) : (
                <EmptyState
                  icon={<Telescope />}
                  title={p === "relocation" ? "No relocation roles yet" : p === "remote" ? "No international remote roles yet" : "No jobs discovered yet"}
                  description={
                    p === "relocation"
                      ? "The discovery agent checks company boards and feeds every few hours and cross-references UK/NL sponsor registers. Roles with sponsorship or relocation evidence appear here."
                      : p === "remote"
                        ? "Remote roles open to candidates in Pakistan (worldwide, EMEA/APAC or contractor) appear here as soon as they're qualified."
                        : "Discovery runs on a schedule across enabled sources. Check Settings → Sources, or run a source now from there."
                  }
                  action={
                    <Button asChild size="sm">
                      <Link to="/settings/sources">Manage sources</Link>
                    </Button>
                  }
                />
              )
            }
          />
        )}
      </div>
      {list.data && list.data.total > 0 && (
        <Pagination page={page} pageSize={list.data.page_size} total={list.data.total} onPage={(n) => url.set({ page: n })} noun="jobs" />
      )}

      <JobDrawer id={jobId} onClose={() => url.set({ job: null }, { replace: false })} onExpand={(id) => navigate(`/jobs/${id}`)} />
    </div>
  );
}

function JobDrawer({ id, onClose, onExpand }: { id: number | null; onClose: () => void; onExpand: (id: number) => void }) {
  const { data: job } = useJob(id);
  return (
    <Drawer
      open={id !== null}
      onOpenChange={(o) => !o && onClose()}
      title={job?.title ?? "Job"}
      subtitle={job ? `${job.company_name}${job.location_raw ? ` · ${job.location_raw}` : ""}` : undefined}
      width={720}
      actions={
        id !== null && (
          <Tooltip content="Open full page">
            <Button variant="ghost" size="sm" icon aria-label="Open full page" onClick={() => onExpand(id)}>
              <Maximize2 />
            </Button>
          </Tooltip>
        )
      }
    >
      {id !== null && (
        <>
          {job && (
            <div className="space-y-3 border-b border-line px-5 py-3.5">
              <div className="flex flex-wrap items-center gap-2">
                <CategoryLabel category={job.category} />
                <JobStagePill stage={job.stage} />
                {job.application_status && <AppStatusPill status={job.application_status} />}
                {!job.is_active && <Badge>Closed</Badge>}
              </div>
              <JobHeaderActions job={job} />
            </div>
          )}
          <JobDetailView id={id} showHeader={false} />
        </>
      )}
    </Drawer>
  );
}

function RoleCell({ r }: { r: JobSummary }) {
  return (
    <div className="min-w-0 max-w-[420px]">
      <div className="truncate font-medium text-fg">{r.title}</div>
      <div className="truncate text-xs text-fg-3">
        {r.company_name}
        {r.location_raw ? ` · ${r.location_raw}` : ""}
      </div>
    </div>
  );
}

function buildColumns(p: Preset): Column<JobSummary>[] {
  const role: Column<JobSummary> = { id: "role", header: "Role", cell: (r) => <RoleCell r={r} />, minWidth: 260 };
  const priority: Column<JobSummary> = { id: "priority", header: "Priority", sortKey: "priority", align: "right", width: 96, cell: (r) => <ScoreBar score={r.priority_score} /> };
  const match: Column<JobSummary> = { id: "match", header: "Match", sortKey: "match", align: "right", width: 96, hideBelow: "md", cell: (r) => <ScoreBar score={r.match_score} /> };
  const competition: Column<JobSummary> = {
    id: "competition",
    header: "Competition",
    sortKey: "competition",
    align: "right",
    width: 110,
    hideBelow: "lg",
    cell: (r) => <CompetitionLabel level={r.competition_level} short />,
  };
  const salary: Column<JobSummary> = { id: "salary", header: "Salary (USD/yr)", sortKey: "salary", align: "right", width: 130, hideBelow: "sm", cell: (r) => <Money value={r} emptyLabel="—" /> };
  const posted: Column<JobSummary> = {
    id: "posted",
    header: "Posted",
    sortKey: "posted",
    align: "right",
    width: 80,
    hideBelow: "lg",
    cell: (r) => <RelativeTime iso={r.posted_at ?? r.discovered_at} short className="text-fg-3" />,
  };
  const countries: Column<JobSummary> = { id: "countries", header: "Location", width: 150, hideBelow: "lg", cell: (r) => <CountryList codes={r.countries} /> };
  const status: Column<JobSummary> = {
    id: "status",
    header: "Status",
    width: 140,
    hideBelow: "xl",
    cell: (r) => (r.application_status ? <AppStatusPill status={r.application_status} /> : <JobStagePill stage={r.stage} />),
  };

  if (p === "relocation") {
    return [
      role,
      countries,
      { id: "sponsorship", header: "Sponsorship", width: 150, cell: (r) => <SponsorshipLabel value={r.visa_sponsorship} short /> },
      { id: "relocation", header: "Relocation", width: 120, hideBelow: "md", cell: (r) => <RelocationLabel value={r.relocation} short /> },
      {
        id: "register",
        header: "Sponsor register",
        width: 170,
        hideBelow: "xl",
        cell: (r) =>
          Object.keys(r.sponsor_status ?? {}).length > 0 ? (
            <SponsorRegisterBadges status={r.sponsor_status as Record<string, unknown>} />
          ) : (
            <span className="text-fg-4">—</span>
          ),
      },
      salary,
      match,
      competition,
      priority,
      posted,
    ];
  }
  if (p === "remote") {
    return [
      role,
      { id: "eligible", header: "PK eligibility", width: 130, cell: (r) => <EligibilityLabel value={r.pakistan_eligible} short /> },
      {
        id: "scope",
        header: "Remote scope",
        width: 170,
        hideBelow: "md",
        cell: (r) => <span className="block max-w-[170px] truncate text-fg-2" title={r.remote_scope ?? undefined}>{r.remote_scope ?? <span className="text-fg-4">—</span>}</span>,
      },
      { id: "category", header: "Type", width: 150, hideBelow: "lg", cell: (r) => <CategoryLabel category={r.category} plain /> },
      salary,
      match,
      competition,
      priority,
      posted,
    ];
  }
  return [
    role,
    { id: "category", header: "Category", width: 170, hideBelow: "md", cell: (r) => <CategoryLabel category={r.category} plain /> },
    countries,
    salary,
    { id: "sponsorship", header: "Sponsorship", width: 120, hideBelow: "xl", cell: (r) => <SponsorshipLabel value={r.visa_sponsorship} short /> },
    match,
    competition,
    priority,
    posted,
    status,
  ];
}

// --- saved views ---------------------------------------------------------------------------------------

interface SavedView {
  name: string;
  query: string;
}

function SavedViews({ storageKey }: { storageKey: string }) {
  const [views, setViews] = useLocalStorage<SavedView[]>(storageKey, []);
  const url = useUrlState();
  const navigate = useNavigate();
  const [saving, setSaving] = useState(false);
  const [name, setName] = useState("");
  const current = (() => {
    const p = new URLSearchParams(url.snapshot);
    p.delete("job");
    p.delete("page");
    return p.toString();
  })();
  const activeView = views.find((v) => v.query === current && current !== "");

  return (
    <>
      <Menu>
        <MenuTrigger asChild>
          <Button size="sm" leading={<Bookmark />} trailing={<ChevronDown className="opacity-60" />}>
            {activeView ? activeView.name : "Views"}
          </Button>
        </MenuTrigger>
        <MenuContent className="w-[240px]">
          <MenuLabel>Saved views</MenuLabel>
          {views.length === 0 && <p className="px-2 pb-2 text-xs text-fg-3">Save filter combinations you use often.</p>}
          {views.map((v) => (
            <MenuItem key={v.name} onSelect={() => navigate({ search: v.query })}>
              <span className="flex w-full items-center justify-between gap-2">
                <span className="truncate">{v.name}</span>
                <button
                  type="button"
                  aria-label={`Delete view ${v.name}`}
                  className="rounded p-0.5 text-fg-4 hover:text-crit-text"
                  onClick={(e) => {
                    e.stopPropagation();
                    e.preventDefault();
                    setViews(views.filter((x) => x.name !== v.name));
                  }}
                >
                  <Trash2 className="size-3" />
                </button>
              </span>
            </MenuItem>
          ))}
          <MenuSeparator />
          <MenuItem icon={<BookmarkPlus />} disabled={!current} onSelect={() => setSaving(true)}>
            Save current view…
          </MenuItem>
        </MenuContent>
      </Menu>
      <Dialog
        open={saving}
        onOpenChange={setSaving}
        size="sm"
        title="Save view"
        description="Saves the current filters and sort. Views are just URLs — you can also bookmark or share them."
        footer={
          <>
            <Button variant="ghost" onClick={() => setSaving(false)}>
              Cancel
            </Button>
            <Button
              variant="primary"
              disabled={!name.trim()}
              onClick={() => {
                setViews([...views.filter((v) => v.name !== name.trim()), { name: name.trim(), query: current }]);
                setName("");
                setSaving(false);
              }}
            >
              Save view
            </Button>
          </>
        }
      >
        <Field label="Name">
          <Input autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. DE + NL, sponsorship confirmed, $70k+" />
        </Field>
      </Dialog>
    </>
  );
}
