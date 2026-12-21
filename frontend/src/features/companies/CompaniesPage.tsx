import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Building2, Plus } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router";
import { SponsorRegisterBadges } from "@/components/domain/labels";
import {
  Button,
  ClearFilters,
  DataTable,
  Dialog,
  EmptyState,
  ErrorState,
  Field,
  FilterSelect,
  Input,
  Pagination,
  RelativeTime,
  ScoreBar,
  SearchInput,
  Select,
  StatusPill,
  Switch,
  Toolbar,
  Tooltip,
  type Column,
} from "@/components/ui";
import { useDebounced } from "@/hooks/useDebounced";
import { useUrlState } from "@/hooks/useUrlState";
import { api, type Query } from "@/lib/api";
import { RESEARCH_STATUS, meta } from "@/lib/enums";
import { formatNumber } from "@/lib/format";
import { qk } from "@/lib/queryKeys";
import type { CompanySummary } from "@/lib/types";

export function useTrackToggle() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { id: number; track_jobs: boolean }) => api.companies.update(v.id, { track_jobs: v.track_jobs }),
    onSuccess: (d) => {
      qc.setQueryData(qk.company(d.id), d);
      void qc.invalidateQueries({ queryKey: qk.companies });
    },
    meta: { successMessage: "Tracking updated" },
  });
}

export default function CompaniesPage() {
  const url = useUrlState();
  const navigate = useNavigate();
  const [adding, setAdding] = useState(false);
  const [search, setSearch] = useState(url.get("q"));
  const dq = useDebounced(search, 300);
  const setUrl = url.set;
  const urlQ = url.get("q");
  useEffect(() => {
    if (dq !== urlQ) setUrl({ q: dq });
  }, [dq]); // eslint-disable-line react-hooks/exhaustive-deps
  const page = Number(url.get("page")) || 1;
  const sort = url.get("sort") || "priority";
  const query: Query = {
    q: url.get("q") || undefined,
    tracked: url.get("tracked") || undefined,
    has_research: url.get("has_research") || undefined,
    sort,
    page,
    page_size: 50,
  };
  const list = useQuery({ queryKey: qk.companyList(query), queryFn: ({ signal }) => api.companies.list(query, signal), placeholderData: keepPreviousData });
  const track = useTrackToggle();

  const columns: Column<CompanySummary>[] = useMemo(
    () => [
      {
        id: "name",
        header: "Company",
        sortKey: "name",
        sortDefault: "asc",
        minWidth: 220,
        cell: (c) => (
          <div className="flex items-center gap-2.5">
            <span className="flex size-7 shrink-0 items-center justify-center rounded-md border border-line bg-surface-2 text-2xs font-semibold text-fg-2">
              {c.name.slice(0, 2).toUpperCase()}
            </span>
            <div className="min-w-0">
              <div className="truncate font-medium text-fg">{c.name}</div>
              <div className="truncate text-xs text-fg-3">{[c.domain, c.hq_country, c.size && `${c.size} people`].filter(Boolean).join(" · ") || "—"}</div>
            </div>
          </div>
        ),
      },
      { id: "jobs", header: "Open jobs", sortKey: "jobs", align: "right", width: 96, cell: (c) => <span className="tnum">{formatNumber(c.open_jobs)}</span> },
      { id: "priority", header: "Top priority", sortKey: "priority", align: "right", width: 110, cell: (c) => <ScoreBar score={c.top_priority} /> },
      {
        id: "sponsor",
        header: "Sponsor register",
        width: 180,
        hideBelow: "lg",
        cell: (c) => <SponsorRegisterBadges status={c.sponsor_status as Record<string, unknown>} />,
      },
      {
        id: "research",
        header: "Research",
        sortKey: "recent",
        width: 170,
        hideBelow: "md",
        cell: (c) => {
          const m = meta(RESEARCH_STATUS, c.research_status);
          return (
            <span className="flex items-center gap-2">
              <StatusPill tone={m.tone} label={m.label} pulse={c.research_status === "queued"} />
              {c.last_researched_at && <RelativeTime iso={c.last_researched_at} short className="text-2xs text-fg-4" />}
            </span>
          );
        },
      },
      { id: "contacts", header: "Contacts", align: "right", width: 88, hideBelow: "xl", cell: (c) => <span className="tnum text-fg-2">{c.contacts_count}</span> },
      {
        id: "track",
        header: "Track board",
        align: "right",
        width: 100,
        cell: (c) => (
          <Tooltip content={c.ats_type ? `Polls its ${c.ats_type} board for new jobs` : "No ATS board detected"}>
            <span className="inline-flex" onClick={(e) => e.stopPropagation()}>
              <Switch checked={c.track_jobs} onCheckedChange={(v) => track.mutate({ id: c.id, track_jobs: v })} aria-label={`Track ${c.name}`} />
            </span>
          </Tooltip>
        ),
      },
    ],
    [track],
  );

  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-wrap items-start justify-between gap-3 px-6 pt-5">
        <div>
          <div className="flex items-center gap-2.5">
            <h1 className="text-lg font-semibold tracking-[-0.015em] text-fg">Company intelligence</h1>
            {list.data && <span className="tnum text-sm text-fg-3">{formatNumber(list.data.total)}</span>}
          </div>
          <p className="mt-0.5 max-w-[760px] text-sm text-fg-3">
            Employers behind your opportunities: research dossiers, open roles, contacts and official visa-sponsor register status.
          </p>
        </div>
        <Button size="sm" leading={<Plus />} onClick={() => setAdding(true)}>
          Add company
        </Button>
      </div>
      <div className="px-6 py-3">
        <Toolbar>
          <SearchInput value={search} onChange={setSearch} placeholder="Search companies…" className="w-[240px]" />
          <FilterSelect
            label="Tracking"
            multiple={false}
            options={[
              { value: "true", label: "Tracked boards" },
              { value: "false", label: "Not tracked" },
            ]}
            value={url.get("tracked") ? [url.get("tracked")] : []}
            onChange={(v) => url.set({ tracked: v[0] ?? null })}
          />
          <FilterSelect
            label="Research"
            multiple={false}
            options={[
              { value: "true", label: "Has dossier" },
              { value: "false", label: "Not researched" },
            ]}
            value={url.get("has_research") ? [url.get("has_research")] : []}
            onChange={(v) => url.set({ has_research: v[0] ?? null })}
          />
          <ClearFilters show={["q", "tracked", "has_research"].some((k) => url.get(k))} onClear={() => { setSearch(""); url.clear(["sort"]); }} />
        </Toolbar>
      </div>
      <div className="min-h-0 flex-1 overflow-auto border-t border-line bg-surface">
        {list.error && !list.data ? (
          <ErrorState error={list.error} what="companies" onRetry={() => list.refetch()} />
        ) : (
          <DataTable
            columns={columns}
            rows={list.data?.items}
            rowKey={(c) => c.id}
            loading={list.isLoading}
            fetching={list.isFetching && !list.isLoading}
            onRowClick={(c) => navigate(`/companies/${c.id}`)}
            sort={{ key: sort, order: sort === "name" ? "asc" : "desc" }}
            onSortChange={(k) => url.set({ sort: k })}
            empty={
              <EmptyState
                icon={<Building2 />}
                title="No companies yet"
                description="Companies are created as jobs are discovered, and from the curated seed list of AI-first employers. Add one by URL to track its job board."
                action={
                  <Button size="sm" onClick={() => setAdding(true)}>
                    Add company
                  </Button>
                }
              />
            }
          />
        )}
      </div>
      {list.data && list.data.total > 0 && <Pagination page={page} pageSize={list.data.page_size} total={list.data.total} onPage={(n) => url.set({ page: n })} noun="companies" />}
      <AddCompanyDialog open={adding} onOpenChange={setAdding} />
    </div>
  );
}

