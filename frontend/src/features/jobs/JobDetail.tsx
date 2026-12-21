import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowUpRight,
  Ban,
  Building2,
  CircleCheck,
  ExternalLink,
  RefreshCw,
  ScanSearch,
  Send,
  ThumbsDown,
  ThumbsUp,
  TriangleAlert,
} from "lucide-react";
import { useState, type ReactNode } from "react";
import { Link } from "react-router";
import {
  AppStatusPill,
  CategoryLabel,
  ContactStatusLabel,
  EligibilityLabel,
  JobStagePill,
  RecommendationPill,
  CompetitionLabel,
  RelocationLabel,
  SponsorRegisterBadges,
  SponsorshipLabel,
} from "@/components/domain/labels";
import {
  Badge,
  Button,
  Callout,
  CountryChip,
  DateText,
  DimensionBar,
  ErrorState,
  EvidenceQuote,
  ExternalA,
  Money,
  RelativeTime,
  ScoreBar,
  Skeleton,
  SkeletonText,
  Tooltip,
} from "@/components/ui";
import { api } from "@/lib/api";
import { cn } from "@/lib/cn";
import { EMPLOYMENT_TYPE, REMOTE_TYPE, SENIORITY, meta, RESEARCH_STATUS } from "@/lib/enums";
import { formatNumber, hostname } from "@/lib/format";
import { qk } from "@/lib/queryKeys";
import type { Evidence, JobDetail, JobPatch } from "@/lib/types";
import { useEnqueue } from "@/features/shared/hooks";

export function useJob(id: number | null) {
  return useQuery({ queryKey: qk.job(id ?? 0), queryFn: () => api.jobs.get(id!), enabled: id !== null && id > 0 });
}

export function useJobActions(id: number) {
  const qc = useQueryClient();
  const update = useMutation({
    mutationFn: (body: JobPatch) => api.jobs.update(id, body),
    onMutate: async (body) => {
      await qc.cancelQueries({ queryKey: qk.job(id) });
      const prev = qc.getQueryData<JobDetail>(qk.job(id));
      if (prev) qc.setQueryData<JobDetail>(qk.job(id), { ...prev, ...(body as Partial<JobDetail>) });
      return { prev };
    },
    onError: (_e, _b, ctx) => ctx?.prev && qc.setQueryData(qk.job(id), ctx.prev),
    onSuccess: (d) => qc.setQueryData(qk.job(id), d),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ["jobs", "list"] });
      void qc.invalidateQueries({ queryKey: qk.overview });
    },
  });
  const prepare = useEnqueue(() => api.jobs.prepareApplication(id), {
    success: "Preparing application",
    invalidate: [qk.job(id), qk.applications],
  });
  const rescore = useEnqueue(() => api.jobs.rescore(id), { success: "Rescoring queued", invalidate: [qk.job(id)] });
  const verify = useEnqueue(() => api.jobs.verify(id), { success: "Checking the posting is still open", invalidate: [qk.job(id)] });
  return { update, prepare, rescore, verify };
}

function Block({ title, children, aside, className }: { title: string; children: ReactNode; aside?: ReactNode; className?: string }) {
  return (
    <section className={cn("border-b border-line px-5 py-4 last:border-b-0", className)}>
      <div className="mb-3 flex items-center justify-between gap-2">
        <h3 className="text-xs font-semibold text-fg-2">{title}</h3>
        {aside}
      </div>
      {children}
    </section>
  );
}

function EvidenceGroup({ label, evidence, empty }: { label: ReactNode; evidence: Evidence[]; empty: string }) {
  return (
    <div className="space-y-2">
      <div>{label}</div>
      {evidence.length > 0 ? (
        <div className="space-y-1.5">
          {evidence.slice(0, 4).map((e, i) => (
            <EvidenceQuote key={i} quote={e.quote} source={e.source} url={e.url} />
          ))}
        </div>
      ) : (
        <p className="text-xs text-fg-3">{empty}</p>
      )}
    </div>
  );
}

