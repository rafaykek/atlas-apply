import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { Callout, Checkbox, Select, SettingRow, Switch } from "@/components/ui";
import { SchedulesList } from "@/features/activity/ActivityPage";
import { api } from "@/lib/api";
import { CATEGORY_RANK, CORE_AGENTS, JOB_CATEGORY, MATCH_DIMENSIONS, PRIORITY_DIMENSIONS, SENIORITY, SEVERITY, agentLabel, meta, options } from "@/lib/enums";
import { qk } from "@/lib/queryKeys";
import type { Effort } from "@/lib/types";
import type { JobCategory } from "@/lib/enums";
import { FormGroup, HourRange, NumberInput, SectionForm, Slider, TagInput, WeightsEditor, WideRow, useSectionForm } from "./form";

const upper = (s: string) => s.toUpperCase();

// --- Job search ------------------------------------------------------------------------------------------

export function SearchSettings() {
  const f = useSectionForm("search");
  const v = f.value;
  return (
    <SectionForm form={f}>
      {v && (
        <>
          <FormGroup title="What to look for" description="Discovery searches every enabled source with these titles and keywords; qualification drops titles containing an excluded keyword.">
            <WideRow title="Target titles">
              <TagInput value={v.target_titles} onChange={(x) => f.set({ target_titles: x })} placeholder="AI Engineer, ML Engineer…" aria-label="Target titles" />
            </WideRow>
            <WideRow title="Search keywords">
              <TagInput value={v.search_keywords} onChange={(x) => f.set({ search_keywords: x })} placeholder="LLM, RAG, agents…" aria-label="Search keywords" />
            </WideRow>
            <WideRow title="Exclude titles containing">
              <TagInput value={v.exclude_title_keywords} onChange={(x) => f.set({ exclude_title_keywords: x })} placeholder="Intern, Sales…" aria-label="Excluded title keywords" />
            </WideRow>
          </FormGroup>
          <FormGroup title="Where" description="ISO country codes (e.g. DE, NL, GB). Priority countries get a ranking boost; excluded countries are filtered out.">
            <WideRow title="Priority countries">
              <TagInput value={v.priority_countries} onChange={(x) => f.set({ priority_countries: x })} transform={upper} placeholder="DE, NL, GB…" aria-label="Priority countries" />
            </WideRow>
            <WideRow title="Excluded countries">
              <TagInput value={v.excluded_countries} onChange={(x) => f.set({ excluded_countries: x })} transform={upper} aria-label="Excluded countries" />
            </WideRow>
            <WideRow title="Working languages" description="Roles requiring other languages are scored down.">
              <TagInput value={v.languages} onChange={(x) => f.set({ languages: x })} placeholder="English…" aria-label="Languages" />
            </WideRow>
          </FormGroup>
          <FormGroup title="Fit">
            <WideRow title="Acceptable seniority">
              <div className="flex flex-wrap gap-x-5 gap-y-2">
                {options(SENIORITY).map((o) => (
                  <label key={o.value} className="flex items-center gap-2 text-sm text-fg-2">
                    <Checkbox
                      checked={v.acceptable_seniority.includes(o.value)}
                      onCheckedChange={(c) =>
                        f.set({ acceptable_seniority: c ? [...v.acceptable_seniority, o.value] : v.acceptable_seniority.filter((s) => s !== o.value) })
                      }
                    />
                    {o.label}
                  </label>
                ))}
              </div>
            </WideRow>
            <SettingRow title="Maximum years of experience required" description="Roles asking for more are marked as a stretch.">
              <NumberInput value={v.max_years_required} min={0} max={30} suffix="years" onChange={(x) => f.set({ max_years_required: x ?? 0 })} aria-label="Maximum years required" />
            </SettingRow>
            <SettingRow title="Ignore postings older than" description="Older postings are skipped at discovery.">
              <NumberInput value={v.max_job_age_days} min={1} max={365} suffix="days" onChange={(x) => f.set({ max_job_age_days: x ?? 30 })} aria-label="Maximum job age" />
            </SettingRow>
          </FormGroup>
        </>
      )}
    </SectionForm>
  );
}

// --- Compensation ------------------------------------------------------------------------------------------

