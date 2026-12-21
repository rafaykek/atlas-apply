import { useQuery } from "@tanstack/react-query";
import { AppWindow, ArrowLeft, Check, CircleX, Clock, ExternalLink, FileCheck2, Loader2, Pause, Play, RefreshCw, RotateCw } from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router";
import { AppStatusPill, CategoryLabel, ContactStatusLabel, OutreachStatusPill, SponsorshipLabel } from "@/components/domain/labels";
import {
  Button,
  Callout,
  ConfirmDialog,
  DefinitionList,
  EmptyState,
  ErrorState,
  ExternalA,
  Menu,
  MenuContent,
  MenuItem,
  MenuLabel,
  MenuSeparator,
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
  Tooltip,
} from "@/components/ui";
import { useUrlState } from "@/hooks/useUrlState";
import { api } from "@/lib/api";
import { APPLICATION_STATUS, CHANNEL, DOCUMENT_KIND, MANUAL_APPLICATION_STATUSES, POST_SUBMISSION_STATUSES, SUBMISSION_METHOD, humanize, meta } from "@/lib/enums";
import { formatDateTime } from "@/lib/format";
import { BUDGET_NOTE, explainWaiting } from "@/lib/waiting";
import { qk } from "@/lib/queryKeys";
import type { ApplicationDetail } from "@/lib/types";
import {
  AnswersList,
  CorrespondenceList,
  DocumentLinks,
  MarkSubmittedDialog,
  PdfPreview,
  QAReportView,
  ReadinessList,
  Timeline,
} from "@/features/shared/review";
import { HandoffPanel } from "@/features/handoff/HandoffPanel";
import { useApplicationActions } from "./actions";

export default function ApplicationDetailPage() {
  const { id } = useParams();
  const appId = Number(id);
  const url = useUrlState();
  const tab = url.get("tab") || "overview";
  const { data: app, isLoading, error, refetch } = useQuery({
    queryKey: qk.application(appId),
    queryFn: () => api.applications.get(appId),
    enabled: appId > 0,
    refetchInterval: (q) => {
      const d = q.state.data;
      if (!d) return false;
      if (d.handoff) return 2_000; // a page is waiting for the user: show the code check's result quickly
      const busy = ["drafting", "approved", "submitting"].includes(d.status) || (d.tasks ?? []).some((t) => t.status === "queued" || t.status === "running");
      return busy ? 10_000 : false;
    },
  });

  if (isLoading) {
    return (
      <div className="space-y-3 px-6 pt-6">
        <Skeleton className="h-3 w-24" />
        <Skeleton className="h-6 w-1/2" />
        <Skeleton className="h-3 w-1/3" />
        <Skeleton className="mt-8 h-64 w-full" />
      </div>
    );
  }
  if (error || !app) return <ErrorState className="mt-10" error={error} what="this application" onRetry={() => refetch()} />;

  const unresolved = app.questions.filter((q) => q.needs_user_input).length;

  return (
    <div className="mx-auto max-w-[1280px] pb-12">
      <div className="px-6 pt-4">
        <Link to="/applications" className="inline-flex items-center gap-1 text-xs text-fg-3 hover:text-fg">
          <ArrowLeft className="size-3.5" /> Applications
        </Link>
        <div className="mt-2 flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0">
            <p className="text-xs text-fg-3">
              {app.company_id ? (
                <Link to={`/companies/${app.company_id}`} className="hover:underline">
                  {app.company_name}
                </Link>
              ) : (
                app.company_name
              )}
              {app.location ? ` · ${app.location}` : ""}
            </p>
            <h1 className="mt-0.5 text-xl font-semibold tracking-[-0.02em] text-fg">{app.job_title}</h1>
            <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1.5">
              <AppStatusPill status={app.status} soft />
              <CategoryLabel category={app.category} />
              <SponsorshipLabel value={app.job.visa_sponsorship} />
              <Money value={app} />
              <span className="text-xs text-fg-3">via {meta(SUBMISSION_METHOD, app.method).label}</span>
            </div>
          </div>
          <div className="flex items-center gap-5 text-xs text-fg-3">
            <div>
              <div>Priority</div>
              <ScoreBar score={app.priority_score} width={44} />
            </div>
            <div>
              <div>Match</div>
              <ScoreBar score={app.match_score} width={44} />
            </div>
          </div>
        </div>
        <div className="mt-4">
          <Actions app={app} />
        </div>
        <StatusCallouts app={app} />
      </div>

      <Tabs value={tab} onValueChange={(t) => url.set({ tab: t === "overview" ? null : t })} className="mt-5">
        <TabsList className="px-6">
          <TabsTrigger value="overview">Overview</TabsTrigger>
          <TabsTrigger value="documents">Documents</TabsTrigger>
          <TabsTrigger value="answers" count={unresolved > 0 ? `${unresolved} open` : app.questions.length || undefined}>
            Answers
          </TabsTrigger>
          <TabsTrigger value="people" count={app.contacts.length + app.outreach.length || undefined}>
            Contacts & outreach
          </TabsTrigger>
          <TabsTrigger value="mail" count={app.correspondence.length || undefined}>
            Correspondence
          </TabsTrigger>
        </TabsList>
        <div className="px-6 pt-5">
          <TabsContent value="overview">
            <OverviewTab app={app} />
          </TabsContent>
          <TabsContent value="documents">
            <DocumentsTab app={app} />
          </TabsContent>
          <TabsContent value="answers">
            <AnswersTab app={app} />
          </TabsContent>
          <TabsContent value="people">
            <PeopleTab app={app} />
          </TabsContent>
          <TabsContent value="mail">
            <CorrespondenceList items={app.correspondence} />
          </TabsContent>
        </div>
      </Tabs>
    </div>
  );
}

