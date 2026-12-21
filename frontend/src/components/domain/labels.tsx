/**
 * Domain-specific labels built on the UI kit. Category is identity (quiet, neutral);
 * sponsorship / relocation / eligibility / statuses are state (semantic tone + icon/dot + words).
 */
import {
  Ban,
  Briefcase,
  CircleDashed,
  Globe,
  Landmark,
  MapPin,
  Plane,
  PlaneTakeoff,
  Shield,
  ShieldCheck,
  ShieldHalf,
  ShieldQuestion,
  ShieldX,
  CircleHelp,
} from "lucide-react";
import type { ReactNode } from "react";
import { Badge, StatusPill, Tooltip, toneText } from "@/components/ui";
import { cn } from "@/lib/cn";
import {
  APPLICATION_STATUS,
  COMPETITION,
  CONTACT_STATUS,
  CRM_STAGE,
  ELIGIBILITY,
  ELIGIBILITY_SHORT,
  JOB_CATEGORY,
  JOB_STAGE,
  OUTREACH_STATUS,
  QA_STATUS,
  RECOMMENDATION,
  RELOCATION,
  RELOCATION_SHORT,
  SPONSORSHIP,
  SPONSORSHIP_SHORT,
  TASK_STATUS,
  meta,
  type EnumMeta,
  type Eligibility,
  type JobCategory,
  type RelocationStatus,
  type SponsorshipStatus,
} from "@/lib/enums";

const CATEGORY_ICON: Record<JobCategory, ReactNode> = {
  relocation_visa: <Plane />,
  remote_to_relocation: <PlaneTakeoff />,
  remote_pk_eligible: <Globe />,
  contractor: <Briefcase />,
  remote_unclear: <CircleHelp />,
  local_intl_comp: <MapPin />,
  not_eligible: <Ban />,
  unclassified: <CircleDashed />,
};

export function categoryIcon(category: string): ReactNode {
  return CATEGORY_ICON[category as JobCategory] ?? <CircleDashed />;
}

/** Opportunity category: clear but quiet (neutral outline + glyph). */
export function CategoryLabel({ category, className, plain }: { category: string; className?: string; plain?: boolean }) {
  const m = meta(JOB_CATEGORY, category);
  if (plain) {
    return (
      <Tooltip content={m.hint}>
        <span className={cn("inline-flex items-center gap-1.5 text-xs whitespace-nowrap text-fg-2 [&_svg]:size-3.5 [&_svg]:text-fg-3", className)}>
          {categoryIcon(category)}
          {m.label}
        </span>
      </Tooltip>
    );
  }
  return (
    <Tooltip content={m.hint}>
      <span className="inline-flex">
        <Badge icon={categoryIcon(category)} className={className}>
          {m.label}
        </Badge>
      </span>
    </Tooltip>
  );
}

const SPONSOR_ICON: Record<SponsorshipStatus, ReactNode> = {
  confirmed: <ShieldCheck />,
  likely: <ShieldHalf />,
  possible: <ShieldQuestion />,
  not_offered: <ShieldX />,
  unknown: <Shield />,
};

/** Always distinguishes confirmed vs likely vs possible vs unknown — in words, not just colour. */
export function SponsorshipLabel({
  value,
  short,
  soft,
  className,
}: {
  value: string;
  short?: boolean;
  soft?: boolean;
  className?: string;
}) {
  const m = meta(SPONSORSHIP, value);
  const label = short ? (SPONSORSHIP_SHORT[value as SponsorshipStatus] ?? m.label) : m.label;
  return (
    <Tooltip content={m.hint}>
      <span className="inline-flex">
        <StatusPill
          tone={m.tone}
          label={label}
          soft={soft}
          icon={<span className={cn("inline-flex", toneText[m.tone])}>{SPONSOR_ICON[value as SponsorshipStatus] ?? <Shield />}</span>}
          className={className}
        />
      </span>
    </Tooltip>
  );
}

export function RelocationLabel({ value, short, className }: { value: string; short?: boolean; className?: string }) {
  const m = meta(RELOCATION, value);
  const label = short ? (RELOCATION_SHORT[value as RelocationStatus] ?? m.label) : m.label;
  return (
    <Tooltip content={m.hint}>
      <span className="inline-flex">
        <StatusPill tone={m.tone} label={label} className={className} />
      </span>
    </Tooltip>
  );
}

export function EligibilityLabel({ value, short, className }: { value: string; short?: boolean; className?: string }) {
  const m = meta(ELIGIBILITY, value);
  const label = short ? (ELIGIBILITY_SHORT[value as Eligibility] ?? m.label) : m.label;
  return (
    <Tooltip content={m.hint}>
      <span className="inline-flex">
        <StatusPill tone={m.tone} label={label} className={className} />
      </span>
    </Tooltip>
  );
}