export function CompensationSettings() {
  const f = useSectionForm("compensation");
  const v = f.value;
  const row = (title: string, key: "min_relocation_salary_usd" | "target_relocation_salary_usd" | "min_remote_salary_usd" | "target_remote_salary_usd", description: string) =>
    v && (
      <SettingRow title={title} description={description}>
        <NumberInput value={v[key]} min={0} step={1000} prefix="$" suffix="/ yr" className="w-[170px]" onChange={(x) => f.set({ [key]: x ?? 0 })} aria-label={title} />
      </SettingRow>
    );
  return (
    <SectionForm form={f}>
      {v && (
        <>
          <FormGroup title="Relocation roles" description="Annual gross in USD. Salaries in other currencies are converted before comparison. Used by the compensation part of the priority score.">
            {row("Minimum", "min_relocation_salary_usd", "Below this, compensation scores low.")}
            {row("Target", "target_relocation_salary_usd", "At or above this, compensation scores full marks.")}
          </FormGroup>
          <FormGroup title="International remote roles">
            {row("Minimum", "min_remote_salary_usd", "Below this, compensation scores low.")}
            {row("Target", "target_remote_salary_usd", "At or above this, compensation scores full marks.")}
          </FormGroup>
          <FormGroup title="Currencies">
            <WideRow title="Preferred pay currencies" description="ISO codes, e.g. USD, EUR, GBP.">
              <TagInput value={v.preferred_currencies} onChange={(x) => f.set({ preferred_currencies: x })} transform={upper} aria-label="Preferred currencies" />
            </WideRow>
          </FormGroup>
        </>
      )}
    </SectionForm>
  );
}

// --- Scoring ------------------------------------------------------------------------------------------------

export function ScoringSettings() {
  const f = useSectionForm("scoring");
  const v = f.value;
  const cats = (Object.keys(CATEGORY_RANK) as JobCategory[]).sort((a, b) => CATEGORY_RANK[a] - CATEGORY_RANK[b]);
  return (
    <SectionForm form={f}>
      {v && (
        <>
          <FormGroup title="Match score weights" description="How the career-matching agent weighs each dimension when scoring your fit for a job. Moving one slider rebalances the others so the total stays 100%.">
            <WeightsEditor weights={v.match_weights} labels={MATCH_DIMENSIONS} onChange={(w) => f.set({ match_weights: w })} />
          </FormGroup>
          <FormGroup title="Priority score weights" description="Priority ranks opportunities against your goals — relocation with sponsorship first, then well-paid international remote. Lower competition favours employers with fewer applicants per opening; famous names stay in the list, ranked lower.">
            <WeightsEditor weights={v.priority_weights} labels={PRIORITY_DIMENSIONS} onChange={(w) => f.set({ priority_weights: w })} />
          </FormGroup>
          <FormGroup title="Competition" description="Applicant numbers aren't published, so competition is estimated from how well known the employer is, its size, worldwide-remote roles, job-board postings and entry-level titles. Edit the lists to match your view; changes re-rank all jobs.">
            <WideRow title="Household names (very high competition)">
              <TagInput value={v.competition_famous_companies} onChange={(x) => f.set({ competition_famous_companies: x })} placeholder="OpenAI, NVIDIA…" aria-label="Household-name employers" />
            </WideRow>
            <WideRow title="Widely known (high competition)">
              <TagInput value={v.competition_well_known_companies} onChange={(x) => f.set({ competition_well_known_companies: x })} placeholder="MongoDB, Grab…" aria-label="Widely known employers" />
            </WideRow>
          </FormGroup>
          <FormGroup title="Value of each opportunity category" description="0–100. Feeds the category dimension of the priority score.">
            <div className="py-2">
              {cats.map((c) => (
                <div key={c} className="flex items-center justify-between gap-4 py-1.5">
                  <span className="text-sm text-fg-2">{meta(JOB_CATEGORY, c).label}</span>
                  <Slider value={Math.round(v.category_values[c] ?? 0)} onChange={(x) => f.set({ category_values: { ...v.category_values, [c]: x } })} label={`${meta(JOB_CATEGORY, c).label} value`} />
                </div>
              ))}
            </div>
          </FormGroup>
          <FormGroup title="Thresholds" description="Scores are 0–100.">
            <SettingRow title="Send to Claude for evaluation above" description="Only jobs whose quick heuristic pre-score clears this get a full AI evaluation — the main lever on LLM spend.">
              <NumberInput value={v.llm_eval_min_heuristic} min={0} max={100} className="w-[90px]" onChange={(x) => f.set({ llm_eval_min_heuristic: x ?? 0 })} aria-label="LLM evaluation threshold" />
            </SettingRow>
            <SettingRow title="High priority at" description="Jobs at or above this priority are flagged and can notify you.">
              <NumberInput value={v.high_priority_min} min={0} max={100} className="w-[90px]" onChange={(x) => f.set({ high_priority_min: x ?? 0 })} aria-label="High priority threshold" />
            </SettingRow>
            <SettingRow title="Auto-prepare applications at" description="When auto-prepare is on, jobs at or above this priority get a tailored CV, cover letter and answers drafted for your review.">
              <NumberInput value={v.auto_prepare_min} min={0} max={100} className="w-[90px]" onChange={(x) => f.set({ auto_prepare_min: x ?? 0 })} aria-label="Auto-prepare threshold" />
            </SettingRow>
            <SettingRow title="…and match score at least" description="Priority includes relocation, sponsorship and salary value, so this keeps well-placed but poorly matched roles from being drafted automatically. You can still prepare any job by hand.">
              <NumberInput value={v.auto_prepare_min_match} min={0} max={100} className="w-[90px]" onChange={(x) => f.set({ auto_prepare_min_match: x ?? 0 })} aria-label="Auto-prepare minimum match score" />
            </SettingRow>
            <SettingRow title="Research companies at" description="Company research runs for jobs at or above this priority.">
              <NumberInput value={v.research_min} min={0} max={100} className="w-[90px]" onChange={(x) => f.set({ research_min: x ?? 0 })} aria-label="Research threshold" />
            </SettingRow>
          </FormGroup>
        </>
      )}
    </SectionForm>
  );
}