function Actions({ app }: { app: ApplicationDetail }) {
  const a = useApplicationActions();
  const [confirm, setConfirm] = useState(false);
  const [rejecting, setRejecting] = useState(false);
  const [marking, setMarking] = useState(false);
  const [opening, setOpening] = useState(false);
  const s = app.status;
  const blocked = app.unresolved_count > 0;
  const applyUrl = app.apply_url ?? app.job.apply_url;
  return (
    <div className="flex flex-wrap items-center gap-2">
      {s === "needs_review" && (
        <>
          <Tooltip content={blocked ? `Answer ${app.unresolved_count} open question${app.unresolved_count === 1 ? "" : "s"} first.` : undefined}>
            <span>
              <Button variant="primary" leading={<Check />} disabled={blocked} onClick={() => setConfirm(true)}>
                Approve & apply
              </Button>
            </span>
          </Tooltip>
          <Button variant="danger" onClick={() => setRejecting(true)}>
            Reject
          </Button>
        </>
      )}
      {(s === "drafting" || s === "needs_review" || s === "approved") && (
        <Button leading={<Pause />} loading={a.pause.isPending} onClick={() => a.pause.mutate(app.id)}>
          Pause
        </Button>
      )}
      {s === "paused" && (
        <Button variant="primary" leading={<Play />} loading={a.resume.isPending} onClick={() => a.resume.mutate(app.id)}>
          Resume
        </Button>
      )}
      {(s === "needs_human" || s === "failed") && (
        <Button variant="primary" leading={<RotateCw />} loading={a.retrySubmit.isPending} onClick={() => a.retrySubmit.mutate(app.id)}>
          Retry submission
        </Button>
      )}
      {["needs_review", "approved", "needs_human", "failed"].includes(s) && !app.handoff && applyUrl && (
        <Tooltip
          content={
            blocked
              ? `Answer ${app.unresolved_count} open question${app.unresolved_count === 1 ? "" : "s"} first.`
              : "Atlas Apply fills the form in a browser window and stops before submitting; you check it and click Submit."
          }
        >
          <span>
            <Button leading={<AppWindow />} disabled={blocked} loading={a.openForm.isPending} onClick={() => setOpening(true)}>
              Open prefilled form
            </Button>
          </span>
        </Tooltip>
      )}
      {["needs_human", "failed", "approved", "paused", "needs_review"].includes(s) && (
        <Button leading={<FileCheck2 />} onClick={() => setMarking(true)}>
          Mark submitted manually
        </Button>
      )}
      {["drafting", "needs_review", "paused", "needs_human", "failed"].includes(s) && (
        <Menu>
          <MenuTrigger asChild>
            <Button leading={<RefreshCw />}>Regenerate</Button>
          </MenuTrigger>
          <MenuContent align="start">
            <MenuItem onSelect={() => a.regenerate.mutate({ id: app.id, what: "cv" })}>Tailored CV</MenuItem>
            <MenuItem onSelect={() => a.regenerate.mutate({ id: app.id, what: "cover_letter" })}>Cover letter</MenuItem>
            <MenuItem onSelect={() => a.regenerate.mutate({ id: app.id, what: "answers" })}>Form answers</MenuItem>
            <MenuItem onSelect={() => a.regenerate.mutate({ id: app.id, what: "all" })}>Everything</MenuItem>
          </MenuContent>
        </Menu>
      )}
      {POST_SUBMISSION_STATUSES.includes(s as never) && (
        <Menu>
          <MenuTrigger asChild>
            <Button>Update outcome</Button>
          </MenuTrigger>
          <MenuContent align="start" className="w-[220px]">
            <MenuLabel>Move to</MenuLabel>
            {MANUAL_APPLICATION_STATUSES.filter((x) => x !== s).map((x) => (
              <MenuItem key={x} onSelect={() => a.setStatus.mutate({ id: app.id, status: x })}>
                <StatusPill tone={APPLICATION_STATUS[x].tone} label={APPLICATION_STATUS[x].label} />
              </MenuItem>
            ))}
            <MenuSeparator />
            <p className="px-2 py-1 text-2xs text-fg-3">Inbox sync updates these automatically when it detects replies.</p>
          </MenuContent>
        </Menu>
      )}
      {applyUrl && (
        <Button asChild variant="ghost">
          <a href={applyUrl} target="_blank" rel="noreferrer noopener">
            Application form <ExternalLink />
          </a>
        </Button>
      )}
      <Link to={`/jobs/${app.job_id}`} className="ml-1 text-sm text-accent-text hover:underline">
        Job details →
      </Link>

      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title="Approve and apply?"
        confirmLabel="Approve & apply"
        onConfirm={async () => {
          await a.approve.mutateAsync(app.id).catch(() => undefined);
          setConfirm(false);
        }}
      >
        <p className="text-sm text-fg-2">
          The application agent will submit to {app.company_name} via {meta(SUBMISSION_METHOD, app.method).label}. It re-checks the posting first. If the
          portal shows a CAPTCHA or asks for an emailed code, Atlas Apply keeps the page open and notifies you to complete it: in the window on the
          Mac running Atlas Apply, in the live view here, or by pasting the code.
        </p>
      </ConfirmDialog>
      <ConfirmDialog
        open={opening}
        onOpenChange={setOpening}
        title="Open the prefilled form?"
        confirmLabel="Open prefilled form"
        onConfirm={async () => {
          await a.openForm.mutateAsync(app.id).catch(() => undefined);
          setOpening(false);
        }}
      >
        <div className="space-y-2 text-sm text-fg-2">
          <p>
            Atlas Apply opens {app.company_name}'s form, fills it with the prepared answers and documents, and <strong>stops before submitting</strong>. A
            browser window opens on the Mac running Atlas Apply, and the same page shows in the live view here.
          </p>
          <p>
            You check it, complete any CAPTCHA or code, and click Submit yourself. Atlas Apply then records the confirmation page as evidence. The page
            waits up to the time set in Settings; this counts as your approval of the application.
          </p>
        </div>
      </ConfirmDialog>
      <RejectConfirm
        open={rejecting}
        onOpenChange={setRejecting}
        onConfirm={async (reason) => {
          await a.reject.mutateAsync({ id: app.id, reason }).catch(() => undefined);
          setRejecting(false);
        }}
      />
      <MarkSubmittedDialog
        open={marking}
        onOpenChange={setMarking}
        onConfirm={async (note, confirmation_url) => {
          await a.markSubmitted.mutateAsync({ id: app.id, note, confirmation_url }).catch(() => undefined);
          setMarking(false);
        }}
      />
    </div>
  );
}