function EnumPill({ spec, value, soft, pulse, className }: { spec: Record<string, EnumMeta>; value: string | null | undefined; soft?: boolean; pulse?: boolean; className?: string }) {
  const m = meta(spec, value);
  return (
    <Tooltip content={m.hint}>
      <span className="inline-flex">
        <StatusPill tone={m.tone} label={m.label} soft={soft} pulse={pulse} className={className} />
      </span>
    </Tooltip>
  );
}

export function AppStatusPill({ status, soft, className }: { status: string; soft?: boolean; className?: string }) {
  return (
    <EnumPill spec={APPLICATION_STATUS} value={status} soft={soft} pulse={status === "drafting" || status === "submitting"} className={className} />
  );
}
export function JobStagePill({ stage, className }: { stage: string; className?: string }) {
  return <EnumPill spec={JOB_STAGE} value={stage} pulse={stage === "researching"} className={className} />;
}
export function OutreachStatusPill({ status, soft, className }: { status: string; soft?: boolean; className?: string }) {
  return <EnumPill spec={OUTREACH_STATUS} value={status} soft={soft} pulse={status === "sending"} className={className} />;
}
export function QAStatusPill({ status, className }: { status: string; className?: string }) {
  return <EnumPill spec={QA_STATUS} value={status} className={className} />;
}
export function TaskStatusPill({ status, className }: { status: string; className?: string }) {
  return <EnumPill spec={TASK_STATUS} value={status} pulse={status === "running"} className={className} />;
}
export function CRMStagePill({ stage, className }: { stage: string; className?: string }) {
  return <EnumPill spec={CRM_STAGE} value={stage} className={className} />;
}
export function RecommendationPill({ value, className }: { value: string | null; className?: string }) {
  if (!value) return <span className="text-fg-4">—</span>;
  return <EnumPill spec={RECOMMENDATION} value={value} className={className} />;
}

/** Contact reachability. Inferred emails are explicitly marked unverified. */
export function ContactStatusLabel({ status, soft, className }: { status: string; soft?: boolean; className?: string }) {
  return <EnumPill spec={CONTACT_STATUS} value={status} soft={soft} className={className} />;
}

/**
 * Official sponsor-register badges from company.sponsor_status, e.g.
 * {"uk": {"licensed": true, "routes": ["Skilled Worker"], "rating": "A"}, "nl": {"licensed": true}}
 */
export function SponsorRegisterBadges({ status, className }: { status: Record<string, unknown> | null | undefined; className?: string }) {
  if (!status) return null;
  const entries = Object.entries(status).filter(([, v]) => v && typeof v === "object" && (v as { licensed?: boolean }).licensed);
  if (entries.length === 0) return null;
  return (
    <span className={cn("inline-flex flex-wrap items-center gap-1", className)}>
      {entries.map(([country, raw]) => {
        const v = raw as { routes?: string[]; rating?: string; checked_at?: string };
        const code = country.toUpperCase() === "UK" ? "UK" : country.toUpperCase();
        const registry = code === "UK" || code === "GB" ? "UK Home Office register of licensed sponsors" : code === "NL" ? "Dutch IND register of recognised sponsors" : `${code} sponsor register`;
        const tip = [registry, v.routes?.length ? `Routes: ${v.routes.join(", ")}` : null, v.rating ? `Rating: ${v.rating}` : null]
          .filter(Boolean)
          .join(" · ");
        return (
          <Tooltip key={country} content={tip}>
            <span className="inline-flex h-5 items-center gap-1 rounded-[5px] border border-good/30 bg-good-soft px-1.5 text-2xs font-medium whitespace-nowrap text-good-text">
              <Landmark className="size-3" />
              {code === "GB" ? "UK" : code} licensed sponsor
            </span>
          </Tooltip>
        );
      })}
    </span>
  );
}

export function toneTextClass(tone: keyof typeof toneText) {
  return toneText[tone];
}

const COMPETITION_SHORT: Record<string, string> = { low: "Low", medium: "Medium", high: "High", very_high: "Very high" };

/** Estimated applicant competition (state: green = better odds). `reasons` explain the estimate. */
export function CompetitionLabel({
  level,
  reasons,
  short,
  className,
}: {
  level: string | null | undefined;
  reasons?: string[];
  short?: boolean;
  className?: string;
}) {
  if (!level) return <span className="text-fg-4">—</span>;
  const m = meta(COMPETITION, level);
  const tip = reasons && reasons.length > 0 ? reasons.join(" · ") : m.hint;
  return (
    <Tooltip content={tip}>
      <span className="inline-flex">
        <StatusPill tone={m.tone} label={short ? (COMPETITION_SHORT[level] ?? m.label) : m.label} className={className} />
      </span>
    </Tooltip>
  );
}