// --- Automation & policies ----------------------------------------------------------------------------------

export function AutomationSettings() {
  const f = useSectionForm("automation");
  const v = f.value;
  const num = (title: string, key: keyof NonNullable<typeof v>, description?: string, suffix?: string) =>
    v && (
      <SettingRow title={title} description={description}>
        <NumberInput value={v[key] as number} min={0} suffix={suffix} className="w-[110px]" onChange={(x) => f.set({ [key]: x ?? 0 })} aria-label={title} />
      </SettingRow>
    );
  return (
    <SectionForm form={f}>
      <Callout tone="accent" title="Submissions and sends always need your approval" className="mb-6">
        These switches control what the agents prepare on their own. No setting here lets Atlas Apply submit an application or send a message without you approving it in the Approval Center.
      </Callout>
      {v && (
        <>
          <FormGroup title="What agents do on their own">
            <SettingRow title="Qualify new jobs" description="Classify eligibility, sponsorship and relocation for every discovered job.">
              <Switch checked={v.auto_qualify} onCheckedChange={(x) => f.set({ auto_qualify: x })} aria-label="Auto qualify" />
            </SettingRow>
            <SettingRow title="Research companies" description="Build a dossier for companies behind high-priority jobs.">
              <Switch checked={v.auto_research} onCheckedChange={(x) => f.set({ auto_research: x })} aria-label="Auto research" />
            </SettingRow>
            <SettingRow title="Prepare applications" description="Draft tailored CV, cover letter and form answers for jobs above the auto-prepare threshold. Drafts wait for your review.">
              <Switch checked={v.auto_prepare_applications} onCheckedChange={(x) => f.set({ auto_prepare_applications: x })} aria-label="Auto prepare applications" />
            </SettingRow>
            <SettingRow title="Draft outreach" description="Draft personalized messages to relevant recruiters and hiring managers. Drafts wait for your review.">
              <Switch checked={v.auto_draft_outreach} onCheckedChange={(x) => f.set({ auto_draft_outreach: x })} aria-label="Auto draft outreach" />
            </SettingRow>
          </FormGroup>
          <FormGroup title="Submission">
            <SettingRow
              title="After you approve an application"
              description={v.submission_mode === "auto" ? "The application agent fills and submits the ATS form and captures evidence. If the portal shows a CAPTCHA or asks for an emailed code, it keeps the page open and hands it to you." : "Atlas Apply fills the form and stops before submitting; you click Submit in the window or the live view, and Atlas Apply records the confirmation."}
            >
              <Select
                className="w-[200px]"
                value={v.submission_mode}
                onValueChange={(x) => f.set({ submission_mode: x as "auto" | "assisted" })}
                options={[
                  { value: "auto", label: "Submit for me" },
                  { value: "assisted", label: "Assisted (I submit)" },
                ]}
              />
            </SettingRow>
            <SettingRow
              title="Window for portal checks"
              description="Submissions run in a minimized browser window on this Mac. When a portal shows a CAPTCHA or asks for an emailed code, the window comes to the front and you get a notification. Off: no window; use the live view in Atlas Apply instead."
            >
              <Switch checked={v.handoff_window} onCheckedChange={(x) => f.set({ handoff_window: x })} aria-label="Window for portal checks" />
            </SettingRow>
            <SettingRow
              title="Wait for you"
              description="How long a page with a check (or, in assisted mode, the filled form) stays open for you before Atlas Apply gives up and marks the application as needing you."
            >
              <NumberInput
                value={v.handoff_wait_minutes}
                min={1}
                max={20}
                suffix="min"
                className="w-[110px]"
                onChange={(x) => f.set({ handoff_wait_minutes: Math.min(20, Math.max(1, x ?? 15)) })}
                aria-label="Wait for you (minutes)"
              />
            </SettingRow>
            <SettingRow title="Cover letters">
              <Select
                className="w-[200px]"
                value={v.cover_letter_policy}
                onValueChange={(x) => f.set({ cover_letter_policy: x as typeof v.cover_letter_policy })}
                options={[
                  { value: "when_required", label: "Only when required" },
                  { value: "when_allowed", label: "Whenever the form allows" },
                  { value: "never", label: "Never" },
                ]}
              />
            </SettingRow>
          </FormGroup>
          <FormGroup title="Daily limits" description="Hard caps the orchestrator enforces across all agents.">
            {num("Applications prepared per day", "max_applications_prepared_per_day")}
            {num("Open applications per company", "max_auto_prepare_per_company", "Auto-prepare stops at this many open applications at one employer, so effort is spread across companies. You can still prepare more yourself.")}
            {num("High-competition applications per day", "max_high_competition_per_day", "Of the applications prepared automatically each day, at most this many for high or very-high competition jobs (household names, worldwide remote). The rest go to employers with fewer applicants.")}
            {num("Submissions per day", "max_submissions_per_day", "Approved applications beyond this wait until tomorrow.")}
            {num("Outreach drafts per day", "max_outreach_drafts_per_day")}
            {num("Outreach sends per day", "max_outreach_sends_per_day")}
          </FormGroup>
          <FormGroup title="Outreach etiquette">
            {num("Contacts per company", "max_contacts_per_company")}
            {num("Messages per company per 30 days", "max_outreach_per_company_per_30d")}
            <SettingRow title="Follow up after" description="Business days after the first message, one entry per follow-up.">
              <TagInput
                className="w-[220px]"
                value={v.follow_up_business_days.map(String)}
                onChange={(x) => f.set({ follow_up_business_days: x.map(Number).filter((n) => Number.isFinite(n) && n > 0) })}
                aria-label="Follow-up business days"
              />
            </SettingRow>
            {num("Maximum follow-ups", "max_follow_ups")}
            <SettingRow title="Send window (recipient local time)" description="Approved messages are held until this window in the recipient's time zone.">
              <HourRange value={v.send_outreach_window_local} onChange={(x) => f.set({ send_outreach_window_local: x })} label="Send window" />
            </SettingRow>
          </FormGroup>
        </>
      )}
    </SectionForm>
  );
}