function RejectConfirm({ open, onOpenChange, onConfirm }: { open: boolean; onOpenChange: (v: boolean) => void; onConfirm: (r?: string) => Promise<void> }) {
  const [reason, setReason] = useState("");
  return (
    <ConfirmDialog
      open={open}
      onOpenChange={onOpenChange}
      title="Reject this application?"
      description="The prepared draft is discarded; the job won't be prepared again automatically."
      confirmLabel="Reject"
      confirmVariant="danger-solid"
      onConfirm={() => onConfirm(reason.trim() || undefined)}
    >
      <Textarea value={reason} onChange={(e) => setReason(e.target.value)} rows={3} placeholder="Reason (optional) — helps the strategy agent" />
    </ConfirmDialog>
  );
}

/**
 * What is being done for this application in the background, and why it waits when it does. "Preparing" alone
 * can mean working right now, waiting hours for the Claude budget, or stopped; this says which.
 */
function BackgroundWork({ app }: { app: ApplicationDetail }) {
  const a = useApplicationActions();
  return (
    <>
      {(app.tasks ?? []).map((t) => {
        const what = t.title ?? humanize(t.kind);
        if (t.status === "running") {
          return (
            <Callout key={t.id} tone="accent" icon={<Loader2 className="animate-spin" />} title={`${what}: in progress`}>
              Started <RelativeTime iso={t.started_at} />
              {t.attempts > 1 ? ` · attempt ${t.attempts} of ${t.max_attempts}` : ""}.
            </Callout>
          );
        }
        if (t.status === "queued") {
          const why = explainWaiting(t.waiting_reason);
          if (why) {
            return (
              <Callout
                key={t.id}
                tone="warn"
                icon={<Clock />}
                title={`${what}: waiting until ${formatDateTime(t.run_at)}`}
                action={
                  why.budget ? (
                    <Button asChild size="sm">
                      <Link to="/settings/budgets">Raise budget</Link>
                    </Button>
                  ) : undefined
                }
              >
                {why.text} It continues on its own <RelativeTime iso={t.run_at} />
                {why.budget ? `, or as soon as you raise the budget. ${BUDGET_NOTE}` : "."}
              </Callout>
            );
          }
          if (t.error) {
            return (
              <Callout key={t.id} tone="warn" icon={<RotateCw />} title={`${what}: retrying`}>
                Attempt {t.attempts} of {t.max_attempts} failed: <span className="font-mono text-xs break-words">{t.error}</span>. Next try{" "}
                <RelativeTime iso={t.run_at} />.
              </Callout>
            );
          }
          return (
            <Callout key={t.id} tone="neutral" icon={<Clock />} title={`${what}: queued`}>
              Starts as soon as an agent is free.
            </Callout>
          );
        }
        // Nothing is queued or running for a draft: this is its last preparation task, which stopped.
        const stopped = t.status === "dead" || t.status === "cancelled";
        return (
          <Callout
            key={t.id}
            tone={stopped ? "crit" : "warn"}
            icon={<CircleX />}
            title={t.status === "cancelled" ? "Preparation was cancelled" : stopped ? "Preparation stopped" : "Nothing is preparing this application"}
            action={
              <Button size="sm" leading={<RefreshCw />} loading={a.regenerate.isPending} onClick={() => a.regenerate.mutate({ id: app.id, what: "all" })}>
                Prepare again
              </Button>
            }
          >
            {t.error ? <span className="font-mono text-xs break-words">{t.error}</span> : "Its last task ended without finishing the draft."}
          </Callout>
        );
      })}
    </>
  );
}

