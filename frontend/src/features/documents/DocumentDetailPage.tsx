import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Check, Pencil } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { QAStatusPill } from "@/components/domain/labels";
import {
  Badge,
  Button,
  ErrorState,
  RelativeTime,
  Skeleton,
  StatusPill,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  Textarea,
} from "@/components/ui";
import { api } from "@/lib/api";
import { cn } from "@/lib/cn";
import { DOCUMENT_KIND, DOCUMENT_STATUS, agentLabel, meta } from "@/lib/enums";
import { qk } from "@/lib/queryKeys";
import type { DocumentDetail } from "@/lib/types";
import { DocumentLinks, PdfPreview, QAReportView } from "@/features/shared/review";

export default function DocumentDetailPage() {
  const { id } = useParams();
  const did = Number(id);
  const qc = useQueryClient();
  const navigate = useNavigate();
  const { data: d, isLoading, error, refetch } = useQuery({ queryKey: qk.document(did), queryFn: () => api.documents.get(did), enabled: did > 0 });
  const versionsQuery = { application_id: d?.application_id ?? undefined, job_id: d?.application_id ? undefined : (d?.job_id ?? undefined), kind: d?.kind, page_size: 50 };
  const versions = useQuery({
    queryKey: qk.documentList(versionsQuery),
    queryFn: () => api.documents.list(versionsQuery),
    enabled: Boolean(d && (d.application_id || d.job_id)),
  });
  const update = useMutation({
    mutationFn: (body: { text?: string; status?: string }) => api.documents.update(did, body),
    onSuccess: (nd) => {
      void qc.invalidateQueries({ queryKey: qk.documents });
      if (nd.id !== did) navigate(`/documents/${nd.id}`);
      else qc.setQueryData(qk.document(did), nd);
    },
    meta: { successMessage: "Document updated" },
  });

  if (isLoading) {
    return (
      <div className="space-y-3 px-6 pt-6">
        <Skeleton className="h-6 w-1/3" />
        <Skeleton className="mt-6 h-[70vh] w-full" />
      </div>
    );
  }
  if (error || !d) return <ErrorState className="mt-10" error={error} what="this document" onRetry={() => refetch()} />;

  return (
    <div className="mx-auto max-w-[1400px] pb-10">
      <div className="px-6 pt-4">
        <Link to="/documents" className="inline-flex items-center gap-1 text-xs text-fg-3 hover:text-fg">
          <ArrowLeft className="size-3.5" /> Documents
        </Link>
        <div className="mt-2 flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0">
            <h1 className="text-xl font-semibold tracking-[-0.02em] text-fg">{d.title}</h1>
            <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1.5 text-xs text-fg-3">
              <Badge>{meta(DOCUMENT_KIND, d.kind).label}</Badge>
              <span className="tnum">Version {d.version}</span>
              <StatusPill tone={meta(DOCUMENT_STATUS, d.status).tone} label={meta(DOCUMENT_STATUS, d.status).label} />
              <QAStatusPill status={d.qa_status} />
              <span>
                {d.generated_by === "user" ? "Edited by you" : agentLabel(d.generated_by)}
                {d.model ? ` · ${d.model}` : ""} · <RelativeTime iso={d.created_at} />
              </span>
              {d.application_id && (
                <Link to={`/applications/${d.application_id}`} className="text-accent-text hover:underline">
                  Application #{d.application_id}
                </Link>
              )}
            </div>
          </div>
          <div className="flex items-center gap-2">
            <DocumentLinks doc={d} />
            {d.status === "draft" && (
              <Button size="sm" leading={<Check />} loading={update.isPending} onClick={() => update.mutate({ status: "approved" })}>
                Mark approved
              </Button>
            )}
          </div>
        </div>
      </div>
      <div className="mt-5 grid gap-6 px-6 xl:grid-cols-[minmax(0,1fr)_400px]">
        <PdfPreview doc={d} height="min(82vh, 1100px)" />
        <Tabs defaultValue="changes">
          <TabsList>
            <TabsTrigger value="changes" count={d.changes.length || undefined}>
              Changes
            </TabsTrigger>
            <TabsTrigger value="qa">QA report</TabsTrigger>
            <TabsTrigger value="versions" count={versions.data?.items.length || undefined}>
              Versions
            </TabsTrigger>
            <TabsTrigger value="text">Text</TabsTrigger>
          </TabsList>
          <TabsContent value="changes" className="pt-4">
            {d.changes.length === 0 ? (
              <p className="text-sm text-fg-3">No change log for this version.</p>
            ) : (
              <ol className="space-y-3.5">
                {d.changes.map((c, i) => (
                  <li key={i} className="border-l-2 border-line pl-3">
                    {(c.section || c.item_id) && (
                      <p className="text-2xs font-medium tracking-wide text-fg-3 uppercase">
                        {c.section}
                        {c.item_id && <span className="ml-1 font-mono normal-case">{c.item_id}</span>}
                      </p>
                    )}
                    <p className="text-sm text-fg">{c.change}</p>
                    <p className="mt-0.5 text-xs text-fg-3">Why: {c.reason}</p>
                  </li>
                ))}
              </ol>
            )}
          </TabsContent>
          <TabsContent value="qa" className="pt-4">
            <QAReportView report={d.qa_report} status={d.qa_status} />
          </TabsContent>
          <TabsContent value="versions" className="pt-4">
            {versions.isLoading ? (
              <Skeleton className="h-20 w-full" />
            ) : (
              <ul className="divide-y divide-line rounded-lg border border-line">
                {(versions.data?.items ?? [d])
                  .slice()
                  .sort((a, b) => b.version - a.version)
                  .map((v) => (
                    <li key={v.id}>
                      <Link to={`/documents/${v.id}`} className={cn("flex items-center justify-between gap-3 px-3 py-2 text-sm hover:bg-surface-2/60", v.id === d.id && "bg-surface-2")}>
                        <span className="flex items-center gap-2">
                          <span className="tnum font-medium text-fg">v{v.version}</span>
                          <StatusPill tone={meta(DOCUMENT_STATUS, v.status).tone} label={meta(DOCUMENT_STATUS, v.status).label} />
                        </span>
                        <span className="text-xs text-fg-3">
                          {v.generated_by === "user" ? "you" : agentLabel(v.generated_by)} · <RelativeTime iso={v.created_at} short />
                        </span>
                      </Link>
                    </li>
                  ))}
              </ul>
            )}
          </TabsContent>
          <TabsContent value="text" className="pt-4">
            <TextEditor d={d} saving={update.isPending} onSave={(text) => update.mutate({ text })} />
          </TabsContent>
        </Tabs>
      </div>
    </div>
  );
}

function TextEditor({ d, onSave, saving }: { d: DocumentDetail; onSave: (t: string) => void; saving: boolean }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(d.text);
  if (!editing) {
    return (
      <div className="space-y-3">
        <Button size="sm" leading={<Pencil />} onClick={() => setEditing(true)}>
          Edit text
        </Button>
        <pre className="max-h-[70vh] overflow-y-auto rounded-md border border-line bg-surface-2/50 p-3 font-sans text-sm leading-[21px] whitespace-pre-wrap text-fg-2">
          {d.text || "No text rendering."}
        </pre>
      </div>
    );
  }
  return (
    <div className="space-y-2">
      <p className="text-xs text-fg-3">Saving creates a new version; the original stays in the history. QA re-runs on the new version.</p>
      <Textarea value={text} onChange={(e) => setText(e.target.value)} rows={24} className="font-sans" />
      <div className="flex gap-2">
        <Button size="sm" variant="primary" loading={saving} disabled={text === d.text} onClick={() => onSave(text)}>
          Save as new version
        </Button>
        <Button size="sm" variant="ghost" onClick={() => { setText(d.text); setEditing(false); }}>
          Cancel
        </Button>
      </div>
    </div>
  );
}