// --- Schedules ----------------------------------------------------------------------------------------------

export function ScheduleSettings() {
  const f = useSectionForm("schedules");
  const v = f.value;
  const row = (title: string, key: keyof NonNullable<typeof v>, unit: string, description?: string) =>
    v && (
      <SettingRow title={title} description={description}>
        <NumberInput value={v[key]} min={1} suffix={unit} className="w-[120px]" onChange={(x) => f.set({ [key]: x ?? 1 })} aria-label={title} />
      </SettingRow>
    );
  return (
    <>
      <SectionForm form={f}>
        {v && (
          <FormGroup title="Intervals" description="How often each recurring job runs. Changes apply from the next run.">
            {row("Job discovery", "discovery_hours", "hours", "Scan all enabled sources for new postings.")}
            {row("Re-verify open jobs", "verify_hours", "hours", "Check that saved postings are still live.")}
            {row("Follow-up check", "followup_check_hours", "hours")}
            {row("Application status update", "status_update_hours", "hours")}
            {row("Inbox sync", "inbox_sync_minutes", "min", "Classify recruiter replies, rejections and interview invites.")}
            {row("Pipeline sweep", "pipeline_sweep_minutes", "min", "Move stalled work forward and retry transient failures.")}
            {row("Strategy report", "strategy_days", "days")}
            {row("Sponsor register refresh", "sponsor_register_days", "days", "UK and NL official visa-sponsor registers.")}
          </FormGroup>
        )}
      </SectionForm>
      <h2 className="mb-3 text-sm font-semibold text-fg">Scheduler status</h2>
      <SchedulesList />
    </>
  );
}