function StatusCallouts({ app }: { app: ApplicationDetail }) {
  const ev = app.submission_evidence ?? {};
  const hasEvidence = Boolean(ev.type || ev.text || ev.url || ev.screenshot_url);
  return (
    <div className="mt-4 space-y-2">
      <BackgroundWork app={app} />
      {app.handoff && <HandoffPanel handoff={app.handoff} applicationId={app.id} />}
      {app.status_reason && !["submitted"].includes(app.status) && (
        <Callout tone={app.status === "needs_human" ? "warn" : "neutral"} title={meta(APPLICATION_STATUS, app.status).label}>
          {app.status_reason}
        </Callout>
      )}
      {app.last_error && (app.status === "failed" || app.status === "needs_human") && (
        <Callout tone="crit" icon={<CircleX />} title={`Last submission error · ${app.submission_attempts} attempt${app.submission_attempts === 1 ? "" : "s"}`}>
          <span className="font-mono text-xs break-words">{app.last_error}</span>
        </Callout>
      )}
      {hasEvidence && (
        <Callout tone="good" icon={<FileCheck2 />} title={ev.type === "user_attested" ? "Submitted — recorded by you" : "Submission confirmed"}>
          <div className="space-y-1">
            {ev.text && <p className="text-sm">“{ev.text}”</p>}
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
              {ev.type && <span>Evidence: {ev.type.replace(/_/g, " ")}</span>}
              {ev.detected_at && <span>{formatDateTime(ev.detected_at)}</span>}
              {ev.url && <ExternalA href={ev.url}>Confirmation page</ExternalA>}
              {ev.screenshot_url && <ExternalA href={ev.screenshot_url}>Screenshot</ExternalA>}
            </div>
          </div>
        </Callout>
      )}
      <AttemptScreenshots app={app} />
    </div>
  );
}

