import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink, FileText, FileUp, History } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";
import { QAStatusPill } from "@/components/domain/labels";
import {
  Badge,
  Button,
  ClearFilters,
  DataTable,
  EmptyState,
  ErrorState,
  FilterSelect,
  Pagination,
  Panel,
  RelativeTime,
  SearchInput,
  Skeleton,
  StatusPill,
  Toolbar,
  type Column,
} from "@/components/ui";
import { useDebounced } from "@/hooks/useDebounced";
import { useUrlState } from "@/hooks/useUrlState";
import { api, type Query } from "@/lib/api";
import { cn } from "@/lib/cn";
import { DOCUMENT_KIND, DOCUMENT_STATUS, agentLabel, meta, options } from "@/lib/enums";
import { formatDate, formatNumber } from "@/lib/format";
import { qk } from "@/lib/queryKeys";
import type { DocumentSummary } from "@/lib/types";
import { DocumentLinks } from "@/features/shared/review";

export default function DocumentsPage() {
  return (
    <div className="flex h-full flex-col">
      <div className="px-6 pt-5">
        <h1 className="text-lg font-semibold tracking-[-0.015em] text-fg">Documents</h1>
        <p className="mt-0.5 max-w-[760px] text-sm text-fg-3">
          Your master CV and every document generated from it. Tailored versions only select, reorder and rephrase facts from your verified profile — each change is logged with its reason.
        </p>
      </div>
      <div className="px-6 pt-5">
        <MasterCvPanel />
      </div>
      <GeneratedDocuments />
    </div>
  );
}