export function JobHeaderActions({ job }: { job: JobDetail }) {
  const a = useJobActions(job.id);
  const url = job.apply_url ?? job.source_url;
  return (
    <div className="flex flex-wrap items-center gap-2">
      {job.application ? (
        <Button asChild variant="secondary" size="sm">
          <Link to={`/applications/${job.application.id}`}>
            Open application <ArrowUpRight />
          </Link>
        </Button>
      ) : (
        <Tooltip content="Tailors your CV, drafts a cover letter and answers the form, then queues it for your approval. Nothing is submitted without you.">
          <Button variant="primary" size="sm" leading={<Send />} loading={a.prepare.isPending} onClick={() => a.prepare.mutate()} disabled={!job.is_active}>
            Prepare application
          </Button>
        </Tooltip>
      )}
      {job.stage !== "skipped" ? (
        <Button size="sm" leading={<Ban />} loading={a.update.isPending} onClick={() => a.update.mutate({ stage: "skipped" })}>
          Skip
        </Button>
      ) : (
        <Button size="sm" onClick={() => a.update.mutate({ stage: "qualified" })}>
          Restore
        </Button>
      )}
      <Button size="sm" leading={<RefreshCw />} loading={a.rescore.isPending} onClick={() => a.rescore.mutate()}>
        Rescore
      </Button>
      <Tooltip content="Re-check that the posting is still open">
        <Button size="sm" icon aria-label="Verify posting is open" loading={a.verify.isPending} onClick={() => a.verify.mutate()}>
          <ScanSearch />
        </Button>
      </Tooltip>
      {url && (
        <Button asChild size="sm" variant="ghost">
          <a href={url} target="_blank" rel="noreferrer noopener">
            Open posting <ExternalLink />
          </a>
        </Button>
      )}
    </div>
  );
}