/** What each capture label (app/automation/submit.py) shows, in words. */
const SHOT_LABELS: Record<string, { title: string; tone?: "good" | "crit" }> = {
  filled: { title: "Form filled, before submit" },
  confirmation: { title: "Confirmation page", tone: "good" },
  uncertain: { title: "After submit: no confirmation", tone: "crit" },
  "validation-errors": { title: "After submit: portal showed errors", tone: "crit" },
  captcha: { title: "CAPTCHA shown", tone: "crit" },
  verification: { title: "Verification step requested", tone: "crit" },
  "sign-in-required": { title: "Sign-in required", tone: "crit" },
  "no-form": { title: "No application form found", tone: "crit" },
  "no-submit-button": { title: "Submit button not found", tone: "crit" },
  "submit-click-failed": { title: "Submit click failed", tone: "crit" },
  "browser-closed": { title: "Browser window closed", tone: "crit" },
  blocked: { title: "Portal blocked the automated browser", tone: "crit" },
  "code-requested": { title: "Portal asked for an emailed code", tone: "crit" },
  assisted: { title: "Form filled, waiting for your click" },
  "handoff-expired": { title: "Nobody answered in time", tone: "crit" },
  "handoff-cancelled": { title: "You stopped waiting", tone: "crit" },
};

function AttemptScreenshots({ app }: { app: ApplicationDetail }) {
  const shots = app.screenshots ?? [];
  if (!shots.length) return null;
  return (
    <section aria-label="Submission screenshots" className="pt-2">
      <h3 className="mb-2 text-xs font-semibold text-fg-2">
        Submission screenshots <span className="font-normal text-fg-3">· what Atlas Apply saw on the portal, oldest first</span>
      </h3>
      <div className="flex gap-3 overflow-x-auto pb-1">
        {shots.map((s) => {
          const m = SHOT_LABELS[s.label] ?? { title: s.label.replace(/-/g, " ") };
          return (
            <a
              key={s.name}
              href={s.url}
              target="_blank"
              rel="noreferrer noopener"
              className="group w-56 shrink-0 overflow-hidden rounded-md border border-line bg-surface-2/70 hover:border-fg-3"
            >
              <img src={s.url} alt={m.title} loading="lazy" className="h-40 w-full bg-white object-cover object-top" />
              <div className="border-t border-line px-2.5 py-1.5">
                <p className={`text-xs font-medium ${m.tone === "good" ? "text-good-text" : m.tone === "crit" ? "text-crit-text" : "text-fg"}`}>
                  {m.title}
                </p>
                <p className="text-[11px] text-fg-3">{s.captured_at ? formatDateTime(s.captured_at) : s.name}</p>
              </div>
            </a>
          );
        })}
      </div>
    </section>
  );
}