function MasterCvPanel() {
  const qc = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const [showVersions, setShowVersions] = useState(false);
  const { data, isLoading, error } = useQuery({ queryKey: qk.masterCv, queryFn: api.masterCv.list });
  const upload = useMutation({
    mutationFn: (f: File) => api.masterCv.upload(f),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qk.masterCv });
      void qc.invalidateQueries({ queryKey: qk.profile });
    },
    meta: { successMessage: "New CV version uploaded — the profile agent is extracting it" },
  });
  const [fileError, setFileError] = useState<string | null>(null);
  const cur = data?.current;

  return (
    <Panel>
      <div className="flex flex-wrap items-center justify-between gap-4 px-4 py-3.5">
        <div className="flex min-w-0 items-center gap-3">
          <span className="flex size-9 shrink-0 items-center justify-center rounded-md border border-line bg-surface-2 text-fg-3">
            <FileText className="size-4" />
          </span>
          <div className="min-w-0">
            <p className="text-sm font-semibold text-fg">Master CV</p>
            {isLoading ? (
              <Skeleton className="mt-1 h-3 w-48" />
            ) : error ? (
              <p className="text-xs text-fg-3">Master CV versions aren't available from the API yet.</p>
            ) : cur ? (
              <p className="truncate text-xs text-fg-3">
                Version {cur.version_no} · {cur.original_filename ?? "uploaded file"} · added {formatDate(cur.created_at)} by {cur.created_by}
              </p>
            ) : (
              <p className="text-xs text-fg-3">No CV uploaded yet — upload a PDF to build your knowledge base.</p>
            )}
          </div>
        </div>
        <div className="flex items-center gap-2">
          {cur && (
            <Button asChild size="sm" variant="ghost">
              <a href={cur.file_url || api.masterCv.fileUrl(cur.id)} target="_blank" rel="noreferrer">
                View PDF <ExternalLink />
              </a>
            </Button>
          )}
          {(data?.versions.length ?? 0) > 1 && (
            <Button size="sm" variant="ghost" leading={<History />} onClick={() => setShowVersions((s) => !s)}>
              {data!.versions.length} versions
            </Button>
          )}
          <input
            ref={input}
            type="file"
            accept="application/pdf"
            className="hidden"
            onChange={(e) => {
              const f = e.target.files?.[0];
              e.target.value = "";
              if (!f) return;
              if (f.type !== "application/pdf") return setFileError("Upload a PDF file.");
              if (f.size > 5 * 1024 * 1024) return setFileError("The PDF must be 5 MB or smaller.");
              setFileError(null);
              upload.mutate(f);
            }}
          />
          <Button size="sm" leading={<FileUp />} loading={upload.isPending} onClick={() => input.current?.click()}>
            Upload new version
          </Button>
        </div>
      </div>
      {fileError && <p className="border-t border-line px-4 py-2 text-xs text-crit-text">{fileError}</p>}
      {showVersions && data && (
        <ul className="divide-y divide-line border-t border-line">
          {data.versions.map((v) => (
            <li key={v.id} className="flex items-center justify-between gap-3 px-4 py-2 text-sm">
              <span className="flex min-w-0 items-center gap-2">
                <span className="tnum text-fg">v{v.version_no}</span>
                {v.is_current && <StatusPill tone="good" label="Current" />}
                <span className="truncate text-fg-3">{v.original_filename}</span>
                {v.notes && <span className="truncate text-xs text-fg-4">— {v.notes}</span>}
              </span>
              <span className="flex shrink-0 items-center gap-3 text-xs text-fg-3">
                <RelativeTime iso={v.created_at} />
                <a href={v.file_url || api.masterCv.fileUrl(v.id)} target="_blank" rel="noreferrer" className="text-accent-text hover:underline">
                  PDF
                </a>
              </span>
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}

function GeneratedDocuments() {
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
  const query: Query = { kind: url.get("kind") || undefined, q: url.get("q") || undefined, application_id: url.get("application_id") || undefined, page, page_size: 50 };
  const list = useQuery({ queryKey: qk.documentList(query), queryFn: ({ signal }) => api.documents.list(query, signal), placeholderData: keepPreviousData });

  const columns: Column<DocumentSummary>[] = useMemo(
    () => [
      {
        id: "title",
        header: "Document",
        minWidth: 260,
        cell: (d) => (
          <div className="min-w-0 max-w-[460px]">
            <div className="truncate font-medium text-fg">{d.title}</div>
            <div className="truncate text-xs text-fg-3">
              {d.generated_by ? `${d.generated_by === "user" ? "Edited by you" : agentLabel(d.generated_by)}` : "—"}
              {d.model ? ` · ${d.model}` : ""}
            </div>
          </div>
        ),
      },
      { id: "kind", header: "Type", width: 150, cell: (d) => <Badge>{meta(DOCUMENT_KIND, d.kind).label}</Badge> },
      { id: "version", header: "Version", align: "right", width: 80, cell: (d) => <span className="tnum text-fg-2">v{d.version}</span> },
      { id: "status", header: "Status", width: 120, hideBelow: "md", cell: (d) => <StatusPill tone={meta(DOCUMENT_STATUS, d.status).tone} label={meta(DOCUMENT_STATUS, d.status).label} /> },
      { id: "qa", header: "QA", width: 130, hideBelow: "lg", cell: (d) => <QAStatusPill status={d.qa_status} /> },
      {
        id: "app",
        header: "Application",
        width: 110,
        hideBelow: "xl",
        cell: (d) =>
          d.application_id ? (
            <Link to={`/applications/${d.application_id}`} onClick={(e) => e.stopPropagation()} className="text-accent-text hover:underline">
              #{d.application_id}
            </Link>
          ) : (
            <span className="text-fg-4">—</span>
          ),
      },
      { id: "created", header: "Created", align: "right", width: 90, cell: (d) => <RelativeTime iso={d.created_at} short className="text-fg-3" /> },
      { id: "files", header: "", align: "right", width: 150, hideBelow: "lg", cell: (d) => <span onClick={(e) => e.stopPropagation()}><DocumentLinks doc={d} className="justify-end" /></span> },
    ],
    [],
  );

  return (
    <div className="mt-6 flex min-h-0 flex-1 flex-col">
      <div className="px-6 pb-3">
        <Toolbar>
          <SearchInput value={search} onChange={setSearch} placeholder="Search documents…" className="w-[240px]" />
          <FilterSelect label="Type" options={options(DOCUMENT_KIND).filter((o) => o.value !== "master_cv")} value={url.getList("kind")} onChange={(v) => url.set({ kind: v })} />
          <ClearFilters show={["q", "kind", "application_id"].some((k) => url.get(k))} onClear={() => { setSearch(""); url.clear(); }} />
          {list.data && <span className={cn("ml-auto tnum text-xs text-fg-3")}>{formatNumber(list.data.total)} documents</span>}
        </Toolbar>
      </div>
      <div className="min-h-0 flex-1 overflow-auto border-t border-line bg-surface">
        {list.error && !list.data ? (
          <ErrorState error={list.error} what="documents" onRetry={() => list.refetch()} />
        ) : (
          <DataTable
            columns={columns}
            rows={list.data?.items}
            rowKey={(d) => d.id}
            loading={list.isLoading}
            fetching={list.isFetching && !list.isLoading}
            onRowClick={(d) => navigate(`/documents/${d.id}`)}
            empty={
              <EmptyState
                icon={<FileText />}
                title="No generated documents yet"
                description="Tailored CVs and cover letters are generated when an application is prepared. Each one is QA-checked against your profile before it reaches you."
              />
            }
          />
        )}
      </div>
      {list.data && list.data.total > 0 && <Pagination page={page} pageSize={list.data.page_size} total={list.data.total} onPage={(n) => url.set({ page: n })} noun="documents" />}
    </div>
  );
}