export function JobDetailView({ id, showHeader = true }: { id: number; showHeader?: boolean }) {
  const { data: job, isLoading, error, refetch } = useJob(id);
  const a = useJobActions(id);
  const [expanded, setExpanded] = useState(false);

  if (isLoading) {
    return (
      <div className="space-y-6 p-5">
        <Skeleton className="h-5 w-2/3" />
        <Skeleton className="h-3 w-1/3" />
        <SkeletonText lines={5} />
        <SkeletonText lines={4} />
      </div>
    );
  }
  if (error || !job) return <ErrorState error={error} what="this job" onRetry={() => refetch()} />;

  const m = job.match_explanation ?? {};
  const dims = m.dimensions ?? [];
  const risk = (job.risk_flags ?? []).map((f) => (typeof f === "string" ? { flag: f, detail: undefined } : f));
  const desc = job.description_text ?? "";
  const longDesc = desc.length > 1400;
  const matched = m.matched_skills ?? [];
  const missing = m.missing_skills ?? [];

  return (
    <div>
      {showHeader && (
        <div className="border-b border-line px-5 py-4">
          <div className="flex flex-wrap items-center gap-2 text-xs text-fg-3">
            {job.company_id ? (
              <Link to={`/companies/${job.company_id}`} className="font-medium text-fg-2 hover:underline">
                {job.company_name}
              </Link>
            ) : (
              <span className="font-medium text-fg-2">{job.company_name}</span>
            )}
            <span>·</span>
            <span>{job.location_raw ?? "Location not stated"}</span>
            <span>·</span>
            <span>Posted {job.posted_at ? <RelativeTime iso={job.posted_at} /> : "date unknown"}</span>
          </div>
          <h2 className="mt-1 text-lg font-semibold tracking-[-0.015em] text-fg">{job.title}</h2>
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <CategoryLabel category={job.category} />
            <JobStagePill stage={job.stage} />
            {job.application_status && <AppStatusPill status={job.application_status} />}
            {!job.is_active && <Badge>Closed</Badge>}
          </div>
          <div className="mt-3">
            <JobHeaderActions job={job} />
          </div>
        </div>
      )}

      {job.stage_reason && (job.stage === "filtered_out" || job.stage === "skipped") && (
        <div className="border-b border-line px-5 py-3">
          <Callout tone="neutral" icon={<Ban />} title={job.stage === "filtered_out" ? "Filtered out by rules" : "Skipped"}>
            {job.stage_reason}
          </Callout>
        </div>
      )}
      {risk.length > 0 && (
        <div className="border-b border-line px-5 py-3">
          <Callout tone={job.scam_risk === "high" ? "crit" : "warn"} icon={<TriangleAlert />} title="Risk flags">
            <ul className="space-y-0.5">
              {risk.map((r, i) => (
                <li key={i}>
                  {r.flag.replace(/_/g, " ")}
                  {r.detail ? ` — ${r.detail}` : ""}
                </li>
              ))}
            </ul>
          </Callout>
        </div>
      )}

      <Block
        title="Match"
        aside={
          <span className="text-2xs text-fg-3">
            {m.method === "llm" ? `Evaluated by Claude${m.model ? ` (${m.model})` : ""}` : m.method === "heuristic" ? "Heuristic score — Claude evaluation pending" : ""}
            {job.scored_at && <> · <RelativeTime iso={job.scored_at} /></>}
          </span>
        }
      >
        <div className="flex flex-wrap items-center gap-6">
          <div>
            <p className="text-xs text-fg-3">Priority</p>
            <ScoreBar score={job.priority_score} width={64} />
          </div>
          <div>
            <p className="text-xs text-fg-3">Match</p>
            <ScoreBar score={job.match_score} width={64} />
          </div>
          <div>
            <p className="mb-0.5 text-xs text-fg-3">Recommendation</p>
            <RecommendationPill value={job.recommendation} />
          </div>
          {job.competition_level && (
            <div>
              <p className="mb-0.5 text-xs text-fg-3">Competition (estimate)</p>
              <CompetitionLabel level={job.competition_level} reasons={competitionReasons(job)} />
            </div>
          )}
          <div className="ml-auto flex items-center gap-1">
            <Tooltip content="Good fit — teaches the strategy agent">
              <Button
                size="xs"
                icon
                variant={job.user_rating === 1 ? "secondary" : "ghost"}
                aria-label="Good fit"
                aria-pressed={job.user_rating === 1}
                onClick={() => a.update.mutate({ user_rating: job.user_rating === 1 ? 0 : 1 })}
              >
                <ThumbsUp className={cn(job.user_rating === 1 && "text-accent-text")} />
              </Button>
            </Tooltip>
            <Tooltip content="Not for me">
              <Button
                size="xs"
                icon
                variant={job.user_rating === -1 ? "secondary" : "ghost"}
                aria-label="Not for me"
                aria-pressed={job.user_rating === -1}
                onClick={() => a.update.mutate({ user_rating: job.user_rating === -1 ? 0 : -1 })}
              >
                <ThumbsDown className={cn(job.user_rating === -1 && "text-crit-text")} />
              </Button>
            </Tooltip>
          </div>
        </div>
        {(m.summary || m.recommendation_text) && <p className="mt-3 text-sm leading-[21px] text-fg-2">{m.summary ?? m.recommendation_text}</p>}
        {(m.main_advantage || m.potential_concern) && (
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
        )}
        {dims.length > 0 && (
          <div className="mt-4 space-y-2">
            {dims.map((d) => (
              <DimensionBar key={d.key} label={d.label} score={d.score} note={d.note} />
            ))}
          </div>
        )}
        {((m.strengths?.length ?? 0) > 0 || (m.concerns?.length ?? 0) > 0) && (
          <div className="mt-4 grid gap-4 sm:grid-cols-2">
            {(m.strengths?.length ?? 0) > 0 && (
              <ul className="space-y-1 text-sm text-fg-2">
                {m.strengths!.map((s, i) => (
                  <li key={i} className="flex gap-2">
                    <CircleCheck className="mt-0.5 size-3.5 shrink-0 text-good-text" />
                    {s}
                  </li>
                ))}
              </ul>
            )}
            {(m.concerns?.length ?? 0) > 0 && (
              <ul className="space-y-1 text-sm text-fg-2">
                {m.concerns!.map((s, i) => (
                  <li key={i} className="flex gap-2">
                    <TriangleAlert className="mt-0.5 size-3.5 shrink-0 text-warn-text" />
                    {s}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </Block>

      <Block title="Eligibility, visa & relocation">
        <div className="space-y-4">
          <EvidenceGroup
            label={<EligibilityLabel value={job.pakistan_eligible} />}
            evidence={job.eligibility_evidence ?? []}
            empty="No statement about where candidates may be based."
          />
          <EvidenceGroup
            label={<SponsorshipLabel value={job.visa_sponsorship} />}
            evidence={job.visa_evidence ?? []}
            empty={job.visa_sponsorship === "unknown" ? "The posting doesn't mention visa sponsorship." : "No direct quote — inferred from company data."}
          />
          <EvidenceGroup
            label={<RelocationLabel value={job.relocation} />}
            evidence={job.relocation_evidence ?? []}
            empty="No relocation language in the posting."
          />
          {job.company && Object.keys(job.company.sponsor_status ?? {}).length > 0 && (
            <div className="flex flex-wrap items-center gap-2 text-xs text-fg-3">
              Official registers: <SponsorRegisterBadges status={job.company.sponsor_status as Record<string, unknown>} />
            </div>
          )}
          <dl className="grid grid-cols-2 gap-x-6 gap-y-2 text-sm sm:grid-cols-3">
            <Def label="Work mode" value={meta(REMOTE_TYPE, job.remote_type).label} />
            <Def label="Remote scope" value={job.remote_scope ?? "—"} />
            <Def label="Timezone" value={job.timezone_requirement ?? "—"} />
            <Def
              label="Countries"
              value={
                job.countries.length ? (
                  <span className="flex flex-wrap gap-1">
                    {job.countries.map((c) => (
                      <CountryChip key={c} code={c} />
                    ))}
                  </span>
                ) : (
                  "—"
                )
              }
            />
            <Def label="Category reason" value={job.category_reason ?? "—"} className="col-span-2" />
          </dl>
        </div>
      </Block>

      <Block title="Compensation & terms">
        <div className="grid gap-4 sm:grid-cols-[1fr_1fr]">
          <div>
            <Money value={job} layout="stacked" />
            {job.salary_source && <p className="mt-1 text-2xs text-fg-3">Source: {job.salary_source.replace(/_/g, " ")}</p>}
            {job.equity && <p className="mt-1 text-xs text-fg-2">Equity: {job.equity}</p>}
          </div>
          <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
            <Def label="Seniority" value={meta(SENIORITY, job.seniority).label} />
            <Def label="Type" value={meta(EMPLOYMENT_TYPE, job.employment_type).label} />
            <Def
              label="Experience"
              value={
                job.years_experience_min !== null
                  ? `${job.years_experience_min}${job.years_experience_max ? `–${job.years_experience_max}` : "+"} yrs`
                  : "—"
              }
            />
            <Def label="Deadline" value={job.deadline ? <DateText iso={job.deadline} /> : "—"} />
          </dl>
        </div>
      </Block>

      <Block title="Skills">
        {matched.length + missing.length > 0 ? (
          <div className="space-y-2.5">
            {matched.length > 0 && (
              <div className="flex flex-wrap items-center gap-1">
                <span className="mr-1 text-xs text-fg-3">You have</span>
                {matched.map((s) => (
                  <span key={s} className="inline-flex h-5 items-center gap-1 rounded-[5px] bg-good-soft px-1.5 text-2xs font-medium text-good-text">
                    {s}
                  </span>
                ))}
              </div>
            )}
            {missing.length > 0 && (
              <div className="flex flex-wrap items-center gap-1">
                <span className="mr-1 text-xs text-fg-3">Missing</span>
                {missing.map((s) => (
                  <Badge key={s} className="border-dashed">
                    {s}
                  </Badge>
                ))}
              </div>
            )}
          </div>
        ) : (
          <div className="flex flex-wrap gap-1">
            {[...job.skills_required, ...job.skills_nice].length === 0 ? (
              <p className="text-sm text-fg-3">No skills extracted.</p>
            ) : (
              [...job.skills_required.map((s) => [s, true] as const), ...job.skills_nice.map((s) => [s, false] as const)].map(([s, req]) => (
                <Badge key={s} className={cn(!req && "border-dashed")} title={req ? "Required" : "Nice to have"}>
                  {s}
                </Badge>
              ))
            )}
          </div>
        )}
        {job.education_requirement && <p className="mt-2 text-xs text-fg-3">Education: {job.education_requirement}</p>}
      </Block>

      {job.company && (
        <Block
          title="Company"
          aside={
            <Link to={`/companies/${job.company.id}`} className="text-xs text-accent-text hover:underline">
              Open dossier →
            </Link>
          }
        >
          <div className="flex items-start gap-3">
            <span className="flex size-8 shrink-0 items-center justify-center rounded-md border border-line bg-surface-2 text-fg-3">
              <Building2 className="size-4" />
            </span>
            <div className="min-w-0 flex-1">
              <p className="text-sm font-medium text-fg">{job.company.name}</p>
              <p className="text-xs text-fg-3">
                {[job.company.hq_country, job.company.size && `${job.company.size} people`, job.company.funding_stage, job.company.remote_policy?.replace(/_/g, " ")]
                  .filter(Boolean)
                  .join(" · ") || "No company profile yet"}
              </p>
              <div className="mt-1.5 flex flex-wrap items-center gap-2 text-xs text-fg-3">
                <span>{meta(RESEARCH_STATUS, job.company.research_status).label}</span>
                <span>·</span>
                <span className="tnum">{formatNumber(job.company.open_jobs)} open jobs</span>
                {job.company.website && (
                  <>
                    <span>·</span>
                    <ExternalA href={job.company.website}>{hostname(job.company.website)}</ExternalA>
                  </>
                )}
              </div>
            </div>
          </div>
        </Block>
      )}

      {job.contacts.length > 0 && (
        <Block title={`Contacts (${job.contacts.length})`}>
          <ul className="divide-y divide-line rounded-lg border border-line">
            {job.contacts.map((c) => (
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
        </Block>
      )}

      <Block title="Description">
        {desc ? (
          <>
            <div className={cn("relative text-sm leading-[21px] whitespace-pre-wrap text-fg-2", !expanded && longDesc && "max-h-[320px] overflow-hidden")}>
              {desc}
              {!expanded && longDesc && <div className="pointer-events-none absolute inset-x-0 bottom-0 h-16 bg-gradient-to-t from-surface to-transparent" />}
            </div>
            {longDesc && (
              <Button size="xs" variant="ghost" className="mt-2" onClick={() => setExpanded((e) => !e)}>
                {expanded ? "Show less" : "Show full description"}
              </Button>
            )}
          </>
        ) : (
          <p className="text-sm text-fg-3">No description captured.</p>
        )}
      </Block>

      <Block title="Provenance">
        <dl className="grid grid-cols-2 gap-x-6 gap-y-2 text-sm sm:grid-cols-3">
          <Def label="Source" value={job.source} />
          <Def label="Discovered" value={<RelativeTime iso={job.discovered_at} />} />
          <Def label="Last verified" value={job.last_verified_at ? <RelativeTime iso={job.last_verified_at} /> : "Not yet"} />
        </dl>
        {job.also_seen_on.length > 0 && (
          <p className="mt-2 text-xs text-fg-3">
            Also seen on{" "}
            {job.also_seen_on.map((s, i) => (
              <span key={i}>
                {i > 0 && ", "}
                {s.url ? <ExternalA href={s.url}>{s.source}</ExternalA> : s.source}
                {s.location ? ` (${s.location})` : ""}
              </span>
            ))}
          </p>
        )}
      </Block>
    </div>
  );
}

function Def({ label, value, className }: { label: string; value: ReactNode; className?: string }) {
  return (
    <div className={cn("min-w-0", className)}>
      <dt className="text-xs text-fg-3">{label}</dt>
      <dd className="mt-0.5 text-sm break-words text-fg">{value}</dd>
    </div>
  );
}

/** Why the competition estimate is what it is (stored with the priority breakdown). */
function competitionReasons(job: JobDetail): string[] {
  const priority = (job.score_breakdown?.priority ?? {}) as { competition_reasons?: unknown };
  const reasons = priority.competition_reasons;
  return Array.isArray(reasons) ? reasons.filter((r): r is string => typeof r === "string") : [];
}