// --- Budgets & models ---------------------------------------------------------------------------------------

const EFFORTS: { value: Effort; label: string }[] = [
  { value: "low", label: "Low" },
  { value: "medium", label: "Medium" },
  { value: "high", label: "High" },
  { value: "xhigh", label: "Extra high" },
  { value: "max", label: "Max" },
];

export function BudgetSettings() {
  const f = useSectionForm("budgets");
  const m = useSectionForm("models");
  const choices = useQuery({ queryKey: qk.modelChoices, queryFn: api.settings.modelChoices, staleTime: 5 * 60_000 });
  const v = f.value;
  const mv = m.value;
  return (
    <>
      <SectionForm form={f}>
        {v && (
          <>
            <FormGroup title="LLM budget" description="When a budget is reached, agents pause new model calls until it resets. Spend is tracked per call in Agent activity → Costs. Through Claude Code these are API-equivalent estimates; your plan's own usage limit also applies.">
              <SettingRow title="Daily budget">
                <NumberInput value={v.daily_llm_usd} min={0} step={0.5} prefix="$" onChange={(x) => f.set({ daily_llm_usd: x ?? 0 })} aria-label="Daily LLM budget" />
              </SettingRow>
              <SettingRow title="Monthly budget">
                <NumberInput value={v.monthly_llm_usd} min={0} step={5} prefix="$" onChange={(x) => f.set({ monthly_llm_usd: x ?? 0 })} aria-label="Monthly LLM budget" />
              </SettingRow>
              <SettingRow title="AI job evaluations per day" description="Upper bound on jobs sent to Claude for full evaluation.">
                <NumberInput value={v.max_llm_jobs_per_day} min={0} onChange={(x) => f.set({ max_llm_jobs_per_day: x ?? 0 })} aria-label="Max LLM jobs per day" />
              </SettingRow>
              <SettingRow title="Web searches per day" description="Used by research and recruiter discovery.">
                <NumberInput value={v.daily_web_searches} min={0} onChange={(x) => f.set({ daily_web_searches: x ?? 0 })} aria-label="Daily web searches" />
              </SettingRow>
            </FormGroup>
            <FormGroup title="Per-agent daily caps" description={`The ${agentLabel("application")} cap is reserved: other agents pause before they would use the part of the daily budget it hasn't spent yet.`}>
              {CORE_AGENTS.map((a) => (
                <SettingRow key={a} title={agentLabel(a)}>
                  <NumberInput
                    value={v.per_agent_daily_usd[a] ?? null}
                    nullable
                    min={0}
                    step={0.25}
                    prefix="$"
                    className="w-[120px]"
                    onChange={(x) => {
                      const next = { ...v.per_agent_daily_usd };
                      if (x === null) delete next[a];
                      else next[a] = x;
                      f.set({ per_agent_daily_usd: next });
                    }}
                    aria-label={`${agentLabel(a)} daily cap`}
                  />
                </SettingRow>
              ))}
            </FormGroup>
          </>
        )}
      </SectionForm>
      <SectionForm form={m}>
        {mv && (
          <FormGroup title="Models" description="Which Claude model each agent uses, and how hard it thinks. Higher effort is more thorough and more expensive.">
            {CORE_AGENTS.map((a) => {
              const cur = mv.agents[a] ?? { model: "", effort: "medium" as Effort, max_tokens: 4096 };
              const set = (patch: Partial<typeof cur>) => m.set({ agents: { ...mv.agents, [a]: { ...cur, ...patch } } });
              const modelOptions = (choices.data ?? []).map((c) => ({ value: c.id, label: c.label }));
              if (cur.model && !modelOptions.some((o) => o.value === cur.model)) modelOptions.push({ value: cur.model, label: cur.model });
              const note = choices.data?.find((c) => c.id === cur.model)?.note;
              return (
                <SettingRow key={a} title={agentLabel(a)} description={note}>
                  <Select className="w-[200px]" value={cur.model} onValueChange={(x) => set({ model: x })} options={modelOptions} placeholder={choices.isLoading ? "Loading…" : "Choose a model"} aria-label={`${agentLabel(a)} model`} />
                  <Select className="w-[120px]" value={cur.effort} onValueChange={(x) => set({ effort: x as Effort })} options={EFFORTS} aria-label={`${agentLabel(a)} effort`} />
                  <NumberInput value={cur.max_tokens} min={256} step={256} suffix="tok" className="w-[110px]" onChange={(x) => set({ max_tokens: x ?? 4096 })} aria-label={`${agentLabel(a)} max tokens`} />
                </SettingRow>
              );
            })}
            <SettingRow title="Fall back to the server's model defaults" description="If a chosen model is unavailable, use the default configured on the server instead of failing the task.">
              <Switch checked={mv.use_server_fallbacks} onCheckedChange={(x) => m.set({ use_server_fallbacks: x })} aria-label="Use server fallbacks" />
            </SettingRow>
          </FormGroup>
        )}
      </SectionForm>
    </>
  );
}