function OverviewTab({ app }: { app: ApplicationDetail }) {
  const a = useApplicationActions();
  const [notes, setNotes] = useState(app.notes ?? "");
  const [outcome, setOutcome] = useState(app.outcome_notes ?? "");
  const m = app.job.match_explanation ?? {};
  return (
    <div className="grid gap-8 lg:grid-cols-[minmax(0,1fr)_340px]">
      <div className="space-y-8">
        <section>
          <h3 className="mb-2 text-xs font-semibold text-fg-2">Why this role</h3>
          {m.summary ? <p className="text-sm leading-[21px] text-fg-2">{m.summary}</p> : <p className="text-sm text-fg-3">No match summary.</p>}
          <div className="mt-3 grid gap-2 sm:grid-cols-2">
            {m.main_advantage && (
              <div className="rounded-md border border-line px-3 py-2">
                <p className="text-xs text-good-text">Main advantage</p>
                <p className="mt-0.5 text-sm text-fg">{m.main_advantage}</p>
              </div>
            )}
            {m.potential_concern && (
              <div className="rounded-md border border-line px-3 py-2">
                <p className="text-xs text-warn-text">Potential concern</p>
                <p className="mt-0.5 text-sm text-fg">{m.potential_concern}</p>
              </div>
            )}
          </div>
        </section>
        <section className="grid gap-8 sm:grid-cols-2">
          <div>
            <h3 className="mb-2 text-xs font-semibold text-fg-2">Readiness</h3>
            <ReadinessList readiness={app.readiness} />
          </div>
          <div>
            <h3 className="mb-2 text-xs font-semibold text-fg-2">Quality check</h3>
            <QAReportView report={app.qa_report} status={app.qa_status} />
          </div>
        </section>
        <section>
          <h3 className="mb-2 text-xs font-semibold text-fg-2">Notes</h3>
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="space-y-2">
              <Textarea value={notes} onChange={(e) => setNotes(e.target.value)} rows={4} placeholder="Private notes" aria-label="Notes" />
              {notes !== (app.notes ?? "") && (
                <Button size="xs" loading={a.saveNotes.isPending} onClick={() => a.saveNotes.mutate({ id: app.id, notes })}>
                  Save notes
                </Button>
              )}
            </div>
            <div className="space-y-2">
              <Textarea value={outcome} onChange={(e) => setOutcome(e.target.value)} rows={4} placeholder="Outcome notes (interview feedback, offer details…)" aria-label="Outcome notes" />
              {outcome !== (app.outcome_notes ?? "") && (
                <Button size="xs" loading={a.saveNotes.isPending} onClick={() => a.saveNotes.mutate({ id: app.id, outcome_notes: outcome })}>
                  Save outcome
                </Button>
              )}
            </div>
          </div>
        </section>
      </div>
      <aside className="space-y-8">
        <section>
          <h3 className="mb-3 text-xs font-semibold text-fg-2">Key dates</h3>
          <DefinitionList
            cols={1}
            items={[
              { label: "Prepared", value: <RelativeTime iso={app.prepared_at} /> },
              { label: "Approved", value: <RelativeTime iso={app.approved_at} /> },
              { label: "Submitted", value: <RelativeTime iso={app.submitted_at} /> },
              { label: "Last contact", value: <RelativeTime iso={app.last_contact_at} /> },
              { label: "Next follow-up", value: <RelativeTime iso={app.next_follow_up_at} />, hidden: !app.next_follow_up_at },
              { label: "Follow-ups sent", value: app.follow_up_count },
            ]}
          />
        </section>
        <section>
          <h3 className="mb-3 text-xs font-semibold text-fg-2">Timeline</h3>
          <Timeline items={app.timeline} />
        </section>
      </aside>
    </div>
  );
}

