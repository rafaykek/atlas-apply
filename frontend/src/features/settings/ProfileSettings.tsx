import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileText, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { Badge, Button, Callout, ErrorState, Field, Input, RelativeTime, Select, SettingRow, Skeleton, StatusPill, Switch, Textarea } from "@/components/ui";
import { api } from "@/lib/api";
import { formatDate } from "@/lib/format";
import { qk } from "@/lib/queryKeys";
import type { ApplicationDefaults, CVData, Profile, ProfileData } from "@/lib/types";
import { FormGroup, SaveBar, TagInput, WideRow } from "./form";

const upper = (s: string) => s.toUpperCase();

function useProfileSave() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { data: ProfileData; reason: string }) => api.profile.put(v.data, v.reason),
    onSuccess: (p) => {
      qc.setQueryData(qk.profile, p);
      void qc.invalidateQueries({ queryKey: qk.profileRevisions });
      void qc.invalidateQueries({ queryKey: qk.system });
    },
    meta: { successMessage: "Profile saved" },
  });
}

export function ProfileSettings() {
  const profile = useQuery({ queryKey: qk.profile, queryFn: api.profile.get });
  if (profile.isLoading) {
    return (
      <div className="space-y-4">
        {Array.from({ length: 6 }, (_, i) => (
          <Skeleton key={i} className="h-10 w-full" />
        ))}
      </div>
    );
  }
  if (profile.error || !profile.data) return <ErrorState error={profile.error} what="your profile" onRetry={() => profile.refetch()} />;
  const p = profile.data;
  return (
    <div className="pb-16">
      <Callout tone="neutral" icon={<FileText />} className="mb-6" action={<Button asChild size="sm"><Link to="/documents">Master CV</Link></Button>}>
        Your profile is the single source of truth for every document and answer Atlas Apply writes. It's extracted from your master CV — agents can rephrase and select, never invent.
        <span className="ml-1 text-fg-3">Version {p.version} · updated <RelativeTime iso={p.updated_at} /></span>
      </Callout>
      <Confirmations profile={p} />
      <Basics key={`b${p.version}`} profile={p} />
      <Defaults key={`d${p.version}`} defaults={p.data.application_defaults} />
      <AnswerBank profile={p} />
      <Facts profile={p} />
      <Revisions />
    </div>
  );
}

function Confirmations({ profile }: { profile: Profile }) {
  const save = useProfileSave();
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const items = [...profile.data.confirmations].sort((a, b) => Number(Boolean(a.answer)) - Number(Boolean(b.answer)) || Number(b.blocking) - Number(a.blocking));
  if (items.length === 0) return null;
  const open = items.filter((c) => !c.answer).length;
  const submit = (id: string) => {
    const answer = (answers[id] ?? "").trim();
    if (!answer) return;
    const data: ProfileData = { ...profile.data, confirmations: profile.data.confirmations.map((c) => (c.id === id ? { ...c, answer } : c)) };
    save.mutate({ data, reason: "Answered profile confirmation" }, { onSuccess: () => setAnswers((s) => ({ ...s, [id]: "" })) });
  };
  return (
    <FormGroup title={open ? `Confirm a few facts (${open} open)` : "Confirmed facts"} description="Questions the profile agent couldn't answer from your CV. Blocking ones pause applications that need them.">
      {items.map((c) => (
        <div key={c.id} className="py-3.5">
          <div className="flex items-start justify-between gap-3">
            <div>
              <p className="text-sm font-medium text-fg">{c.question}</p>
              {c.why && <p className="mt-0.5 text-xs text-fg-3">{c.why}</p>}
            </div>
            {c.answer ? <StatusPill tone="good" label="Answered" /> : c.blocking ? <StatusPill tone="warn" label="Blocking" soft /> : <StatusPill tone="neutral" label="Open" />}
          </div>
          {c.answer ? (
            <p className="mt-1.5 text-sm text-fg-2">{c.answer}</p>
          ) : (
            <div className="mt-2 flex gap-2">
              <Input value={answers[c.id] ?? ""} onChange={(e) => setAnswers((s) => ({ ...s, [c.id]: e.target.value }))} onKeyDown={(e) => e.key === "Enter" && submit(c.id)} placeholder="Your answer" aria-label={c.question} />
              <Button size="md" variant="primary" disabled={!(answers[c.id] ?? "").trim()} loading={save.isPending} onClick={() => submit(c.id)}>
                Save
              </Button>
            </div>
          )}
        </div>
      ))}
    </FormGroup>
  );
}

