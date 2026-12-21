import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, Building2, ExternalLink, FileSearch, Lightbulb, UserSearch } from "lucide-react";
import type { ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router";
import {
  CategoryLabel,
  ContactStatusLabel,
  EligibilityLabel,
  OutreachStatusPill,
  SponsorRegisterBadges,
  SponsorshipLabel,
} from "@/components/domain/labels";
import {
  Badge,
  Button,
  DefinitionList,
  EmptyState,
  ErrorState,
  EvidenceQuote,
  ExternalA,
  Money,
  RelativeTime,
  ScoreBar,
  Skeleton,
  StatusPill,
  Switch,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from "@/components/ui";
import { useUrlState } from "@/hooks/useUrlState";
import { api } from "@/lib/api";
import { CHANNEL, RESEARCH_STATUS, meta } from "@/lib/enums";
import { formatUsd, hostname } from "@/lib/format";
import { qk } from "@/lib/queryKeys";
import type { CompanyDetail, Dossier } from "@/lib/types";
import { useEnqueue } from "@/features/shared/hooks";
import { SourceLink } from "@/features/shared/review";
import { useTrackToggle } from "./CompaniesPage";

export default function CompanyDetailPage() {
  const { id } = useParams();
  const cid = Number(id);
  const url = useUrlState();
  const tab = url.get("tab") || "dossier";
  const { data: c, isLoading, error, refetch } = useQuery({
    queryKey: qk.company(cid),
    queryFn: () => api.companies.get(cid),
    enabled: cid > 0,
    refetchInterval: (q) => (q.state.data?.research_status === "queued" ? 8000 : false),
  });
  const research = useEnqueue(() => api.companies.research(cid), { success: "Researching company", invalidate: [qk.company(cid)] });
  const discover = useEnqueue(() => api.companies.discoverContacts(cid), { success: "Looking for relevant people", invalidate: [qk.company(cid)] });
  const track = useTrackToggle();

  if (isLoading) {
    return (
      <div className="space-y-3 px-6 pt-6">
        <Skeleton className="h-6 w-1/3" />
        <Skeleton className="h-3 w-1/2" />
        <Skeleton className="mt-6 h-72 w-full" />
      </div>
    );
  }
  if (error || !c) return <ErrorState className="mt-10" error={error} what="this company" onRetry={() => refetch()} />;

  return (
    <div className="mx-auto max-w-[1280px] pb-12">
      <div className="px-6 pt-4">
        <Link to="/companies" className="inline-flex items-center gap-1 text-xs text-fg-3 hover:text-fg">
          <ArrowLeft className="size-3.5" /> Companies
        </Link>
        <div className="mt-2 flex flex-wrap items-start justify-between gap-4">
          <div className="flex min-w-0 items-start gap-3">
            <span className="flex size-10 shrink-0 items-center justify-center rounded-lg border border-line bg-surface text-fg-3">
              <Building2 className="size-5" />
            </span>
            <div className="min-w-0">
              <h1 className="text-xl font-semibold tracking-[-0.02em] text-fg">{c.name}</h1>
              <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-fg-3">
                {c.website && <ExternalA href={c.website}>{hostname(c.website)}</ExternalA>}
                {c.careers_url && <ExternalA href={c.careers_url}>Careers</ExternalA>}
                {c.linkedin_url && <ExternalA href={c.linkedin_url}>LinkedIn</ExternalA>}
                {c.github_org && <ExternalA href={`https://github.com/${c.github_org}`}>GitHub</ExternalA>}
                <StatusPill tone={meta(RESEARCH_STATUS, c.research_status).tone} label={meta(RESEARCH_STATUS, c.research_status).label} pulse={c.research_status === "queued"} />
              </div>
              <div className="mt-2 flex flex-wrap items-center gap-1.5">
                <SponsorRegisterBadges status={c.sponsor_status as Record<string, unknown>} />
                {c.tags.slice(0, 6).map((t) => (
                  <Badge key={t}>{t}</Badge>
                ))}
              </div>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="primary" size="sm" leading={<FileSearch />} loading={research.isPending} onClick={() => research.mutate()}>
              {c.research ? "Refresh research" : "Research now"}
            </Button>
            <Button size="sm" leading={<UserSearch />} loading={discover.isPending} onClick={() => discover.mutate()}>
              Discover contacts
            </Button>
            <label className="ml-1 flex items-center gap-2 text-xs text-fg-2">
              <Switch checked={c.track_jobs} onCheckedChange={(v) => track.mutate({ id: c.id, track_jobs: v })} aria-label="Track job board" />
              Track job board
            </label>
          </div>
        </div>
      </div>

      <Tabs value={tab} onValueChange={(t) => url.set({ tab: t === "dossier" ? null : t })} className="mt-5">
        <TabsList className="px-6">
          <TabsTrigger value="dossier">Dossier</TabsTrigger>
          <TabsTrigger value="jobs" count={c.jobs.length || undefined}>
            Jobs
          </TabsTrigger>
          <TabsTrigger value="contacts" count={c.contacts.length || undefined}>
            Contacts
          </TabsTrigger>
          <TabsTrigger value="outreach" count={c.outreach.length || undefined}>
            Outreach
          </TabsTrigger>
        </TabsList>
        <div className="px-6 pt-5">
          <TabsContent value="dossier">
            <div className="grid gap-10 lg:grid-cols-[minmax(0,1fr)_320px]">
              <DossierView c={c} onResearch={() => research.mutate()} researching={research.isPending} />
              <Facts c={c} />
            </div>
          </TabsContent>
          <TabsContent value="jobs">
            <JobsList c={c} />
          </TabsContent>
          <TabsContent value="contacts">
            {c.contacts.length === 0 ? (
              <EmptyState compact icon={<UserSearch />} title="No contacts yet" description="Run contact discovery to find founders, engineering leads and recruiters from public sources." />
            ) : (
              <ul className="divide-y divide-line rounded-lg border border-line bg-surface">
                {c.contacts.map((p) => (
                  <li key={p.id}>
                    <Link to={`/contacts?contact=${p.id}`} className="flex items-center justify-between gap-3 px-4 py-2.5 hover:bg-surface-2/60">
                      <div className="min-w-0">
                        <p className="text-sm font-medium text-fg">{p.name}</p>
                        <p className="truncate text-xs text-fg-3">{p.title ?? "—"}</p>
                      </div>
                      <ContactStatusLabel status={p.contact_status} />
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </TabsContent>
          <TabsContent value="outreach">
            {c.outreach.length === 0 ? (
              <EmptyState compact title="No outreach yet" description="Drafted messages to people at this company appear here." />
            ) : (
              <ul className="divide-y divide-line rounded-lg border border-line bg-surface">
                {c.outreach.map((o) => (
                  <li key={o.id} className="flex items-center justify-between gap-3 px-4 py-2.5">
                    <div className="min-w-0">
                      <p className="truncate text-sm text-fg">{o.subject ?? `${meta(CHANNEL, o.channel).label} message`}</p>
                      <p className="text-xs text-fg-3">
                        To {o.contact_name ?? "—"} · <RelativeTime iso={o.sent_at ?? o.created_at} />
                      </p>
                    </div>
                    <OutreachStatusPill status={o.status} />
                  </li>
                ))}
              </ul>
            )}
          </TabsContent>
        </div>
      </Tabs>
    </div>
  );
}

function List({ items }: { items?: string[] }) {
  if (!items || items.length === 0) return null;
  return (
    <ul className="space-y-1.5">
      {items.map((s, i) => (
        <li key={i} className="flex gap-2 text-sm leading-[21px] text-fg-2">
          <span className="mt-[9px] size-1 shrink-0 rounded-full bg-fg-4" />
          {s}
        </li>
      ))}
    </ul>
  );
}

function DSection({ title, children, show = true }: { title: string; children: ReactNode; show?: boolean }) {
  if (!show) return null;
  return (
    <section>
      <h3 className="mb-2 text-xs font-semibold text-fg-2">{title}</h3>
      {children}
    </section>
  );
}

function DossierView({ c, onResearch, researching }: { c: CompanyDetail; onResearch: () => void; researching: boolean }) {
  const r = c.research;
  if (!r) {
    return (
      <EmptyState
        icon={<FileSearch />}
        title={c.research_status === "queued" ? "Research in progress" : "No research dossier yet"}
        description={
          c.research_status === "queued"
            ? "The company intelligence agent is reading the website, engineering blog and recent news. This usually takes a few minutes."
            : "Companies are researched automatically once one of their jobs scores above your research threshold. You can also run it now."
        }
        action={
          c.research_status !== "queued" && (
            <Button size="sm" loading={researching} onClick={onResearch}>
              Research now
            </Button>
          )
        }
      />
    );
  }
  const d: Dossier = r.dossier ?? {};
  return (
    <div className="space-y-7">
      <div>
        <p className="text-xs text-fg-3">
          {r.method === "deterministic" ? "Deterministic research" : `Researched by Claude${r.model ? ` (${r.model})` : ""}`} · <RelativeTime iso={r.created_at} />
          {r.cost_usd > 0 && ` · ${formatUsd(r.cost_usd, { cents: true })}`}
        </p>
        {r.summary && <p className="mt-2 text-base leading-[24px] text-fg">{r.summary}</p>}
      </div>
      <DSection title="Product" show={!!d.product}>
        <p className="text-sm leading-[21px] text-fg-2">{d.product}</p>
      </DSection>
      <div className="grid gap-7 sm:grid-cols-2">
        <DSection title="Problems they solve" show={!!d.problems_solved?.length}>
          <List items={d.problems_solved} />
        </DSection>
        <DSection title="Customers" show={!!d.customers?.length}>
          <List items={d.customers} />
        </DSection>
      </div>
      <DSection title="Tech stack" show={!!d.tech_stack?.length}>
        <div className="flex flex-wrap gap-1">
          {d.tech_stack?.map((t) => (
            <Badge key={t}>{t}</Badge>
          ))}
        </div>
      </DSection>
      <DSection title="Engineering direction" show={!!d.engineering_direction?.length}>
        <List items={d.engineering_direction} />
      </DSection>
      <DSection title="Recent developments" show={!!d.recent_developments?.length}>
        <ul className="space-y-2.5">
          {d.recent_developments?.map((x, i) => (
            <li key={i} className="text-sm">
              <div className="flex items-baseline justify-between gap-3">
                <span className="font-medium text-fg">
                  {x.url ? (
                    <a href={x.url} target="_blank" rel="noreferrer" className="hover:underline">
                      {x.title} <ExternalLink className="inline size-3 text-fg-3" />
                    </a>
                  ) : (
                    x.title
                  )}
                </span>
                {x.date && <span className="shrink-0 text-xs text-fg-3">{x.date}</span>}
              </div>
              {x.detail && <p className="mt-0.5 text-fg-2">{x.detail}</p>}
            </li>
          ))}
        </ul>
      </DSection>
      <DSection title="Opportunities for you" show={!!d.opportunities?.length}>
        <ul className="space-y-2">
          {d.opportunities?.map((o, i) => (
            <li key={i} className="rounded-lg border border-line p-3">
              <div className="flex items-start gap-2">
                <Lightbulb className="mt-0.5 size-3.5 shrink-0 text-fg-3" />
                <div className="min-w-0 space-y-1.5 text-sm">
                  <p className="text-fg">{o.observation}</p>
                  <p className="text-fg-2">
                    <span className="text-fg-3">Suggestion: </span>
                    {o.suggestion}
                  </p>
                  <p className="text-xs text-fg-3">
                    {o.relevance}
                    {o.evidence_url && (
                      <>
                        {" · "}
                        <ExternalA href={o.evidence_url}>evidence</ExternalA>
                      </>
                    )}
                  </p>
                </div>
              </div>
            </li>
          ))}
        </ul>
      </DSection>
      <div className="grid gap-7 sm:grid-cols-2">
        <DSection title="Why you fit" show={!!d.candidate_fit?.length}>
          <List items={d.candidate_fit} />
        </DSection>
        <DSection title="Outreach angles" show={!!d.outreach_angles?.length}>
          <List items={d.outreach_angles} />
        </DSection>
        <DSection title="Hiring signals" show={!!d.hiring_signals?.length}>
          <List items={d.hiring_signals} />
        </DSection>
        <DSection title="Risks" show={!!d.risks?.length}>
          <List items={d.risks} />
        </DSection>
      </div>
      <DSection title={`Sources (${r.sources.length})`} show={r.sources.length > 0}>
        <div className="-mx-2">
          {r.sources.map((s, i) => (
            <SourceLink key={i} url={s.url} title={s.title} />
          ))}
        </div>
      </DSection>
    </div>
  );
}

function Facts({ c }: { c: CompanyDetail }) {
  return (
    <aside className="space-y-7">
      <section>
        <h3 className="mb-3 text-xs font-semibold text-fg-2">Profile</h3>
        <DefinitionList
          cols={2}
          items={[
            { label: "HQ", value: c.hq_country ?? "—" },
            { label: "Size", value: c.size ?? "—" },
            { label: "Funding", value: c.funding_stage ?? "—" },
            { label: "Remote policy", value: c.remote_policy?.replace(/_/g, " ") ?? "—" },
            { label: "Hires in Pakistan", value: <EligibilityLabel value={c.hires_in_pakistan} short /> },
            { label: "Quality", value: <ScoreBar score={c.quality_score} /> },
            { label: "Job board", value: c.ats_type ? `${c.ats_type}${c.ats_slug ? ` / ${c.ats_slug}` : ""}` : "Not detected" },
            { label: "Offices", value: c.office_countries.length ? c.office_countries.join(", ") : "—" },
          ]}
        />
        {c.quality_notes && <p className="mt-3 text-xs text-fg-3">{c.quality_notes}</p>}
      </section>
      {c.description && (
        <section>
          <h3 className="mb-2 text-xs font-semibold text-fg-2">About</h3>
          <p className="text-sm leading-[21px] text-fg-2">{c.description}</p>
        </section>
      )}
      {c.industries.length + c.tech_stack.length > 0 && (
        <section className="space-y-2">
          <h3 className="text-xs font-semibold text-fg-2">Industries & stack</h3>
          <div className="flex flex-wrap gap-1">
            {[...c.industries, ...c.tech_stack].map((t) => (
              <Badge key={t}>{t}</Badge>
            ))}
          </div>
        </section>
      )}
      {c.relocation_evidence.length > 0 && (
        <section className="space-y-2">
          <h3 className="text-xs font-semibold text-fg-2">Relocation evidence</h3>
          {c.relocation_evidence.map((e, i) => (
            <EvidenceQuote key={i} quote={e.quote} source={e.source} url={e.url} />
          ))}
        </section>
      )}
    </aside>
  );
}

function JobsList({ c }: { c: CompanyDetail }) {
  const navigate = useNavigate();
  if (c.jobs.length === 0) {
    return <EmptyState compact title="No open jobs" description={c.track_jobs ? "The board is tracked — new roles appear after the next scan." : "Turn on board tracking to scan this company's job board on every discovery run."} />;
  }
  return (
    <ul className="divide-y divide-line rounded-lg border border-line bg-surface">
      {c.jobs.map((j) => (
        <li key={j.id}>
          <button type="button" onClick={() => navigate(`/jobs?job=${j.id}`)} className="grid w-full grid-cols-[1fr_auto] items-center gap-4 px-4 py-2.5 text-left hover:bg-surface-2/60">
            <span className="min-w-0">
              <span className="block truncate text-sm font-medium text-fg">{j.title}</span>
              <span className="mt-0.5 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-fg-3">
                <span>{j.location_raw ?? "—"}</span>
                <CategoryLabel category={j.category} plain />
                <SponsorshipLabel value={j.visa_sponsorship} short />
                <Money value={j} className="text-xs text-fg-2" emptyLabel="" />
              </span>
            </span>
            <ScoreBar score={j.priority_score} />
          </button>
        </li>
      ))}
    </ul>
  );
}
