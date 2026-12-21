import { useQuery } from "@tanstack/react-query";
import {
  Check,
  CircleCheck,
  ExternalLink,
  Hand,
  Inbox,
  Mail,
  MessageCircleQuestion,
  Pause,
  RefreshCw,
  Send,
  TriangleAlert,
  X,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router";
import { useApprovals, useSettings, useSystemStatus } from "@/app/queries";
import {
  CategoryLabel,
  ContactStatusLabel,
  OutreachStatusPill,
  QAStatusPill,
  SponsorshipLabel,
} from "@/components/domain/labels";
import {
  Badge,
  Button,
  Callout,
  Checkbox,
  ClearFilters,
  ConfirmDialog,
  CountryList,
  Dialog,
  DimensionBar,
  Drawer,
  EmptyState,
  ErrorState,
  Field,
  FilterSelect,
  Kbd,
  Menu,
  MenuContent,
  MenuItem,
  MenuTrigger,
  Money,
  RelativeTime,
  ScoreBar,
  Skeleton,
  StatusPill,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  Textarea,
  ThresholdFilter,
  Toolbar,
  Tooltip,
  Count,
} from "@/components/ui";
import { useHotkeys } from "@/hooks/useHotkeys";
import { useUrlState } from "@/hooks/useUrlState";
import { api } from "@/lib/api";
import { cn } from "@/lib/cn";
import { CHANNEL, JOB_CATEGORY, meta } from "@/lib/enums";
import { countryName, pluralize } from "@/lib/format";
import { qk } from "@/lib/queryKeys";
import type { ApprovalApplication, OutreachDetail } from "@/lib/types";
import { useApplicationActions } from "@/features/applications/actions";
import { MarkSubmittedDialog } from "@/features/shared/review";
import {
  AnswersList,
  HumanRequestCard,
  OutreachEditor,
  PdfPreview,
  QAReportView,
  ReadinessList,
} from "@/features/shared/review";

type Segment = "applications" | "outreach" | "questions" | "action";

export default function ApprovalsPage() {
  const url = useUrlState();
  const segment = (url.get("tab") || "applications") as Segment;
  const { data, isLoading, error, refetch, isFetching } = useApprovals();
  const counts = data?.counts;

  const segments: { value: Segment; label: string; icon: React.ReactNode; count?: number }[] = [
    { value: "applications", label: "Applications", icon: <Send />, count: counts?.applications },
    { value: "outreach", label: "Outreach", icon: <Mail />, count: counts?.outreach },
    { value: "questions", label: "Questions for you", icon: <MessageCircleQuestion />, count: counts?.human_requests },
    { value: "action", label: "Needs your action", icon: <Hand />, count: counts?.needs_human },
  ];

  return (
    <div className="flex h-full flex-col">
      <div className="border-b border-line px-6 pt-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="text-lg font-semibold tracking-[-0.015em] text-fg">Approval Center</h1>
            <p className="mt-0.5 text-sm text-fg-3">
              Nothing is submitted or sent without your approval. Review what the agents prepared, answer what they couldn't, approve in bulk.
            </p>
          </div>
          <Button size="sm" variant="ghost" leading={<RefreshCw className={cn(isFetching && "animate-spin")} />} onClick={() => refetch()}>
            Refresh
          </Button>
        </div>
        <div role="tablist" className="scrollbar-none mt-4 flex gap-5 overflow-x-auto">
          {segments.map((s) => {
            const active = s.value === segment;
            return (
              <button
                key={s.value}
                role="tab"
                aria-selected={active}
                onClick={() => url.set({ tab: s.value === "applications" ? null : s.value, id: null })}
                className={cn(
                  "-mb-px inline-flex h-9 shrink-0 items-center gap-2 border-b-2 text-sm font-medium transition-colors [&_svg]:size-3.5",
                  active ? "border-fg text-fg" : "border-transparent text-fg-3 hover:text-fg",
                )}
              >
                {s.icon}
                {s.label}
                {s.count !== undefined && (
                  <Count value={s.count} tone={s.count > 0 && (s.value === "questions" || s.value === "action") ? "accent" : "neutral"} />
                )}
              </button>
            );
          })}
        </div>
      </div>

      <div className="min-h-0 flex-1">
        {error ? (
          <ErrorState error={error} what="the approval queue" onRetry={() => refetch()} />
        ) : segment === "applications" ? (
          <ApplicationsSegment items={data?.applications.filter((a) => a.status === "needs_review")} loading={isLoading} />
        ) : segment === "outreach" ? (
          <OutreachSegment items={data?.outreach} loading={isLoading} />
        ) : segment === "questions" ? (
          <QuestionsSegment loading={isLoading} items={data?.human_requests} />
        ) : (
          <NeedsActionSegment items={data?.applications.filter((a) => a.status === "needs_human")} loading={isLoading} />
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------------------------
// Applications
// ---------------------------------------------------------------------------------------------

function useIsWide() {
  const [wide, setWide] = useState(() => window.matchMedia("(min-width: 1024px)").matches);
  useEffect(() => {
    const mq = window.matchMedia("(min-width: 1024px)");
    const on = () => setWide(mq.matches);
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, []);
  return wide;
}

function ApplicationsSegment({ items, loading }: { items: ApprovalApplication[] | undefined; loading: boolean }) {
  const url = useUrlState();
  const wide = useIsWide();
  const actions = useApplicationActions();
  const settings = useSettings();
  const system = useSystemStatus();
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [confirm, setConfirm] = useState<null | { ids: number[] }>(null);
  const [rejecting, setRejecting] = useState<null | { ids: number[] }>(null);
  const [tab, setTab] = useState("summary");
  const [editSignal, setEditSignal] = useState(0);

  const cat = url.getList("cat");
  const country = url.getList("country");
  const minScore = url.get("min");

  const filtered = useMemo(() => {
    const list = (items ?? []).filter(
      (a) =>
        (cat.length === 0 || cat.includes(a.category)) &&
        (country.length === 0 || a.job.countries.some((c) => country.includes(c))) &&
        (!minScore || (a.priority_score ?? 0) >= Number(minScore)),
    );
    return list.sort((a, b) => (b.priority_score ?? 0) - (a.priority_score ?? 0));
  }, [items, cat, country, minScore]);

  const activeId = Number(url.get("id")) || (wide ? filtered[0]?.id : undefined);
  const active = filtered.find((a) => a.id === activeId) ?? (wide ? filtered[0] : undefined);

  // Drop selections that left the queue.
  useEffect(() => {
    if (!items) return;
    const ids = new Set(items.map((a) => a.id));
    setSelected((s) => {
      const next = new Set([...s].filter((id) => ids.has(id)));
      return next.size === s.size ? s : next;
    });
  }, [items]);

  const setActive = (id: number | null) => url.set({ id }, { replace: true });
  const move = (delta: number) => {
    if (filtered.length === 0) return;
    const idx = Math.max(0, filtered.findIndex((a) => a.id === active?.id));
    const next = filtered[Math.min(filtered.length - 1, Math.max(0, idx + delta))];
    if (next) {
      setActive(next.id);
      document.getElementById(`appr-${next.id}`)?.scrollIntoView({ block: "nearest" });
    }
  };
  const toggle = (id: number) =>
    setSelected((s) => {
      const n = new Set(s);
      if (n.has(id)) n.delete(id);
      else n.add(id);
      return n;
    });

  const selectedItems = filtered.filter((a) => selected.has(a.id));
  const ready = selectedItems.filter((a) => a.unresolved_count === 0);
  const blocked = selectedItems.filter((a) => a.unresolved_count > 0);
  const dialogOpen = Boolean(confirm || rejecting);

  useHotkeys(
    {
      j: () => move(1),
      k: () => move(-1),
      x: () => active && toggle(active.id),
      a: () => {
        if (selected.size > 0 && ready.length > 0) setConfirm({ ids: ready.map((r) => r.id) });
        else if (active && active.unresolved_count === 0) setConfirm({ ids: [active.id] });
      },
      e: () => {
        setTab("answers");
        setEditSignal((n) => n + 1);
      },
    },
    { enabled: !dialogOpen },
  );

  const categoryOptions = useMemo(() => {
    const m = new Map<string, number>();
    (items ?? []).forEach((a) => m.set(a.category, (m.get(a.category) ?? 0) + 1));
    return [...m.entries()].map(([value, count]) => ({ value, label: meta(JOB_CATEGORY, value).label, count }));
  }, [items]);
  const countryOptions = useMemo(() => {
    const m = new Map<string, number>();
    (items ?? []).forEach((a) => a.job.countries.forEach((c) => m.set(c, (m.get(c) ?? 0) + 1)));
    return [...m.entries()]
      .sort((a, b) => b[1] - a[1])
      .map(([value, count]) => ({ value, label: `${countryName(value)}`, text: countryName(value), count }));
  }, [items]);

  if (loading) return <SplitSkeleton />;
  if ((items ?? []).length === 0) {
    return (
      <EmptyState
        className="mt-6"
        icon={<CircleCheck />}
        title="No applications waiting for approval"
        description="When an opportunity scores above your auto-prepare threshold, Atlas Apply tailors your CV, drafts the cover letter and answers the form, runs QA, then queues it here. New drafts usually appear within an hour of discovery runs."
        action={
          <Button asChild size="sm">
            <Link to="/jobs?sort=priority">Browse top opportunities</Link>
          </Button>
        }
      />
    );
  }

  const list = (
    <div className="flex h-full min-h-0 flex-col">
      <div className="border-b border-line px-4 py-2.5">
        <Toolbar>
          <FilterSelect label="Category" options={categoryOptions} value={cat} onChange={(v) => url.set({ cat: v })} />
          <FilterSelect label="Country" options={countryOptions} value={country} onChange={(v) => url.set({ country: v })} />
          <ThresholdFilter label="Priority" value={minScore} onChange={(v) => url.set({ min: v })} presets={[80, 70, 60]} format={(n) => String(n)} />
          <ClearFilters show={cat.length + country.length > 0 || !!minScore} onClear={() => url.clear(["id"])} />
        </Toolbar>
      </div>
      <div className="flex h-9 shrink-0 items-center gap-3 border-b border-line px-4 text-xs text-fg-3">
        <Checkbox
          aria-label="Select all"
          checked={selectedItems.length > 0 && selectedItems.length === filtered.length ? true : selectedItems.length > 0 ? "indeterminate" : false}
          onCheckedChange={(c) => setSelected(c ? new Set(filtered.map((a) => a.id)) : new Set())}
        />
        <span className="tnum">
          {selectedItems.length > 0 ? `${selectedItems.length} selected` : pluralize(filtered.length, "application")}
        </span>
        <span className="ml-auto hidden items-center gap-1 xl:flex">
          <Kbd>J</Kbd>
          <Kbd>K</Kbd> move <Kbd>X</Kbd> select <Kbd>A</Kbd> approve
        </span>
      </div>
      <ul className="min-h-0 flex-1 overflow-y-auto" role="listbox" aria-label="Applications awaiting approval">
        {filtered.length === 0 && <li className="px-4 py-10 text-center text-sm text-fg-3">No applications match these filters.</li>}
        {filtered.map((a) => (
          <ApprovalRow
            key={a.id}
            a={a}
            active={a.id === active?.id}
            checked={selected.has(a.id)}
            onToggle={() => toggle(a.id)}
            onOpen={() => {
              setActive(a.id);
              setTab("summary");
            }}
          />
        ))}
      </ul>
      {selectedItems.length > 0 && (
        <div className="shrink-0 border-t border-line bg-surface px-4 py-3 shadow-[0_-8px_16px_-12px_rgba(0,0,0,0.15)]">
          <div className="flex flex-wrap items-center gap-2">
            <Tooltip content={ready.length === 0 ? "Every selected application has unanswered questions. Answer them first." : undefined}>
              <span>
                <Button variant="primary" leading={<Check />} disabled={ready.length === 0} onClick={() => setConfirm({ ids: ready.map((r) => r.id) })}>
                  Approve & Apply to Selected ({ready.length})
                </Button>
              </span>
            </Tooltip>
            <Button variant="danger" onClick={() => setRejecting({ ids: selectedItems.map((s) => s.id) })}>
              Reject
            </Button>
            <Button
              leading={<Pause />}
              loading={actions.bulk.isPending && actions.bulk.variables?.action === "pause"}
              onClick={() => actions.bulk.mutate({ application_ids: selectedItems.map((s) => s.id), action: "pause" }, { onSuccess: () => setSelected(new Set()) })}
            >
              Pause
            </Button>
            <Button variant="ghost" size="sm" icon aria-label="Clear selection" onClick={() => setSelected(new Set())}>
              <X />
            </Button>
          </div>
          {blocked.length > 0 && (
            <p className="mt-2 flex items-start gap-1.5 text-xs text-warn-text">
              <TriangleAlert className="mt-0.5 size-3 shrink-0" />
              {pluralize(blocked.length, "selected application")} {blocked.length === 1 ? "has" : "have"} unanswered questions and will be skipped. Answer them in the preview to include {blocked.length === 1 ? "it" : "them"}.
            </p>
          )}
        </div>
      )}
    </div>
  );

  const preview = active ? (
    <ApplicationPreview
      key={active.id}
      a={active}
      tab={tab}
      onTab={setTab}
      editSignal={editSignal}
      onApprove={() => setConfirm({ ids: [active.id] })}
      onReject={() => setRejecting({ ids: [active.id] })}
    />
  ) : null;

  const confirmItems = (items ?? []).filter((a) => confirm?.ids.includes(a.id));
  const mode = settings.data?.automation.submission_mode;
  const cap = settings.data?.automation.max_submissions_per_day;

  return (
    <>
      {wide ? (
        <div className="flex h-full min-h-0">
          <div className="w-[420px] shrink-0 border-r border-line xl:w-[480px]">{list}</div>
          <div className="min-w-0 flex-1 overflow-y-auto">{preview}</div>
        </div>
      ) : (
        <>
          {list}
          <Drawer open={Boolean(url.get("id")) && !!active} onOpenChange={(o) => !o && setActive(null)} title={active ? `${active.job_title}` : ""} subtitle={active?.company_name} width={760}>
            {preview}
          </Drawer>
        </>
      )}

      <ConfirmDialog
        open={Boolean(confirm)}
        onOpenChange={(o) => !o && setConfirm(null)}
        title={confirmItems.length === 1 ? "Approve and apply?" : `Approve and apply to ${confirmItems.length} roles?`}
        confirmLabel={confirmItems.length === 1 ? "Approve & apply" : `Approve & apply (${confirmItems.length})`}
        onConfirm={async () => {
          const ids = confirm?.ids ?? [];
          if (ids.length === 1) await actions.approve.mutateAsync(ids[0]!).catch(() => undefined);
          else await actions.bulk.mutateAsync({ application_ids: ids, action: "approve" }).catch(() => undefined);
          setSelected(new Set());
          setConfirm(null);
        }}
      >
        <div className="space-y-3 text-sm text-fg-2">
          <p>
            {confirmItems.length === 1 ? "This application" : `${confirmItems.length} applications`} will be submitted by the application agent
            {mode === "assisted" ? " in assisted mode: it fills each form and stops before the final submit, so you click submit yourself." : "."}{" "}
            Each is re-checked (still open, documents attached) right before submission.
          </p>
          <ul className="max-h-[180px] space-y-1 overflow-y-auto rounded-md border border-line p-2">
            {confirmItems.map((a) => (
              <li key={a.id} className="flex items-center justify-between gap-3 text-sm">
                <span className="min-w-0 truncate text-fg">
                  {a.job_title} <span className="text-fg-3">· {a.company_name}</span>
                </span>
                <span className="shrink-0 text-xs text-fg-3">{a.method === "manual" ? "manual" : a.method}</span>
              </li>
            ))}
          </ul>
          <ul className="space-y-1 text-xs text-fg-3">
            <li>· You'll be notified if a portal asks for a CAPTCHA, MFA or a legal declaration — the application pauses until you act.</li>
            <li>· An application only counts as submitted once confirmation evidence is captured.</li>
            {cap !== undefined && <li>· Daily cap: {cap} submissions; anything over the cap waits until tomorrow.</li>}
            {confirmItems.some((a) => a.method === "manual") && <li>· “Manual” methods can't be automated — they move to “Needs your action” with the apply link.</li>}
          </ul>
          {system.data?.submission_dry_run && (
            <Callout tone="warn" icon={<TriangleAlert />}>
              Dry run is on: forms are filled but the final submit is never clicked.
            </Callout>
          )}
        </div>
      </ConfirmDialog>

      <RejectDialog
        open={Boolean(rejecting)}
        count={rejecting?.ids.length ?? 0}
        onOpenChange={(o) => !o && setRejecting(null)}
        onConfirm={async (reason) => {
          const ids = rejecting?.ids ?? [];
          if (ids.length === 1) await actions.reject.mutateAsync({ id: ids[0]!, reason }).catch(() => undefined);
          else await actions.bulk.mutateAsync({ application_ids: ids, action: "reject" }).catch(() => undefined);
          setSelected(new Set());
          setRejecting(null);
        }}
      />
    </>
  );
}

function ApprovalRow({
  a,
  active,
  checked,
  onToggle,
  onOpen,
}: {
  a: ApprovalApplication;
  active: boolean;
  checked: boolean;
  onToggle: () => void;
  onOpen: () => void;
}) {
  return (
    <li
      id={`appr-${a.id}`}
      role="option"
      aria-selected={active}
      tabIndex={0}
      onClick={onOpen}
      onKeyDown={(e) => e.key === "Enter" && onOpen()}
      className={cn(
        "flex cursor-pointer gap-3 border-b border-line px-4 py-3 transition-colors focus-visible:outline-none",
        active ? "bg-surface-2 shadow-[inset_2px_0_0_var(--accent)]" : "hover:bg-surface-2/60 focus-visible:bg-surface-2/60",
        checked && !active && "bg-accent-soft",
      )}
    >
      <div className="pt-0.5">
        <Checkbox checked={checked} onCheckedChange={onToggle} aria-label={`Select ${a.job_title}`} />
      </div>
      <div className="min-w-0 flex-1">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <p className="truncate text-sm font-medium text-fg">{a.job_title}</p>
            <p className="truncate text-xs text-fg-3">
              {a.company_name}
              {a.location || a.job.location_raw ? ` · ${a.location ?? a.job.location_raw}` : ""}
            </p>
          </div>
          <Tooltip content={`Priority ${Math.round(a.priority_score ?? 0)} · Match ${Math.round(a.match_score ?? 0)}`}>
            <span>
              <ScoreBar score={a.priority_score} width={28} />
            </span>
          </Tooltip>
        </div>
        <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1">
          <CategoryLabel category={a.category} plain />
          <Money value={a} className="text-xs text-fg-2" emptyLabel="Salary n/a" />
          {a.unresolved_count > 0 ? (
            <StatusPill tone="warn" soft label={`${a.unresolved_count} question${a.unresolved_count === 1 ? "" : "s"}`} />
          ) : (
            <StatusPill tone="good" label="Ready" icon={<CircleCheck />} />
          )}
          {a.qa_status !== "passed" && <QAStatusPill status={a.qa_status} />}
        </div>
      </div>
    </li>
  );
}

function ApplicationPreview({
  a,
  tab,
  onTab,
  editSignal,
  onApprove,
  onReject,
}: {
  a: ApprovalApplication;
  tab: string;
  onTab: (t: string) => void;
  editSignal: number;
  onApprove: () => void;
  onReject: () => void;
}) {
  const actions = useApplicationActions();
  const detail = useQuery({ queryKey: qk.application(a.id), queryFn: () => api.applications.get(a.id) });
  const cvDoc = useQuery({
    queryKey: qk.document(a.cv_document?.id ?? 0),
    queryFn: () => api.documents.get(a.cv_document!.id),
    enabled: Boolean(a.cv_document) && tab === "cv",
  });
  const clDoc = useQuery({
    queryKey: qk.document(a.cover_letter_document?.id ?? 0),
    queryFn: () => api.documents.get(a.cover_letter_document!.id),
    enabled: Boolean(a.cover_letter_document) && tab === "cover",
  });
  const saveAnswer = (u: { id: string; answer: string | string[] }) => actions.saveAnswer.mutateAsync({ appId: a.id, updates: [u] });
  const blocked = a.unresolved_count > 0;
  const questions = detail.data?.questions ?? [];
  const dims = detail.data?.job.match_explanation?.dimensions ?? [];

  return (
    <div className="px-6 py-5">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <p className="text-xs text-fg-3">
            {a.company_name} · {a.location ?? a.job.location_raw ?? "Location not stated"}
          </p>
          <h2 className="mt-0.5 text-lg font-semibold tracking-[-0.015em] text-fg">{a.job_title}</h2>
          <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1.5">
            <CategoryLabel category={a.category} />
            <SponsorshipLabel value={a.job.visa_sponsorship} />
            <CountryList codes={a.job.countries} />
            <Money value={a} className="text-sm" />
          </div>
        </div>
        <div className="flex items-center gap-4 text-xs text-fg-3">
          <div>
            <div>Priority</div>
            <ScoreBar score={a.priority_score} width={44} />
          </div>
          <div>
            <div>Match</div>
            <ScoreBar score={a.match_score} width={44} />
          </div>
        </div>
      </div>

      <div className="mt-4 flex flex-wrap items-center gap-2">
        <Tooltip content={blocked ? `Answer ${a.unresolved_count} question${a.unresolved_count === 1 ? "" : "s"} first — Atlas Apply never guesses legal, eligibility or salary answers.` : undefined}>
          <span>
            <Button variant="primary" leading={<Check />} disabled={blocked} onClick={onApprove}>
              Approve & apply
            </Button>
          </span>
        </Tooltip>
        <Button variant="danger" onClick={onReject}>
          Reject
        </Button>
        <Button leading={<Pause />} loading={actions.pause.isPending} onClick={() => actions.pause.mutate(a.id)}>
          Pause
        </Button>
        <Menu>
          <MenuTrigger asChild>
            <Button leading={<RefreshCw />}>Regenerate</Button>
          </MenuTrigger>
          <MenuContent align="start">
            <MenuItem onSelect={() => actions.regenerate.mutate({ id: a.id, what: "cv" })}>Tailored CV</MenuItem>
            <MenuItem onSelect={() => actions.regenerate.mutate({ id: a.id, what: "cover_letter" })}>Cover letter</MenuItem>
            <MenuItem onSelect={() => actions.regenerate.mutate({ id: a.id, what: "answers" })}>Form answers</MenuItem>
            <MenuItem onSelect={() => actions.regenerate.mutate({ id: a.id, what: "all" })}>Everything</MenuItem>
          </MenuContent>
        </Menu>
        <div className="ml-auto flex items-center gap-3 text-xs">
          {a.job.source_url && (
            <a href={a.job.source_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-fg-3 hover:text-fg">
              Posting <ExternalLink className="size-3" />
            </a>
          )}
          <Link to={`/applications/${a.id}`} className="text-accent-text hover:underline">
            Full application →
          </Link>
        </div>
      </div>

      {blocked && (
        <Callout className="mt-4" tone="warn" icon={<MessageCircleQuestion />} title={`${a.unresolved_count} question${a.unresolved_count === 1 ? "" : "s"} need${a.unresolved_count === 1 ? "s" : ""} your answer before this can be approved`}>
          Answer below — saved answers go into your answer bank when they're reusable.
        </Callout>
      )}

      <Tabs value={tab} onValueChange={onTab} className="mt-5">
        <TabsList>
          <TabsTrigger value="summary">Summary</TabsTrigger>
          <TabsTrigger value="cv">Tailored CV</TabsTrigger>
          <TabsTrigger value="cover">Cover letter</TabsTrigger>
          <TabsTrigger value="answers" count={a.questions_count || undefined}>
            Answers
          </TabsTrigger>
          <TabsTrigger value="people" count={a.contacts.length + a.outreach.length || undefined}>
            Recruiter & outreach
          </TabsTrigger>
        </TabsList>

        <TabsContent value="summary" className="space-y-6 pt-5">
          {a.unresolved_questions.length > 0 && (
            <section>
              <h3 className="mb-2 text-xs font-semibold text-fg-2">Unresolved questions</h3>
              <AnswersList answers={a.unresolved_questions} onSave={saveAnswer} />
            </section>
          )}
          <section className="grid gap-6 xl:grid-cols-2">
            <div className="space-y-3">
              <h3 className="text-xs font-semibold text-fg-2">Why this role</h3>
              {a.job.match_summary ? <p className="text-sm leading-[21px] text-fg-2">{a.job.match_summary}</p> : <p className="text-sm text-fg-3">No match summary yet.</p>}
              {a.job.main_advantage && (
                <div className="rounded-md border border-line px-3 py-2">
                  <p className="text-xs text-good-text">Main advantage</p>
                  <p className="mt-0.5 text-sm text-fg">{a.job.main_advantage}</p>
                </div>
              )}
              {a.job.potential_concern && (
                <div className="rounded-md border border-line px-3 py-2">
                  <p className="text-xs text-warn-text">Potential concern</p>
                  <p className="mt-0.5 text-sm text-fg">{a.job.potential_concern}</p>
                </div>
              )}
              {dims.length > 0 && (
                <div className="space-y-2 pt-1">
                  {dims.map((d) => (
                    <DimensionBar key={d.key} label={d.label} score={d.score} note={d.note} />
                  ))}
                </div>
              )}
            </div>
            <div className="space-y-6">
              <div>
                <h3 className="mb-2 text-xs font-semibold text-fg-2">Readiness</h3>
                <ReadinessList readiness={a.readiness} />
              </div>
              <div>
                <h3 className="mb-2 text-xs font-semibold text-fg-2">Quality check</h3>
                {detail.isLoading ? <Skeleton className="h-4 w-40" /> : <QAReportView report={detail.data?.qa_report} status={a.qa_status} />}
              </div>
            </div>
          </section>
        </TabsContent>

        <TabsContent value="cv" className="pt-5">
          <div className="grid gap-5 2xl:grid-cols-[minmax(0,1fr)_340px]">
            <PdfPreview doc={a.cv_document} height="min(78vh, 980px)" />
            <ChangesPanel loading={cvDoc.isLoading} changes={cvDoc.data?.changes} title="Changes made and why" empty="No change log recorded for this version." />
          </div>
        </TabsContent>

        <TabsContent value="cover" className="pt-5">
          {a.cover_letter_document ? (
            <div className="grid gap-5 2xl:grid-cols-[minmax(0,1fr)_340px]">
              <PdfPreview doc={a.cover_letter_document} height="min(78vh, 980px)" />
              <ChangesPanel loading={clDoc.isLoading} changes={clDoc.data?.changes} title="Rationale" empty="No rationale recorded." />
            </div>
          ) : (
            <EmptyState
              compact
              icon={<Inbox />}
              title="No cover letter for this application"
              description="Your cover-letter policy skips letters when the form doesn't accept or require one. Change it in Settings → Automation."
            />
          )}
        </TabsContent>

        <TabsContent value="answers" className="pt-4">
          {detail.isLoading ? (
            <div className="space-y-3">
              {[0, 1, 2, 3].map((i) => (
                <Skeleton key={i} className="h-12 w-full" />
              ))}
            </div>
          ) : detail.error ? (
            <ErrorState compact error={detail.error} what="the prepared answers" onRetry={() => detail.refetch()} />
          ) : (
            <AnswersList answers={questions} onSave={saveAnswer} editFirstUnresolved={editSignal} />
          )}
        </TabsContent>

        <TabsContent value="people" className="space-y-6 pt-5">
          <section>
            <h3 className="mb-2 text-xs font-semibold text-fg-2">Contacts at {a.company_name}</h3>
            {a.contacts.length === 0 ? (
              <p className="text-sm text-fg-3">No contacts found yet. Recruiter discovery runs for high-priority companies.</p>
            ) : (
              <ul className="divide-y divide-line rounded-lg border border-line">
                {a.contacts.map((c) => (
                  <li key={c.id} className="flex items-center justify-between gap-3 px-3 py-2">
                    <div className="min-w-0">
                      <Link to={`/contacts?contact=${c.id}`} className="text-sm font-medium text-fg hover:underline">
                        {c.name}
                      </Link>
                      <p className="truncate text-xs text-fg-3">{c.title ?? "Role unknown"}</p>
                    </div>
                    <ContactStatusLabel status={c.contact_status} />
                  </li>
                ))}
              </ul>
            )}
          </section>
          <section>
            <h3 className="mb-2 text-xs font-semibold text-fg-2">Prepared outreach</h3>
            {a.outreach.length === 0 ? (
              <p className="text-sm text-fg-3">No outreach drafted for this role.</p>
            ) : (
              <ul className="divide-y divide-line rounded-lg border border-line">
                {a.outreach.map((o) => (
                  <li key={o.id} className="flex items-center justify-between gap-3 px-3 py-2">
                    <div className="min-w-0">
                      <p className="truncate text-sm text-fg">{o.subject ?? `${meta(CHANNEL, o.channel).label} message`}</p>
                      <p className="truncate text-xs text-fg-3">To {o.contact_name ?? o.to_address ?? "—"}</p>
                    </div>
                    <div className="flex shrink-0 items-center gap-3">
                      <OutreachStatusPill status={o.status} />
                      {o.status === "needs_review" && (
                        <Link to={`/approvals?tab=outreach&id=${o.id}`} className="text-xs text-accent-text hover:underline">
                          Review
                        </Link>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </TabsContent>
      </Tabs>
    </div>
  );
}

function ChangesPanel({
  changes,
  loading,
  title,
  empty,
}: {
  changes: { section?: string; change: string; reason: string }[] | undefined;
  loading: boolean;
  title: string;
  empty: string;
}) {
  return (
    <aside className="min-w-0">
      <h3 className="mb-2 text-xs font-semibold text-fg-2">{title}</h3>
      {loading ? (
        <div className="space-y-2">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-10 w-full" />
          ))}
        </div>
      ) : !changes || changes.length === 0 ? (
        <p className="text-sm text-fg-3">{empty}</p>
      ) : (
        <ol className="space-y-3">
          {changes.map((c, i) => (
            <li key={i} className="border-l-2 border-line pl-3">
              {c.section && <p className="text-2xs font-medium text-fg-3 uppercase tracking-wide">{c.section}</p>}
              <p className="text-sm text-fg">{c.change}</p>
              <p className="mt-0.5 text-xs text-fg-3">{c.reason}</p>
            </li>
          ))}
        </ol>
      )}
    </aside>
  );
}

function RejectDialog({
  open,
  count,
  onOpenChange,
  onConfirm,
}: {
  open: boolean;
  count: number;
  onOpenChange: (v: boolean) => void;
  onConfirm: (reason?: string) => Promise<void>;
}) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        onOpenChange(o);
        if (!o) setReason("");
      }}
      size="sm"
      title={count === 1 ? "Reject this application?" : `Reject ${count} applications?`}
      description="The drafts are discarded and the jobs won't be prepared again automatically."
      footer={
        <>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            variant="danger-solid"
            loading={busy}
            onClick={async () => {
              setBusy(true);
              try {
                await onConfirm(reason.trim() || undefined);
              } finally {
                setBusy(false);
                setReason("");
              }
            }}
          >
            Reject
          </Button>
        </>
      }
    >
      {count === 1 && (
        <Field label="Reason (optional)" hint="Helps the strategy agent learn what you don't want.">
          <Textarea value={reason} onChange={(e) => setReason(e.target.value)} rows={3} placeholder="e.g. salary too low for relocation" />
        </Field>
      )}
    </Dialog>
  );
}

function SplitSkeleton() {
  return (
    <div className="flex h-full">
      <div className="w-[420px] space-y-0 border-r border-line xl:w-[480px]">
        {Array.from({ length: 7 }).map((_, i) => (
          <div key={i} className="space-y-2 border-b border-line px-4 py-3.5">
            <Skeleton className="h-3.5 w-3/4" />
            <Skeleton className="h-3 w-1/2" />
          </div>
        ))}
      </div>
      <div className="flex-1 space-y-3 p-6">
        <Skeleton className="h-5 w-1/3" />
        <Skeleton className="h-3 w-1/2" />
        <Skeleton className="mt-6 h-64 w-full" />
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------------------------
// Outreach
// ---------------------------------------------------------------------------------------------

function OutreachSegment({ items, loading }: { items: OutreachDetail[] | undefined; loading: boolean }) {
  const url = useUrlState();
  const wide = useIsWide();
  const actions = useApplicationActions();
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [editSignal, setEditSignal] = useState(0);
  const [confirm, setConfirm] = useState(false);
  const list = items ?? [];
  const activeId = Number(url.get("id")) || (wide ? list[0]?.id : undefined);
  const active = list.find((o) => o.id === activeId) ?? (wide ? list[0] : undefined);

  const move = (d: number) => {
    const idx = Math.max(0, list.findIndex((o) => o.id === active?.id));
    const next = list[Math.min(list.length - 1, Math.max(0, idx + d))];
    if (next) url.set({ id: next.id });
  };
  useHotkeys(
    {
      j: () => move(1),
      k: () => move(-1),
      x: () =>
        active &&
        setSelected((s) => {
          const n = new Set(s);
          if (n.has(active.id)) n.delete(active.id);
          else n.add(active.id);
          return n;
        }),
      a: () => (selected.size > 0 || active) && setConfirm(true),
      e: () => setEditSignal((n) => n + 1),
    },
    { enabled: !confirm },
  );

  if (loading) return <SplitSkeleton />;
  if (list.length === 0) {
    return (
      <EmptyState
        className="mt-6"
        icon={<Mail />}
        title="No outreach waiting for review"
        description="For high-priority companies, Atlas Apply finds relevant people (founders, engineering leads, recruiters), researches the company and drafts a short, evidence-backed message. Drafts land here — nothing is sent until you approve."
      />
    );
  }
  const ids = selected.size > 0 ? [...selected] : active ? [active.id] : [];

  const listEl = (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex h-9 shrink-0 items-center gap-3 border-b border-line px-4 text-xs text-fg-3">
        <Checkbox
          aria-label="Select all"
          checked={selected.size > 0 && selected.size === list.length ? true : selected.size > 0 ? "indeterminate" : false}
          onCheckedChange={(c) => setSelected(c ? new Set(list.map((o) => o.id)) : new Set())}
        />
        <span>{selected.size > 0 ? `${selected.size} selected` : pluralize(list.length, "message")}</span>
      </div>
      <ul className="min-h-0 flex-1 overflow-y-auto">
        {list.map((o) => {
          const isActive = o.id === active?.id;
          return (
            <li
              key={o.id}
              tabIndex={0}
              onClick={() => url.set({ id: o.id })}
              onKeyDown={(e) => e.key === "Enter" && url.set({ id: o.id })}
              className={cn(
                "flex cursor-pointer gap-3 border-b border-line px-4 py-3 transition-colors focus-visible:outline-none",
                isActive ? "bg-surface-2 shadow-[inset_2px_0_0_var(--accent)]" : "hover:bg-surface-2/60",
              )}
            >
              <div className="pt-0.5">
                <Checkbox
                  checked={selected.has(o.id)}
                  onCheckedChange={(c) =>
                    setSelected((s) => {
                      const n = new Set(s);
                      if (c) n.add(o.id);
                      else n.delete(o.id);
                      return n;
                    })
                  }
                  aria-label="Select message"
                />
              </div>
              <div className="min-w-0 flex-1">
                <div className="flex items-baseline justify-between gap-2">
                  <p className="truncate text-sm font-medium text-fg">
                    {o.contact_name ?? "Unknown contact"} <span className="font-normal text-fg-3">· {o.company_name}</span>
                  </p>
                  <RelativeTime iso={o.created_at} short className="shrink-0 text-xs text-fg-3" />
                </div>
                <p className="mt-0.5 truncate text-xs text-fg-2">{o.subject ?? o.body.slice(0, 80)}</p>
                <div className="mt-1.5 flex flex-wrap items-center gap-2">
                  <Badge>{meta(CHANNEL, o.channel).label}</Badge>
                  {o.contact_status && <ContactStatusLabel status={o.contact_status} />}
                  {o.qa_status !== "passed" && <QAStatusPill status={o.qa_status} />}
                </div>
              </div>
            </li>
          );
        })}
      </ul>
      {selected.size > 0 && (
        <div className="flex shrink-0 flex-wrap items-center gap-2 border-t border-line bg-surface px-4 py-3">
          <Button variant="primary" leading={<Check />} onClick={() => setConfirm(true)}>
            Approve selected ({selected.size})
          </Button>
          <Button
            variant="danger"
            loading={actions.bulk.isPending}
            onClick={() => actions.bulk.mutate({ outreach_ids: [...selected], action: "reject" }, { onSuccess: () => setSelected(new Set()) })}
          >
            Reject
          </Button>
          <Button variant="ghost" size="sm" icon aria-label="Clear selection" onClick={() => setSelected(new Set())}>
            <X />
          </Button>
        </div>
      )}
    </div>
  );

  const preview = active ? (
    <div className="mx-auto max-w-[760px] px-6 py-5">
      <p className="text-xs text-fg-3">{active.company_name}</p>
      <h2 className="text-lg font-semibold tracking-[-0.015em] text-fg">
        {active.contact_name ?? "Contact"}
        {active.contact_title && <span className="font-normal text-fg-3"> · {active.contact_title}</span>}
      </h2>
      {active.job_title && <p className="mt-0.5 text-sm text-fg-3">Re: {active.job_title}</p>}
      <div className="mt-5">
        <OutreachEditor item={active} editSignal={editSignal} />
      </div>
    </div>
  ) : null;

  return (
    <>
      {wide ? (
        <div className="flex h-full min-h-0">
          <div className="w-[400px] shrink-0 border-r border-line xl:w-[440px]">{listEl}</div>
          <div className="min-w-0 flex-1 overflow-y-auto">{preview}</div>
        </div>
      ) : (
        <>
          {listEl}
          <Drawer open={Boolean(url.get("id")) && !!active} onOpenChange={(o) => !o && url.set({ id: null })} title={active?.contact_name ?? "Message"} width={720}>
            {preview}
          </Drawer>
        </>
      )}
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title={ids.length === 1 ? "Approve this message?" : `Approve ${ids.length} messages?`}
        confirmLabel="Approve"
        onConfirm={async () => {
          await actions.bulk.mutateAsync({ outreach_ids: ids, action: "approve" }).catch(() => undefined);
          setSelected(new Set());
          setConfirm(false);
        }}
      >
        <p className="text-sm text-fg-2">
          Emails to verified addresses are sent from your mailbox during the recipient's business hours, within your daily send cap.
          LinkedIn messages and unverified addresses are marked ready for you to send manually.
        </p>
      </ConfirmDialog>
    </>
  );
}

// ---------------------------------------------------------------------------------------------
// Questions + needs action
// ---------------------------------------------------------------------------------------------

function QuestionsSegment({ items, loading }: { items: import("@/lib/types").HumanRequest[] | undefined; loading: boolean }) {
  if (loading) {
    return (
      <div className="mx-auto max-w-[760px] space-y-3 px-6 py-6">
        {[0, 1, 2].map((i) => (
          <Skeleton key={i} className="h-28 w-full rounded-lg" />
        ))}
      </div>
    );
  }
  if (!items || items.length === 0) {
    return (
      <EmptyState
        className="mt-6"
        icon={<MessageCircleQuestion />}
        title="No open questions"
        description="When an application asks something Atlas Apply can't answer from your verified profile — a salary expectation for a new country, a legal declaration, a portal verification — it asks you here once, then remembers the answer."
      />
    );
  }
  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto max-w-[760px] space-y-3 px-6 py-6">
        <p className="text-xs text-fg-3">
          Answers marked “remember” go into your answer bank and are reused on future applications. Legal and eligibility answers are never inferred.
        </p>
        {items.map((r) => (
          <HumanRequestCard key={r.id} req={r} />
        ))}
      </div>
    </div>
  );
}

function NeedsActionSegment({ items, loading }: { items: ApprovalApplication[] | undefined; loading: boolean }) {
  const actions = useApplicationActions();
  const [marking, setMarking] = useState<ApprovalApplication | null>(null);
  if (loading) {
    return (
      <div className="mx-auto max-w-[900px] space-y-3 px-6 py-6">
        {[0, 1].map((i) => (
          <Skeleton key={i} className="h-24 w-full rounded-lg" />
        ))}
      </div>
    );
  }
  if (!items || items.length === 0) {
    return (
      <EmptyState
        className="mt-6"
        icon={<Hand />}
        title="Nothing needs your hands right now"
        description="If a portal shows a CAPTCHA, requires MFA or an account, or asks for a declaration, the application agent pauses that submission and it appears here with the exact step to finish."
      />
    );
  }
  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto max-w-[900px] space-y-3 px-6 py-6">
        {items.map((a) => (
          <article key={a.id} className="rounded-lg border border-line bg-surface p-4">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0">
                <StatusPill tone="serious" soft label="Paused — needs your action" />
                <h3 className="mt-2 text-sm font-semibold text-fg">
                  <Link to={`/applications/${a.id}`} className="hover:underline">
                    {a.job_title}
                  </Link>{" "}
                  <span className="font-normal text-fg-3">· {a.company_name}</span>
                </h3>
                <p className="mt-1 text-sm text-fg-2">{a.status_reason ?? "The application agent stopped before submitting."}</p>
              </div>
              <span className="text-xs text-fg-3">via {a.method}</span>
            </div>
            <div className="mt-3 flex flex-wrap items-center gap-2">
              {(a.apply_url ?? a.job.apply_url) && (
                <Button asChild variant="secondary" size="sm">
                  <a href={a.apply_url ?? a.job.apply_url ?? "#"} target="_blank" rel="noreferrer">
                    Open application form <ExternalLink />
                  </a>
                </Button>
              )}
              <Button size="sm" variant="primary" loading={actions.retrySubmit.isPending && actions.retrySubmit.variables === a.id} onClick={() => actions.retrySubmit.mutate(a.id)}>
                Retry submission
              </Button>
              <Button size="sm" onClick={() => setMarking(a)}>
                I submitted it myself
              </Button>
              <Button size="sm" variant="ghost" onClick={() => actions.pause.mutate(a.id)}>
                Pause
              </Button>
            </div>
          </article>
        ))}
      </div>
      <MarkSubmittedDialog
        open={Boolean(marking)}
        onOpenChange={(o) => !o && setMarking(null)}
        onConfirm={async (note, confirmation_url) => {
          if (marking) await actions.markSubmitted.mutateAsync({ id: marking.id, note, confirmation_url }).catch(() => undefined);
          setMarking(null);
        }}
      />
    </div>
  );
}
