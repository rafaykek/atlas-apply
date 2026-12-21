/**
 * Review building blocks shared by the Approval Center, application detail, documents and contacts:
 * prepared answers (editable, provenance, "needs your input"), PDF preview, QA report, readiness,
 * outreach editor, human-request cards, correspondence and timelines.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  ArrowDownLeft,
  ArrowUpRight,
  Check,
  CircleAlert,
  CircleCheck,
  CircleX,
  Download,
  ExternalLink,
  FileText,
  Info,
  Lock,
  Pencil,
  TriangleAlert,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router";
import {
  Badge,
  Button,
  Callout,
  Checkbox,
  Dialog,
  EmptyState,
  Field,
  ExternalA,
  Input,
  RelativeTime,
  Select,
  StatusPill,
  Switch,
  Textarea,
  Tooltip,
} from "@/components/ui";
import { ContactStatusLabel, OutreachStatusPill, QAStatusPill } from "@/components/domain/labels";
import { api } from "@/lib/api";
import { cn } from "@/lib/cn";
import {
  CHANNEL,
  CORRESPONDENCE_CLASS,
  DOCUMENT_KIND,
  HUMAN_REQUEST_KIND,
  OUTREACH_KIND,
  meta,
} from "@/lib/enums";
import { formatDateTime, formatPercent, hostname } from "@/lib/format";
import { qk } from "@/lib/queryKeys";
import type {
  Correspondence,
  DocumentSummary,
  HumanRequest,
  OutreachDetail,
  PreparedAnswer,
  QAReport,
  Readiness,
  TimelineItem,
} from "@/lib/types";

// ---------------------------------------------------------------------------------------------
// Prepared answers
// ---------------------------------------------------------------------------------------------

const ANSWER_SOURCE: Record<string, string> = {
  profile: "From your profile",
  answer_bank: "Answer bank",
  llm: "Drafted by Claude",
  document: "From document",
  user: "Your answer",
  default: "Default",
};

export function answerText(a: PreparedAnswer["answer"]): string {
  if (a === null || a === undefined) return "";
  return Array.isArray(a) ? a.join(", ") : a;
}

export type AnswerUpdate = { id: string; answer: string | string[] };

function AnswerInput({
  q,
  value,
  onChange,
  autoFocus,
}: {
  q: PreparedAnswer;
  value: string | string[];
  onChange: (v: string | string[]) => void;
  autoFocus?: boolean;
}) {
  const multi = q.type === "multiselect" || (q.type === "checkbox" && q.options.length > 1);
  if (multi && q.options.length > 0) {
    const arr = Array.isArray(value) ? value : value ? [value] : [];
    return (
      <div className="space-y-1.5">
        {q.options.map((o) => (
          <label key={o} className="flex cursor-pointer items-center gap-2 text-sm text-fg">
            <Checkbox
              checked={arr.includes(o)}
              onCheckedChange={(c) => onChange(c ? [...arr, o] : arr.filter((x) => x !== o))}
            />
            {o}
          </label>
        ))}
      </div>
    );
  }
  if (q.options.length > 0) {
    if (q.options.length <= 4) {
      return (
        <div className="flex flex-wrap gap-1.5">
          {q.options.map((o) => {
            const active = value === o;
            return (
              <button
                key={o}
                type="button"
                onClick={() => onChange(o)}
                className={cn(
                  "h-7 rounded-md border px-2.5 text-sm transition-colors",
                  active ? "border-accent bg-accent-soft text-fg" : "border-line-strong bg-surface text-fg-2 hover:bg-surface-2 hover:text-fg",
                )}
              >
                {o}
              </button>
            );
          })}
        </div>
      );
    }
    return (
      <Select
        value={typeof value === "string" ? value : ""}
        onValueChange={onChange}
        options={q.options.map((o) => ({ value: o, label: o }))}
        placeholder="Choose an option"
      />
    );
  }
  const str = typeof value === "string" ? value : value.join(", ");
  if (q.type === "textarea" || str.length > 90) {
    return <Textarea autoFocus={autoFocus} value={str} onChange={(e) => onChange(e.target.value)} rows={4} />;
  }
  return (
    <Input
      autoFocus={autoFocus}
      value={str}
      type={q.type === "email" || q.type === "url" || q.type === "number" || q.type === "date" || q.type === "tel" ? q.type : "text"}
      onChange={(e) => onChange(e.target.value)}
    />
  );
}

export function AnswerRow({
  q,
  onSave,
  readOnly,
  startEditing,
  compact,
}: {
  q: PreparedAnswer;
  onSave?: (u: AnswerUpdate) => Promise<unknown>;
  readOnly?: boolean;
  startEditing?: boolean;
  compact?: boolean;
}) {
  const [editing, setEditing] = useState(Boolean(startEditing));
  const [draft, setDraft] = useState<string | string[]>(q.answer ?? (q.type === "multiselect" ? [] : ""));
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    if (startEditing) setEditing(true);
  }, [startEditing]);
  useEffect(() => {
    if (!editing) setDraft(q.answer ?? (q.type === "multiselect" ? [] : ""));
  }, [q.answer, q.type, editing]);

  const needs = q.needs_user_input;
  const empty = Array.isArray(draft) ? draft.length === 0 : draft.trim() === "";
  const save = async () => {
    if (!onSave || empty) return;
    setSaving(true);
    try {
      await onSave({ id: q.id, answer: draft });
      setEditing(false);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      className={cn(
        "group relative rounded-md px-3 py-2.5",
        needs ? "bg-warn-soft shadow-[inset_2px_0_0_var(--warn)]" : "hover:bg-surface-2/60",
      )}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-sm font-medium text-fg">
              {q.label}
              {q.required && <span className="ml-0.5 text-fg-3" aria-label="required">*</span>}
            </span>
            {q.sensitive && (
              <Tooltip content="Sensitive: legal, eligibility, salary or EEO. Never inferred — taken from your defaults or asked.">
                <Lock className="size-3 text-fg-3" />
              </Tooltip>
            )}
            {needs && <StatusPill tone="warn" soft label="Needs your input" />}
          </div>
          {q.description && !compact && <p className="mt-0.5 text-xs text-fg-3">{q.description}</p>}
        </div>
        {!readOnly && onSave && !editing && (
          <Button
            size="xs"
            variant={needs ? "secondary" : "ghost"}
            leading={<Pencil />}
            onClick={() => setEditing(true)}
            className={cn(!needs && "opacity-0 group-hover:opacity-100 focus-visible:opacity-100")}
          >
            {needs ? "Answer" : "Edit"}
          </Button>
        )}
      </div>

      {editing ? (
        <form
          className="mt-2 space-y-2"
          onSubmit={(e) => {
            e.preventDefault();
            void save();
          }}
        >
          <AnswerInput q={q} value={draft} onChange={setDraft} autoFocus />
          {q.note && <p className="text-xs text-fg-3">{q.note}</p>}
          <div className="flex items-center gap-2">
            <Button size="sm" variant="primary" type="submit" loading={saving} disabled={empty}>
              Save answer
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>
              Cancel
            </Button>
          </div>
        </form>
      ) : (
        <>
          <div className={cn("mt-1 text-sm whitespace-pre-wrap", q.answer ? "text-fg-2" : "text-fg-4 italic")}>
            {answerText(q.answer) || (needs ? "Atlas Apply won't guess this one." : "No answer")}
          </div>
          {needs && q.note && <p className="mt-1 text-xs text-warn-text">{q.note}</p>}
          {(q.answer_source || q.provenance) && (
            <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-2xs text-fg-3">
              {q.answer_source && <span>{ANSWER_SOURCE[q.answer_source] ?? q.answer_source}</span>}
              {q.provenance && <span className="font-mono text-[10.5px] text-fg-4">{q.provenance}</span>}
              {q.confidence !== null && q.confidence !== undefined && q.answer_source === "llm" && (
                <span className="tnum">confidence {formatPercent(q.confidence)}</span>
              )}
              {!needs && q.note && (
                <Tooltip content={q.note}>
                  <Info className="size-3" />
                </Tooltip>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}

export function AnswersList({
  answers,
  onSave,
  readOnly,
  editFirstUnresolved,
  emptyText = "This application form has no questions beyond your CV.",
}: {
  answers: PreparedAnswer[];
  onSave?: (u: AnswerUpdate) => Promise<unknown>;
  readOnly?: boolean;
  editFirstUnresolved?: number;
  emptyText?: string;
}) {
  const sorted = useMemo(
    () => [...answers].sort((a, b) => Number(b.needs_user_input) - Number(a.needs_user_input)),
    [answers],
  );
  if (answers.length === 0) return <p className="py-6 text-center text-sm text-fg-3">{emptyText}</p>;
  const firstUnresolved = sorted.find((a) => a.needs_user_input)?.id;
  return (
    <div className="space-y-1">
      {sorted.map((q) => (
        <AnswerRow
          key={`${q.id}-${editFirstUnresolved ?? 0}`}
          q={q}
          onSave={onSave}
          readOnly={readOnly}
          startEditing={!!editFirstUnresolved && q.id === firstUnresolved}
        />
      ))}
    </div>
  );
}

// ---------------------------------------------------------------------------------------------
// Documents
// ---------------------------------------------------------------------------------------------

export function DocumentLinks({ doc, className }: { doc: DocumentSummary; className?: string }) {
  const formats = (["pdf", "docx", "md"] as const).filter((f) => doc.files?.[f]);
  if (formats.length === 0) return null;
  return (
    <div className={cn("flex items-center gap-1", className)}>
      {formats.map((f) => (
        <Button key={f} asChild size="xs" variant="ghost">
          <a href={doc.files[f] ?? api.documents.fileUrl(doc.id, f)} download>
            <Download />
            {f.toUpperCase()}
          </a>
        </Button>
      ))}
    </div>
  );
}

/** Inline PDF preview. The API must allow same-origin framing for inline=1. */
export function PdfPreview({
  doc,
  className,
  height = "100%",
}: {
  doc: DocumentSummary | null | undefined;
  className?: string;
  height?: number | string;
}) {
  if (!doc) {
    return (
      <EmptyState
        compact
        icon={<FileText />}
        title="No document yet"
        description="The CV optimizer generates this when the application is prepared."
        className={className}
      />
    );
  }
  const hasPdf = Boolean(doc.files?.pdf);
  const src = api.documents.fileUrl(doc.id, "pdf", true);
  return (
    <div className={cn("flex min-h-0 flex-col overflow-hidden rounded-lg border border-line bg-surface-2", className)} style={{ height }}>
      <div className="flex h-9 shrink-0 items-center justify-between gap-2 border-b border-line bg-surface px-3">
        <div className="flex min-w-0 items-center gap-2 text-xs">
          <FileText className="size-3.5 shrink-0 text-fg-3" />
          <span className="truncate font-medium text-fg">{doc.title}</span>
          <span className="shrink-0 text-fg-3">
            {meta(DOCUMENT_KIND, doc.kind).label} · v{doc.version}
          </span>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {hasPdf && (
            <Tooltip content="Open in a new tab">
              <Button asChild size="xs" variant="ghost" icon aria-label="Open PDF in new tab">
                <a href={src} target="_blank" rel="noreferrer">
                  <ExternalLink />
                </a>
              </Button>
            </Tooltip>
          )}
          <DocumentLinks doc={doc} />
        </div>
      </div>
      {hasPdf ? (
        <iframe key={doc.id} src={src} title={doc.title} className="min-h-0 w-full flex-1 bg-white" />
      ) : (
        <EmptyState compact icon={<FileText />} title="PDF not rendered yet" description="The document exists but its PDF hasn't been rendered. Download another format or check back shortly." />
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------------------------
// QA + readiness
// ---------------------------------------------------------------------------------------------

export function QAReportView({ report, status, compact }: { report: QAReport | null | undefined; status?: string; compact?: boolean }) {
  const issues = report?.issues ?? [];
  const st = status ?? report?.status;
  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        {st ? <QAStatusPill status={st} /> : <span className="text-xs text-fg-3">Not checked yet</span>}
        {report?.checked_at && <RelativeTime iso={report.checked_at} className="text-xs text-fg-3" prefix="Checked " />}
      </div>
      {issues.length === 0 ? (
        !compact && st && <p className="text-sm text-fg-3">No issues found.</p>
      ) : (
        <ul className="space-y-1.5">
          {issues.map((i, idx) => (
            <li key={idx} className="flex items-start gap-2 text-sm">
              {i.severity === "error" ? (
                <CircleX className="mt-0.5 size-3.5 shrink-0 text-crit-text" />
              ) : i.severity === "warning" ? (
                <TriangleAlert className="mt-0.5 size-3.5 shrink-0 text-warn-text" />
              ) : (
                <Info className="mt-0.5 size-3.5 shrink-0 text-fg-3" />
              )}
              <span className="min-w-0 text-fg-2">
                {i.message}
                {i.location && <span className="ml-1 font-mono text-[10.5px] text-fg-4">{i.location}</span>}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function ReadinessList({ readiness }: { readiness: Readiness | null | undefined }) {
  const items = readiness?.items ?? [];
  if (items.length === 0) return <p className="text-sm text-fg-3">Readiness is computed once preparation finishes.</p>;
  return (
    <ul className="space-y-1.5">
      {items.map((i) => (
        <li key={i.key} className="flex items-start gap-2 text-sm">
          {i.ok ? (
            <CircleCheck className="mt-0.5 size-3.5 shrink-0 text-good-text" />
          ) : (
            <CircleAlert className="mt-0.5 size-3.5 shrink-0 text-warn-text" />
          )}
          <span className="min-w-0">
            <span className={i.ok ? "text-fg-2" : "text-fg"}>{i.label}</span>
            {i.detail && <span className="block text-xs text-fg-3">{i.detail}</span>}
          </span>
        </li>
      ))}
    </ul>
  );
}

// ---------------------------------------------------------------------------------------------
// Outreach
// ---------------------------------------------------------------------------------------------

export function useOutreachActions(onDone?: () => void) {
  const qc = useQueryClient();
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: qk.approvals });
    void qc.invalidateQueries({ queryKey: qk.outreach });
    void qc.invalidateQueries({ queryKey: qk.contacts });
    onDone?.();
  };
  const approve = useMutation({ mutationFn: (id: number) => api.outreach.approve(id), onSuccess: refresh, meta: { successMessage: "Message approved" } });
  const reject = useMutation({ mutationFn: (id: number) => api.outreach.reject(id), onSuccess: refresh, meta: { successMessage: "Message rejected" } });
  const markSent = useMutation({ mutationFn: (id: number) => api.outreach.markSent(id), onSuccess: refresh, meta: { successMessage: "Recorded as sent" } });
  const save = useMutation({
    mutationFn: (v: { id: number; subject?: string; body?: string; to_address?: string }) =>
      api.outreach.update(v.id, { subject: v.subject, body: v.body, to_address: v.to_address }),
    onSuccess: (data) => {
      qc.setQueryData(qk.outreachItem(data.id), data);
      void qc.invalidateQueries({ queryKey: qk.approvals });
    },
    meta: { successMessage: "Draft saved" },
  });
  return { approve, reject, markSent, save };
}

export function OutreachEditor({
  item,
  editSignal,
  onDone,
}: {
  item: OutreachDetail;
  /** Increment to focus the editor (keyboard "e"). */
  editSignal?: number;
  onDone?: () => void;
}) {
  const editable = item.status === "needs_review";
  const [subject, setSubject] = useState(item.subject ?? "");
  const [body, setBody] = useState(item.body ?? "");
  const [to, setTo] = useState(item.to_address ?? "");
  const bodyRef = useRef<HTMLTextAreaElement>(null);
  const actions = useOutreachActions(onDone);
  useEffect(() => {
    setSubject(item.subject ?? "");
    setBody(item.body ?? "");
    setTo(item.to_address ?? "");
  }, [item.id, item.subject, item.body, item.to_address]);
  useEffect(() => {
    if (editSignal) bodyRef.current?.focus();
  }, [editSignal]);

  const dirty = subject !== (item.subject ?? "") || body !== (item.body ?? "") || to !== (item.to_address ?? "");
  const contactStatus = item.contact_status ?? item.contact?.contact_status ?? null;
  const isEmail = item.channel === "email";
  const autoSend = isEmail && contactStatus === "verified_email";

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center gap-1.5">
        <Badge>{meta(CHANNEL, item.channel).label}</Badge>
        <Badge>{meta(OUTREACH_KIND, item.kind).label}</Badge>
        {item.strategy && <Badge>{item.strategy.replace(/_/g, " ")} angle</Badge>}
        <OutreachStatusPill status={item.status} />
        {contactStatus && <ContactStatusLabel status={contactStatus} />}
      </div>

      {contactStatus === "inferred_email" && (
        <Callout tone="warn" icon={<TriangleAlert />} title="Unverified address">
          This email was inferred from a naming pattern and has not been verified. Atlas Apply never sends to inferred addresses —
          approving marks the message ready for you to send manually.
        </Callout>
      )}
      {!isEmail && (
        <Callout tone="neutral" icon={<Info />}>
          {meta(CHANNEL, item.channel).label} messages are drafted only. After approval, send it yourself and click “Mark as sent”.
        </Callout>
      )}

      <div className="space-y-3">
        {isEmail && (
          <div className="grid grid-cols-[64px_1fr] items-center gap-2">
            <span className="text-xs text-fg-3">To</span>
            <Input value={to} onChange={(e) => setTo(e.target.value)} disabled={!editable} inputSize="sm" />
          </div>
        )}
        {(isEmail || item.subject) && (
          <div className="grid grid-cols-[64px_1fr] items-center gap-2">
            <span className="text-xs text-fg-3">Subject</span>
            <Input value={subject} onChange={(e) => setSubject(e.target.value)} disabled={!editable} inputSize="sm" />
          </div>
        )}
        <Textarea
          ref={bodyRef}
          value={body}
          onChange={(e) => setBody(e.target.value)}
          disabled={!editable}
          rows={12}
          className="font-[inherit] leading-[21px]"
          aria-label="Message body"
        />
        <div className="flex items-center justify-between text-xs text-fg-3">
          <span className="tnum">{body.trim().split(/\s+/).filter(Boolean).length} words</span>
          {editable && dirty && (
            <div className="flex gap-2">
              <Button size="xs" variant="ghost" onClick={() => { setSubject(item.subject ?? ""); setBody(item.body ?? ""); setTo(item.to_address ?? ""); }}>
                Discard
              </Button>
              <Button size="xs" loading={actions.save.isPending} onClick={() => actions.save.mutate({ id: item.id, subject, body, to_address: to || undefined })}>
                Save draft
              </Button>
            </div>
          )}
        </div>
      </div>

      {item.personalization_evidence.length > 0 && (
        <div>
          <p className="mb-2 text-xs font-semibold text-fg-2">Why each personal detail is there</p>
          <ul className="space-y-2">
            {item.personalization_evidence.map((ev, i) => (
              <li key={i} className="rounded-md border border-line px-3 py-2 text-sm">
                <p className="text-fg">{ev.claim}</p>
                {ev.quote && <p className="mt-1 text-xs text-fg-3">“{ev.quote}”</p>}
                {ev.source_url && <ExternalA href={ev.source_url} className="mt-1 text-xs" />}
              </li>
            ))}
          </ul>
        </div>
      )}

      <div>
        <p className="mb-2 text-xs font-semibold text-fg-2">Quality check</p>
        <QAReportView report={item.qa_report} status={item.qa_status} compact />
      </div>

      {item.error && <Callout tone="crit" icon={<CircleX />} title="Last send failed">{item.error}</Callout>}

      <div className="flex flex-wrap items-center gap-2 border-t border-line pt-4">
        {item.status === "needs_review" && (
          <>
            <Button
              variant="primary"
              leading={<Check />}
              loading={actions.approve.isPending}
              disabled={dirty}
              title={dirty ? "Save your edits first" : undefined}
              onClick={() => actions.approve.mutate(item.id)}
            >
              {autoSend ? "Approve & send" : "Approve"}
            </Button>
            <Button variant="danger" loading={actions.reject.isPending} onClick={() => actions.reject.mutate(item.id)}>
              Reject
            </Button>
            <span className="text-xs text-fg-3">
              {autoSend
                ? "Sends from your mailbox within the recipient's business hours."
                : "Approval marks it ready — you send it manually."}
            </span>
          </>
        )}
        {item.status === "approved" && !autoSend && (
          <Button leading={<Check />} loading={actions.markSent.isPending} onClick={() => actions.markSent.mutate(item.id)}>
            Mark as sent
          </Button>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------------------------
// Human requests
// ---------------------------------------------------------------------------------------------

export function HumanRequestCard({ req }: { req: HumanRequest }) {
  const qc = useQueryClient();
  const [answer, setAnswer] = useState("");
  const [remember, setRemember] = useState(true);
  const kind = meta(HUMAN_REQUEST_KIND, req.kind);
  const done = () => {
    void qc.invalidateQueries({ queryKey: qk.approvals });
    void qc.invalidateQueries({ queryKey: qk.applications });
    void qc.invalidateQueries({ queryKey: qk.profile });
    void qc.invalidateQueries({ queryKey: qk.overview });
  };
  const removeOptimistic = async () => {
    await qc.cancelQueries({ queryKey: qk.approvals });
    const prev = qc.getQueryData(qk.approvals);
    qc.setQueryData(qk.approvals, (old: unknown) => {
      const o = old as { human_requests: HumanRequest[]; counts: { human_requests: number } } | undefined;
      if (!o) return old;
      return {
        ...o,
        human_requests: o.human_requests.filter((h) => h.id !== req.id),
        counts: { ...o.counts, human_requests: Math.max(0, o.counts.human_requests - 1) },
      };
    });
    return { prev };
  };
  const submit = useMutation({
    mutationFn: (a: string) => api.humanRequests.answer(req.id, { answer: a, remember }),
    onMutate: removeOptimistic,
    onError: (_e, _v, ctx) => ctx?.prev && qc.setQueryData(qk.approvals, ctx.prev),
    onSettled: done,
    meta: { successMessage: remember ? "Answer saved and remembered" : "Answer saved" },
  });
  const dismiss = useMutation({
    mutationFn: () => api.humanRequests.dismiss(req.id),
    onMutate: removeOptimistic,
    onError: (_e, _v, ctx) => ctx?.prev && qc.setQueryData(qk.approvals, ctx.prev),
    onSettled: done,
  });
  const entityLink =
    req.entity_type === "application" && req.entity_id
      ? `/applications/${req.entity_id}`
      : req.entity_type === "job" && req.entity_id
        ? `/jobs/${req.entity_id}`
        : req.entity_type === "profile"
          ? "/settings/profile"
          : null;
  const verification = req.kind === "verification";

  return (
    <article className="rounded-lg border border-line bg-surface p-4">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2 text-xs text-fg-3">
            <StatusPill tone={kind.tone} label={kind.label} />
            <span>·</span>
            <RelativeTime iso={req.created_at} />
            {entityLink && (
              <>
                <span>·</span>
                <Link to={entityLink} className="text-accent-text hover:underline">
                  Open {req.entity_type}
                </Link>
              </>
            )}
          </div>
          <h3 className="mt-1.5 text-sm font-semibold text-fg">{req.title}</h3>
          {(() => {
            // Backends often repeat the title as the prompt's first line; show only what's new.
            const extra = req.prompt.startsWith(req.title) ? req.prompt.slice(req.title.length).trim() : req.prompt;
            return extra ? <p className="mt-1 text-sm whitespace-pre-wrap text-fg-2">{extra}</p> : null;
          })()}
        </div>
      </div>
      <form
        className="mt-3 space-y-3"
        onSubmit={(e) => {
          e.preventDefault();
          if (answer.trim()) submit.mutate(answer.trim());
        }}
      >
        {req.options.length > 0 && (
          <div className="flex flex-wrap gap-1.5">
            {req.options.map((o) => (
              <Button key={o} size="sm" variant="secondary" disabled={submit.isPending} onClick={() => submit.mutate(o)}>
                {o}
              </Button>
            ))}
          </div>
        )}
        {!verification && (
          <div className="flex items-start gap-2">
            <Input
              value={answer}
              onChange={(e) => setAnswer(e.target.value)}
              placeholder={req.options.length > 0 ? "Or type a different answer" : "Your answer"}
              className="flex-1"
            />
            <Button type="submit" variant="primary" disabled={!answer.trim()} loading={submit.isPending}>
              Save
            </Button>
          </div>
        )}
        <div className="flex flex-wrap items-center justify-between gap-2">
          {!verification ? (
            <label className="flex items-center gap-2 text-xs text-fg-2">
              <Switch checked={remember} onCheckedChange={setRemember} aria-label="Remember for future applications" />
              Remember for future applications
            </label>
          ) : (
            <span className="text-xs text-fg-3">Complete the step on the portal, then mark it done.</span>
          )}
          <div className="flex gap-1.5">
            {verification && (
              <Button size="sm" variant="primary" loading={submit.isPending} onClick={() => submit.mutate("done")}>
                I've done it
              </Button>
            )}
            <Button size="sm" variant="ghost" loading={dismiss.isPending} onClick={() => dismiss.mutate()}>
              Dismiss
            </Button>
          </div>
        </div>
      </form>
    </article>
  );
}

// ---------------------------------------------------------------------------------------------
// Correspondence + timeline
// ---------------------------------------------------------------------------------------------

export function CorrespondenceList({ items, empty }: { items: Correspondence[]; empty?: ReactNode }) {
  const [open, setOpen] = useState<number | null>(null);
  if (items.length === 0)
    return <>{empty ?? <p className="py-6 text-center text-sm text-fg-3">No correspondence yet. Replies appear here after inbox sync.</p>}</>;
  return (
    <ul className="divide-y divide-line rounded-lg border border-line">
      {items.map((c) => {
        const cls = meta(CORRESPONDENCE_CLASS, c.classification);
        const inbound = c.direction === "inbound";
        const expanded = open === c.id;
        return (
          <li key={c.id}>
            <button
              type="button"
              onClick={() => setOpen(expanded ? null : c.id)}
              className="flex w-full items-start gap-3 px-3.5 py-2.5 text-left hover:bg-surface-2/60"
              aria-expanded={expanded}
            >
              {inbound ? (
                <ArrowDownLeft className="mt-0.5 size-3.5 shrink-0 text-fg-3" aria-label="Received" />
              ) : (
                <ArrowUpRight className="mt-0.5 size-3.5 shrink-0 text-fg-3" aria-label="Sent" />
              )}
              <span className="min-w-0 flex-1">
                <span className="flex items-center gap-2">
                  <span className={cn("truncate text-sm", c.requires_attention ? "font-semibold text-fg" : "text-fg")}>
                    {c.subject || "(no subject)"}
                  </span>
                  <StatusPill tone={cls.tone} label={cls.label} />
                </span>
                <span className="mt-0.5 block truncate text-xs text-fg-3">
                  {inbound ? `From ${c.from_address ?? "unknown"}` : `To ${c.to_address ?? "unknown"}`}
                  {c.summary ? ` — ${c.summary}` : ""}
                </span>
              </span>
              <span className="shrink-0 text-xs text-fg-3" title={formatDateTime(c.occurred_at)}>
                <RelativeTime iso={c.occurred_at} />
              </span>
            </button>
            {expanded && (
              <div className="border-t border-line bg-surface-2/40 px-10 py-3 text-sm whitespace-pre-wrap text-fg-2">
                {c.body_text || "(empty body)"}
              </div>
            )}
          </li>
        );
      })}
    </ul>
  );
}

export function Timeline({ items }: { items: TimelineItem[] }) {
  if (items.length === 0) return <p className="text-sm text-fg-3">No events yet.</p>;
  const sorted = [...items].sort((a, b) => b.ts.localeCompare(a.ts));
  return (
    <ol className="relative space-y-4 pl-5 before:absolute before:top-1.5 before:bottom-1.5 before:left-[3px] before:w-px before:bg-line">
      {sorted.map((t, i) => (
        <li key={i} className="relative">
          <span className={cn("absolute top-1.5 -left-5 size-[7px] rounded-full ring-2 ring-surface", i === 0 ? "bg-accent" : "bg-fg-4")} />
          <div className="flex items-baseline justify-between gap-3">
            <span className="text-sm text-fg">{t.title}</span>
            <span className="shrink-0 text-xs text-fg-3">
              <RelativeTime iso={t.ts} />
            </span>
          </div>
          {t.detail && <p className="mt-0.5 text-xs text-fg-3">{t.detail}</p>}
        </li>
      ))}
    </ol>
  );
}

export function SourceLink({ url, title }: { url: string; title?: string | null }) {
  return (
    <a href={url} target="_blank" rel="noreferrer noopener" className="group flex items-center gap-2 rounded-md px-2 py-1.5 text-sm hover:bg-surface-2">
      <ExternalLink className="size-3.5 shrink-0 text-fg-3" />
      <span className="min-w-0 flex-1 truncate text-fg-2 group-hover:text-fg">{title || url}</span>
      <span className="shrink-0 text-xs text-fg-4">{hostname(url)}</span>
    </a>
  );
}

export function MarkSubmittedDialog({
  open,
  onOpenChange,
  onConfirm,
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  onConfirm: (note: string, url?: string) => Promise<void>;
}) {
  const [note, setNote] = useState("");
  const [link, setLink] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      size="sm"
      title="Record a manual submission"
      description="Atlas Apply marks it submitted with your note as evidence (user-attested) and starts follow-up tracking."
      footer={
        <>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            variant="primary"
            disabled={!note.trim()}
            loading={busy}
            onClick={async () => {
              setBusy(true);
              try {
                await onConfirm(note.trim(), link.trim() || undefined);
                setNote("");
                setLink("");
              } finally {
                setBusy(false);
              }
            }}
          >
            Mark submitted
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <Field label="What happened" hint="e.g. “Submitted via Workday on 7 Dec, confirmation email received.”">
          <Textarea value={note} onChange={(e) => setNote(e.target.value)} rows={3} autoFocus />
        </Field>
        <Field label="Confirmation URL (optional)">
          <Input value={link} onChange={(e) => setLink(e.target.value)} placeholder="https://" type="url" />
        </Field>
      </div>
    </Dialog>
  );
}