function DocumentsTab({ app }: { app: ApplicationDetail }) {
  const [which, setWhich] = useState<"cv" | "cover">("cv");
  const doc = which === "cv" ? app.cv_document : app.cover_letter_document;
  return (
    <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_300px]">
      <div>
        <div className="mb-3 flex items-center gap-2">
          <Button size="sm" variant={which === "cv" ? "secondary" : "ghost"} onClick={() => setWhich("cv")}>
            Tailored CV
          </Button>
          <Button size="sm" variant={which === "cover" ? "secondary" : "ghost"} onClick={() => setWhich("cover")} disabled={!app.cover_letter_document}>
            Cover letter
          </Button>
          {doc && (
            <Link to={`/documents/${doc.id}`} className="ml-auto text-xs text-accent-text hover:underline">
              Versions, changes & QA →
            </Link>
          )}
        </div>
        <PdfPreview doc={doc} height="min(80vh, 1040px)" />
      </div>
      <aside>
        <h3 className="mb-2 text-xs font-semibold text-fg-2">All documents</h3>
        {[app.cv_document, app.cover_letter_document, ...app.other_documents].filter(Boolean).length === 0 ? (
          <EmptyState compact title="No documents yet" description="Generated while the application is prepared." />
        ) : (
          <ul className="divide-y divide-line rounded-lg border border-line">
            {[app.cv_document, app.cover_letter_document, ...app.other_documents].filter((d): d is NonNullable<typeof d> => Boolean(d)).map((d) => (
              <li key={d.id} className="px-3 py-2">
                <Link to={`/documents/${d.id}`} className="block truncate text-sm font-medium text-fg hover:underline">
                  {d.title}
                </Link>
                <p className="text-xs text-fg-3">
                  {meta(DOCUMENT_KIND, d.kind).label} · v{d.version} · <RelativeTime iso={d.created_at} />
                </p>
                <DocumentLinks doc={d} className="-ml-2 mt-1" />
              </li>
            ))}
          </ul>
        )}
      </aside>
    </div>
  );
}

function AnswersTab({ app }: { app: ApplicationDetail }) {
  const a = useApplicationActions();
  const editable = ["drafting", "needs_review", "paused", "needs_human"].includes(app.status);
  return (
    <div className="max-w-[860px]">
      <p className="mb-3 text-xs text-fg-3">
        {editable
          ? "Edit any answer before approval. Your edits are marked as your answers and reused when the same question appears again."
          : "Answers are locked once the application is approved or submitted."}
      </p>
      <AnswersList answers={app.questions} readOnly={!editable} onSave={(u) => a.saveAnswer.mutateAsync({ appId: app.id, updates: [u] })} />
    </div>
  );
}

function PeopleTab({ app }: { app: ApplicationDetail }) {
  return (
    <div className="grid gap-8 lg:grid-cols-2">
      <section>
        <h3 className="mb-2 text-xs font-semibold text-fg-2">Contacts</h3>
        {app.contacts.length === 0 ? (
          <p className="text-sm text-fg-3">No contacts at {app.company_name} yet.</p>
        ) : (
          <ul className="divide-y divide-line rounded-lg border border-line">
            {app.contacts.map((c) => (
              <li key={c.id} className="flex items-center justify-between gap-3 px-3 py-2">
                <div className="min-w-0">
                  <Link to={`/contacts?contact=${c.id}`} className="text-sm font-medium text-fg hover:underline">
                    {c.name}
                  </Link>
                  <p className="truncate text-xs text-fg-3">{c.title ?? "—"}</p>
                </div>
                <ContactStatusLabel status={c.contact_status} />
              </li>
            ))}
          </ul>
        )}
      </section>
      <section>
        <h3 className="mb-2 text-xs font-semibold text-fg-2">Outreach</h3>
        {app.outreach.length === 0 ? (
          <p className="text-sm text-fg-3">No outreach for this application.</p>
        ) : (
          <ul className="divide-y divide-line rounded-lg border border-line">
            {app.outreach.map((o) => (
              <li key={o.id} className="flex items-center justify-between gap-3 px-3 py-2">
                <div className="min-w-0">
                  <p className="truncate text-sm text-fg">{o.subject ?? `${meta(CHANNEL, o.channel).label} message`}</p>
                  <p className="truncate text-xs text-fg-3">
                    To {o.contact_name ?? o.to_address ?? "—"} · <RelativeTime iso={o.sent_at ?? o.created_at} />
                  </p>
                </div>
                <OutreachStatusPill status={o.status} />
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