// --- Notifications ------------------------------------------------------------------------------------------

export function NotificationSettings() {
  const f = useSectionForm("notifications");
  const v = f.value;
  return (
    <SectionForm form={f}>
      {v && (
        <>
          <FormGroup title="Channels" description={<>Telegram and email need their integrations set up first — see <Link to="/settings/integrations" className="text-accent-text hover:underline">Integrations</Link>.</>}>
            <SettingRow title="In-app">
              <Switch checked={v.in_app} onCheckedChange={(x) => f.set({ in_app: x })} aria-label="In-app notifications" />
            </SettingRow>
            <SettingRow title="Telegram">
              <Switch checked={v.telegram} onCheckedChange={(x) => f.set({ telegram: x })} aria-label="Telegram notifications" />
            </SettingRow>
            <SettingRow title="Email">
              <Switch checked={v.email} onCheckedChange={(x) => f.set({ email: x })} aria-label="Email notifications" />
            </SettingRow>
            <SettingRow title="Push to Telegram/email from" description="Lower-severity notifications stay in the app.">
              <Select className="w-[160px]" value={v.push_min_severity} onValueChange={(x) => f.set({ push_min_severity: x as typeof v.push_min_severity })} options={options(SEVERITY)} />
            </SettingRow>
          </FormGroup>
          <FormGroup title="What to tell you about">
            <SettingRow title="High-priority jobs" description="Notify when a newly scored job clears the priority threshold.">
              <Switch checked={v.notify_high_priority_jobs} onCheckedChange={(x) => f.set({ notify_high_priority_jobs: x })} aria-label="Notify high-priority jobs" />
            </SettingRow>
            {v.notify_high_priority_jobs && (
              <SettingRow title="Priority threshold">
                <NumberInput value={v.high_priority_job_min_priority} min={0} max={100} className="w-[90px]" onChange={(x) => f.set({ high_priority_job_min_priority: x ?? 0 })} aria-label="Notification priority threshold" />
              </SettingRow>
            )}
            <SettingRow title="Daily digest" description="One summary of new opportunities, pending approvals and replies.">
              <Switch checked={v.daily_digest} onCheckedChange={(x) => f.set({ daily_digest: x })} aria-label="Daily digest" />
            </SettingRow>
          </FormGroup>
          <FormGroup title="Quiet hours">
            <SettingRow title="Hold pushes overnight" description="Pakistan time. Urgent items still appear in the app immediately.">
              <Switch checked={v.quiet_hours_pkt !== null} onCheckedChange={(x) => f.set({ quiet_hours_pkt: x ? [0, 8] : null })} aria-label="Quiet hours" />
            </SettingRow>
            {v.quiet_hours_pkt && (
              <SettingRow title="From / to">
                <HourRange value={v.quiet_hours_pkt} onChange={(x) => f.set({ quiet_hours_pkt: x })} label="Quiet hours" />
              </SettingRow>
            )}
          </FormGroup>
        </>
      )}
    </SectionForm>
  );
}