const ATS_OPTIONS = ["greenhouse", "lever", "ashby", "workable", "smartrecruiters", "recruitee", "personio", "workday"].map((v) => ({ value: v, label: v.charAt(0).toUpperCase() + v.slice(1) }));

function AddCompanyDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (v: boolean) => void }) {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [f, setF] = useState({ name: "", website: "", careers_url: "", ats_type: "", ats_slug: "" });
  const create = useMutation({
    mutationFn: () =>
      api.companies.create({
        name: f.name || undefined,
        website: f.website || undefined,
        careers_url: f.careers_url || undefined,
        ats_type: f.ats_type || undefined,
        ats_slug: f.ats_slug || undefined,
      }),
    onSuccess: (c) => {
      void qc.invalidateQueries({ queryKey: qk.companies });
      onOpenChange(false);
      setF({ name: "", website: "", careers_url: "", ats_type: "", ats_slug: "" });
      navigate(`/companies/${c.id}`);
    },
    meta: { successMessage: "Company added — scanning its job board" },
  });
  const set = (k: keyof typeof f) => (v: string) => setF((s) => ({ ...s, [k]: v }));
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title="Add a company"
      description="Paste its careers page — Atlas Apply detects the ATS (Greenhouse, Lever, Ashby…), tracks the board and scans it for matching roles."
      footer={
        <>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button variant="primary" disabled={!f.careers_url && !f.website && !f.name} loading={create.isPending} onClick={() => create.mutate()}>
            Add & scan
          </Button>
        </>
      }
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Careers page URL" className="sm:col-span-2">
          <Input autoFocus value={f.careers_url} onChange={(e) => set("careers_url")(e.target.value)} placeholder="https://boards.greenhouse.io/acme" />
        </Field>
        <Field label="Company name">
          <Input value={f.name} onChange={(e) => set("name")(e.target.value)} />
        </Field>
        <Field label="Website">
          <Input value={f.website} onChange={(e) => set("website")(e.target.value)} placeholder="https://acme.com" />
        </Field>
        <Field label="ATS (optional)" hint="Only if detection fails">
          <Select value={f.ats_type} onValueChange={set("ats_type")} options={ATS_OPTIONS} allowEmpty emptyLabel="Detect automatically" />
        </Field>
        <Field label="ATS board slug (optional)">
          <Input value={f.ats_slug} onChange={(e) => set("ats_slug")(e.target.value)} placeholder="acme" />
        </Field>
      </div>
    </Dialog>
  );
}