function Basics({ profile }: { profile: Profile }) {
  const save = useProfileSave();
  const [b, setB] = useState<CVData["basics"]>(profile.data.cv.basics);
  const [summary, setSummary] = useState(profile.data.cv.summary);
  const dirty = JSON.stringify(b) !== JSON.stringify(profile.data.cv.basics) || summary !== profile.data.cv.summary;
  const set = (k: keyof CVData["basics"]) => (e: React.ChangeEvent<HTMLInputElement>) => setB((s) => ({ ...s, [k]: e.target.value }));
  return (
    <>
      <FormGroup title="Basics" description="Shown on every CV and used to fill application forms.">
        <div className="grid gap-4 py-4 sm:grid-cols-2">
          <Field label="Full name">
            <Input value={b.name} onChange={set("name")} />
          </Field>
          <Field label="Headline">
            <Input value={b.headline} onChange={set("headline")} />
          </Field>
          <Field label="Email">
            <Input type="email" value={b.email} onChange={set("email")} />
          </Field>
          <Field label="Phone">
            <Input value={b.phone} onChange={set("phone")} />
          </Field>
          <Field label="City">
            <Input value={b.city} onChange={set("city")} />
          </Field>
          <Field label="Country">
            <Input value={b.country} onChange={set("country")} />
          </Field>
          <Field label="Summary" className="sm:col-span-2">
            <Textarea value={summary} onChange={(e) => setSummary(e.target.value)} rows={4} />
          </Field>
          {b.links.length > 0 && (
            <div className="flex flex-wrap gap-2 sm:col-span-2">
              {b.links.map((l) => (
                <Badge key={l.url}>
                  {l.label}: {l.url.replace(/^https?:\/\//, "")}
                </Badge>
              ))}
            </div>
          )}
        </div>
      </FormGroup>
      <SaveBar
        dirty={dirty}
        saving={save.isPending}
        onReset={() => {
          setB(profile.data.cv.basics);
          setSummary(profile.data.cv.summary);
        }}
        onSave={() => save.mutate({ data: { ...profile.data, cv: { ...profile.data.cv, basics: b, summary } }, reason: "Edited basics in settings" })}
      />
    </>
  );
}

const TRI = [
  { value: "yes", label: "Yes" },
  { value: "no", label: "No" },
];
const tri = (v: boolean | null) => (v === null ? "" : v ? "yes" : "no");
const untri = (s: string) => (s === "" ? null : s === "yes");

function Defaults({ defaults }: { defaults: ApplicationDefaults }) {
  const qc = useQueryClient();
  const [d, setD] = useState(defaults);
  const dirty = JSON.stringify(d) !== JSON.stringify(defaults);
  const save = useMutation({
    mutationFn: () => api.profile.updateDefaults(d),
    onSuccess: (p) => qc.setQueryData(qk.profile, p),
    meta: { successMessage: "Application defaults saved" },
  });
  const set = <K extends keyof ApplicationDefaults>(k: K, v: ApplicationDefaults[K]) => setD((s) => ({ ...s, [k]: v }));
  const text = (k: "current_country" | "current_city" | "notice_period" | "earliest_start_date" | "salary_expectation_notes" | "eeo_default" | "pronouns" | "how_did_you_hear_default") =>
    (e: React.ChangeEvent<HTMLInputElement>) => set(k, e.target.value);
  return (
    <>
      <FormGroup title="Application defaults" description="Standard answers for application forms. Anything left blank is asked of you when a form needs it.">
        <div className="grid gap-4 py-4 sm:grid-cols-2">
          <Field label="Current country">
            <Input value={d.current_country} onChange={text("current_country")} />
          </Field>
          <Field label="Current city">
            <Input value={d.current_city} onChange={text("current_city")} />
          </Field>
          <Field label="Citizenships" hint="ISO codes">
            <TagInput value={d.citizenships ?? []} transform={upper} onChange={(v) => set("citizenships", v.length ? v : null)} aria-label="Citizenships" />
          </Field>
          <Field label="Work authorizations" hint="Countries you can already work in">
            <TagInput value={d.work_authorizations ?? []} transform={upper} onChange={(v) => set("work_authorizations", v.length ? v : null)} aria-label="Work authorizations" />
          </Field>
          <Field label="Need sponsorship outside Pakistan?">
            <Select value={tri(d.requires_sponsorship_outside_pakistan)} onValueChange={(v) => set("requires_sponsorship_outside_pakistan", untri(v))} options={TRI} allowEmpty emptyLabel="Ask me" />
          </Field>
          <Field label="Willing to relocate?">
            <Select value={tri(d.willing_to_relocate)} onValueChange={(v) => set("willing_to_relocate", untri(v))} options={TRI} allowEmpty emptyLabel="Ask me" />
          </Field>
          <Field label="Relocation countries" className="sm:col-span-2">
            <TagInput value={d.relocation_countries} transform={upper} onChange={(v) => set("relocation_countries", v)} aria-label="Relocation countries" />
          </Field>
          <Field label="Notice period">
            <Input value={d.notice_period ?? ""} onChange={text("notice_period")} placeholder="e.g. 1 month" />
          </Field>
          <Field label="Earliest start date">
            <Input value={d.earliest_start_date ?? ""} onChange={text("earliest_start_date")} placeholder="e.g. 2027-02-01" />
          </Field>
          <Field label="Salary expectation notes" className="sm:col-span-2">
            <Input value={d.salary_expectation_notes ?? ""} onChange={text("salary_expectation_notes")} />
          </Field>
          <Field label="EEO questions default">
            <Input value={d.eeo_default} onChange={text("eeo_default")} />
          </Field>
          <Field label="Pronouns">
            <Input value={d.pronouns ?? ""} onChange={text("pronouns")} />
          </Field>
          <Field label="“How did you hear about us?”" className="sm:col-span-2">
            <Input value={d.how_did_you_hear_default} onChange={text("how_did_you_hear_default")} />
          </Field>
        </div>
        <SettingRow title="Open to remote roles">
          <Switch checked={d.open_to_remote} onCheckedChange={(v) => set("open_to_remote", v)} aria-label="Open to remote" />
        </SettingRow>
      </FormGroup>
      <SaveBar dirty={dirty} saving={save.isPending} onReset={() => setD(defaults)} onSave={() => save.mutate()} />
    </>
  );
}

function AnswerBank({ profile }: { profile: Profile }) {
  const qc = useQueryClient();
  const [q, setQ] = useState("");
  const [a, setA] = useState("");
  const add = useMutation({
    mutationFn: () =>
      api.profile.addAnswer({
        key: q.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "").slice(0, 80) || `answer_${Date.now()}`,
        question: q.trim(),
        answer: a.trim(),
      }),
    onSuccess: (p) => {
      qc.setQueryData(qk.profile, p);
      setQ("");
      setA("");
    },
    meta: { successMessage: "Answer saved" },
  });
  const remove = useMutation({
    mutationFn: (key: string) => api.profile.deleteAnswer(key),
    onSuccess: (p) => qc.setQueryData(qk.profile, p),
    meta: { successMessage: "Answer removed" },
  });
  const bank = profile.data.answer_bank;
  return (
    <FormGroup title="Answer bank" description="Reusable answers to screening questions. Answers you give in the Approval Center are saved here when you choose to remember them.">
      {bank.length === 0 && <p className="py-4 text-sm text-fg-3">No saved answers yet.</p>}
      {bank.map((e) => (
        <div key={e.key} className="flex items-start justify-between gap-4 py-3">
          <div className="min-w-0">
            <p className="text-sm font-medium text-fg">{e.question}</p>
            <p className="mt-0.5 text-sm whitespace-pre-wrap text-fg-2">{e.answer}</p>
            <p className="mt-1 text-2xs text-fg-4">
              {e.source}
              {e.updated_at ? ` · ${formatDate(e.updated_at)}` : ""}
            </p>
          </div>
          <Button size="xs" variant="ghost" icon aria-label={`Delete answer: ${e.question}`} loading={remove.isPending && remove.variables === e.key} onClick={() => remove.mutate(e.key)}>
            <Trash2 />
          </Button>
        </div>
      ))}
      <WideRow title="Add an answer">
        <div className="grid gap-2">
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Question, e.g. Why do you want to relocate?" aria-label="Question" />
          <Textarea value={a} onChange={(e) => setA(e.target.value)} rows={3} placeholder="Answer" aria-label="Answer" />
          <div>
            <Button size="sm" leading={<Plus />} disabled={!q.trim() || !a.trim()} loading={add.isPending} onClick={() => add.mutate()}>
              Add answer
            </Button>
          </div>
        </div>
      </WideRow>
    </FormGroup>
  );
}

function Facts({ profile }: { profile: Profile }) {
  const [all, setAll] = useState(false);
  const facts = profile.data.facts;
  if (facts.length === 0) return null;
  const shown = all ? facts : facts.slice(0, 8);
  return (
    <FormGroup title={`Verified facts (${facts.length})`} description="Atomic statements extracted from your CV. Only facts marked usable can appear in generated documents.">
      {shown.map((f) => (
        <div key={f.id} className="flex items-start justify-between gap-4 py-2.5">
          <div className="min-w-0">
            <p className="text-sm text-fg">{f.text}</p>
            {(f.tags.length > 0 || f.source) && <p className="mt-0.5 text-2xs text-fg-4">{[f.source, ...f.tags].filter(Boolean).join(" · ")}</p>}
          </div>
          {!f.usable_in_documents && <StatusPill tone="muted" label="Not used in documents" />}
        </div>
      ))}
      {facts.length > 8 && (
        <div className="py-2">
          <Button size="xs" variant="link" onClick={() => setAll((s) => !s)}>
            {all ? "Show fewer" : `Show all ${facts.length}`}
          </Button>
        </div>
      )}
    </FormGroup>
  );
}

function Revisions() {
  const revs = useQuery({ queryKey: qk.profileRevisions, queryFn: api.profile.revisions });
  if (!revs.data || revs.data.length === 0) return null;
  return (
    <FormGroup title="Revision history">
      {revs.data.slice(0, 15).map((r) => (
        <div key={r.id} className="flex items-center justify-between gap-4 py-2 text-sm">
          <span className="min-w-0 truncate">
            <span className="tnum text-fg">v{r.version}</span>
            <span className="ml-2 text-fg-3">{r.reason ?? "Updated"}</span>
          </span>
          <span className="shrink-0 text-xs text-fg-3">
            {r.changed_by} · <RelativeTime iso={r.created_at} />
          </span>
        </div>
      ))}
    </FormGroup>
  );
}
