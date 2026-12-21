import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BookOpen, CheckCircle2, CircleAlert, Play, Plug, ScrollText, Trash2 } from "lucide-react";
import { useState } from "react";
import { Badge, Button, ConfirmDialog, DataTable, EmptyState, ErrorState, ExternalA, Field, Input, Pagination, RelativeTime, SearchInput, Skeleton, StatusPill, Switch, type Column } from "@/components/ui";
import { useEnqueue } from "@/features/shared/hooks";
import { useDebounced } from "@/hooks/useDebounced";
import { api, type Query } from "@/lib/api";
import { cn } from "@/lib/cn";
import { SOURCE_KIND } from "@/lib/enums";
import { formatDateTime, formatNumber } from "@/lib/format";
import { qk } from "@/lib/queryKeys";
import type { AuditEntry, Integration, SourceInfo } from "@/lib/types";
import { FormGroup } from "./form";

// --- Integrations -------------------------------------------------------------------------------------------

export function IntegrationsSettings() {
  const list = useQuery({ queryKey: qk.integrations, queryFn: api.integrations.list });
  if (list.isLoading) {
    return (
      <div className="space-y-4">
        {Array.from({ length: 4 }, (_, i) => (
          <Skeleton key={i} className="h-40 w-full" />
        ))}
      </div>
    );
  }
  if (list.error || !list.data) return <ErrorState error={list.error} what="integrations" onRetry={() => list.refetch()} />;
  return (
    <div className="space-y-4 pb-10">
      <p className="text-sm text-fg-3">Secrets are encrypted at rest and never shown again after saving — leave a secret field blank to keep the stored value.</p>
      {list.data.map((i) => (
        <IntegrationCard key={i.provider} i={i} />
      ))}
    </div>
  );
}

function integrationState(i: Integration): { tone: "good" | "crit" | "muted" | "warn"; label: string } {
  if (!i.configured) return { tone: "muted", label: "Not set up" };
  if (i.last_error || i.status === "error") return { tone: "crit", label: "Error" };
  if (!i.enabled) return { tone: "warn", label: "Disabled" };
  if (i.status === "ok" || i.status === "connected") return { tone: "good", label: "Connected" };
  return { tone: "good", label: "Configured" };
}

function IntegrationCard({ i }: { i: Integration }) {
  const qc = useQueryClient();
  const [values, setValues] = useState<Record<string, string>>(() => Object.fromEntries(i.fields.map((f) => [f.key, f.secret ? "" : (f.value ?? "")])));
  const [test, setTest] = useState<{ ok: boolean; message: string } | null>(null);
  const [confirmRemove, setConfirmRemove] = useState(false);
  const state = integrationState(i);
  const refresh = (next?: Integration) => {
    if (next) qc.setQueryData<Integration[]>(qk.integrations, (old) => old?.map((x) => (x.provider === next.provider ? next : x)));
    void qc.invalidateQueries({ queryKey: qk.integrations });
    void qc.invalidateQueries({ queryKey: qk.system });
  };
  const dirty = i.fields.some((f) => (f.secret ? values[f.key] !== "" : (values[f.key] ?? "") !== (f.value ?? "")));
  const missingRequired = i.fields.some((f) => f.required && !f.value && !values[f.key]);
  const save = useMutation({
    mutationFn: (enabled?: boolean) => {
      const body: Record<string, string> = {};
      for (const f of i.fields) {
        const v = values[f.key] ?? "";
        if (f.secret && v === "") continue; // blank secret = keep existing
        body[f.key] = v;
      }
      return api.integrations.update(i.provider, { values: body, enabled });
    },
    onSuccess: (next) => {
      refresh(next);
      setValues(Object.fromEntries(next.fields.map((f) => [f.key, f.secret ? "" : (f.value ?? "")])));
      setTest(null);
    },
    meta: { successMessage: `${i.label} saved` },
  });
  const runTest = useMutation({
    mutationFn: () => api.integrations.test(i.provider),
    onSuccess: (r) => {
      setTest(r);
      refresh();
    },
  });
  const remove = useMutation({
    mutationFn: () => api.integrations.remove(i.provider),
    onSuccess: () => {
      setConfirmRemove(false);
      refresh();
      setValues(Object.fromEntries(i.fields.map((f) => [f.key, ""])));
    },
    meta: { successMessage: `${i.label} removed` },
  });

  return (
    <section className="rounded-lg border border-line bg-surface">
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-line px-4 py-3.5 sm:flex-nowrap">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2.5">
            <h2 className="text-sm font-semibold text-fg">{i.label}</h2>
            <StatusPill tone={state.tone} label={state.label} />
            {i.source === "env" && <Badge>From server environment</Badge>}
            {i.source === "claude_code" && <Badge>Via Claude Code on this machine</Badge>}
            {i.source === "ant_profile" && <Badge>Via ant sign-in</Badge>}
          </div>
          <p className="mt-0.5 max-w-[640px] text-xs text-fg-3">{i.description}</p>
          {i.required_for.length > 0 && (
            <p className="mt-2 flex flex-wrap items-center gap-1.5 text-xs text-fg-3">
              <span>Unlocks</span>
              {i.required_for.map((r) => (
                <Badge key={r}>{r}</Badge>
              ))}
            </p>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-3">
          {i.docs_url && (
            <ExternalA href={i.docs_url} className="inline-flex items-center gap-1 text-xs">
              <BookOpen className="size-3.5" /> Setup guide
            </ExternalA>
          )}
          {i.configured && (
            <label className="flex items-center gap-2 text-xs text-fg-3">
              Enabled
              <Switch checked={i.enabled} disabled={save.isPending} onCheckedChange={(v) => save.mutate(v)} aria-label={`Enable ${i.label}`} />
            </label>
          )}
        </div>
      </header>
      {i.fields.length > 0 && (
      <div className="grid gap-4 px-4 py-4 sm:grid-cols-2">
        {i.fields.map((f) => (
          <Field
            key={f.key}
            label={
              <>
                {f.label}
                {f.required && <span className="ml-0.5 text-fg-4">*</span>}
              </>
            }
            hint={f.secret && f.value ? `Saved: ${f.value}` : undefined}
          >
            <Input
              type={f.secret ? "password" : "text"}
              autoComplete="off"
              spellCheck={false}
              value={values[f.key] ?? ""}
              placeholder={f.secret && f.value ? "Leave blank to keep the saved value" : (f.placeholder ?? "")}
              onChange={(e) => setValues((s) => ({ ...s, [f.key]: e.target.value }))}
              className="font-mono"
            />
          </Field>
        ))}
      </div>
      )}
      {(test || i.last_error) && (
        <div className="px-4 pb-3">
          {test ? (
            <p className={cn("flex items-start gap-2 rounded-md border px-3 py-2 text-xs", test.ok ? "border-good/30 bg-good-soft text-good-text" : "border-crit/30 bg-crit-soft text-crit-text")}>
              {test.ok ? <CheckCircle2 className="mt-px size-3.5 shrink-0" /> : <CircleAlert className="mt-px size-3.5 shrink-0" />}
              {test.message}
            </p>
          ) : (
            <p className="flex items-start gap-2 rounded-md border border-crit/30 bg-crit-soft px-3 py-2 text-xs text-crit-text">
              <CircleAlert className="mt-px size-3.5 shrink-0" />
              {i.last_error}
            </p>
          )}
        </div>
      )}
      <footer className="flex flex-wrap items-center justify-between gap-3 border-t border-line px-4 py-2.5">
        <span className="text-xs text-fg-3">{i.last_checked_at ? <>Last checked <RelativeTime iso={i.last_checked_at} /></> : i.configured ? "Not tested yet" : " "}</span>
        <div className="flex items-center gap-2">
          {i.configured && i.source === "dashboard" && (
            <Button size="sm" variant="ghost" leading={<Trash2 />} onClick={() => setConfirmRemove(true)}>
              Remove
            </Button>
          )}
          {i.configured && (
            <Button size="sm" variant="secondary" loading={runTest.isPending} disabled={dirty} onClick={() => runTest.mutate()}>
              Test connection
            </Button>
          )}
          <Button size="sm" variant="primary" disabled={!dirty || missingRequired} loading={save.isPending} onClick={() => save.mutate(i.configured ? undefined : true)}>
            {i.configured ? "Save" : "Save & enable"}
          </Button>
        </div>
      </footer>
      <ConfirmDialog
        open={confirmRemove}
        onOpenChange={setConfirmRemove}
        title={`Remove ${i.label}?`}
        description={`The stored credentials are deleted. ${i.required_for.length ? `This stops: ${i.required_for.join(", ")}.` : ""}`}
        confirmLabel="Remove"
        confirmVariant="danger-solid"
        loading={remove.isPending}
        onConfirm={() => remove.mutate()}
      />
    </section>
  );
}

// --- Sources ------------------------------------------------------------------------------------------------

export function SourcesSettings() {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: qk.sources, queryFn: api.sources.list });
  const toggle = useMutation({
    mutationFn: (v: { name: string; enabled: boolean }) => api.sources.update(v.name, { enabled: v.enabled }),
    onMutate: (v) => qc.setQueryData<SourceInfo[]>(qk.sources, (old) => old?.map((s) => (s.name === v.name ? { ...s, enabled: v.enabled } : s))),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.sources });
      void qc.invalidateQueries({ queryKey: qk.settings });
    },
  });
  const run = useEnqueue((name: string) => api.sources.run(name), { success: "Source scan started", invalidate: [qk.sources] });
  if (list.isLoading) return <Skeleton className="h-64 w-full" />;
  if (list.error || !list.data) return <ErrorState error={list.error} what="job sources" onRetry={() => list.refetch()} />;
  if (list.data.length === 0) return <EmptyState icon={<Plug />} title="No sources registered" description="Job sources are registered by the discovery agent on startup." />;
  return (
    <FormGroup title="Job sources" description="Only official APIs, public ATS boards, feeds and email alerts — no scraping of sites that forbid it. Disabled sources are skipped by discovery.">
      {list.data.map((s) => {
        const r = s.last_run;
        return (
          <div key={s.name} className="flex flex-wrap items-start justify-between gap-4 py-3.5">
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-sm font-medium text-fg">{s.label}</span>
                <Badge>{SOURCE_KIND[s.kind] ?? s.kind}</Badge>
                {s.requires && <span className="text-2xs text-fg-3">Requires {s.requires}</span>}
              </div>
              <p className="mt-0.5 text-xs text-fg-3">{s.description}</p>
              {s.compliance_note && <p className="mt-1 text-2xs text-fg-4">{s.compliance_note}</p>}
              <p className="mt-1.5 tnum text-xs text-fg-3">
                {formatNumber(s.jobs_total)} jobs · {formatNumber(s.jobs_relevant)} relevant
                {r && (
                  <>
                    {" · last run "}
                    <RelativeTime iso={r.started_at} />
                    {` — ${r.status}, ${formatNumber(r.fetched)} fetched, ${formatNumber(r.new)} new`}
                    {r.errors.length > 0 && <span className="text-crit-text">, {r.errors.length} errors</span>}
                  </>
                )}
              </p>
            </div>
            <div className="flex items-center gap-3">
              <Button size="xs" variant="ghost" leading={<Play />} disabled={!s.enabled} loading={run.isPending && run.variables === s.name} onClick={() => run.mutate(s.name)}>
                Run now
              </Button>
              <Switch checked={s.enabled} onCheckedChange={(v) => toggle.mutate({ name: s.name, enabled: v })} aria-label={`Enable ${s.label}`} />
            </div>
          </div>
        );
      })}
    </FormGroup>
  );
}

// --- Security -----------------------------------------------------------------------------------------------

export function SecuritySettings() {
  return (
    <div className="pb-10">
      <ChangePassword />
      <AuditLog />
    </div>
  );
}

function ChangePassword() {
  const [cur, setCur] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const change = useMutation({
    mutationFn: () => api.auth.changePassword({ current_password: cur, new_password: next }),
    onSuccess: () => {
      setCur("");
      setNext("");
      setConfirm("");
    },
    meta: { successMessage: "Password changed" },
  });
  const tooShort = next.length > 0 && next.length < 10;
  const mismatch = confirm.length > 0 && confirm !== next;
  return (
    <FormGroup title="Password" description="At least 10 characters. Other sessions stay signed in until they expire.">
      <form
        className="grid max-w-[420px] gap-3 py-4"
        onSubmit={(e) => {
          e.preventDefault();
          if (!tooShort && !mismatch && cur && next) change.mutate();
        }}
      >
        <Field label="Current password">
          <Input type="password" autoComplete="current-password" value={cur} onChange={(e) => setCur(e.target.value)} />
        </Field>
        <Field label="New password" error={tooShort ? "Use at least 10 characters." : undefined}>
          <Input type="password" autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} />
        </Field>
        <Field label="Confirm new password" error={mismatch ? "Passwords don't match." : undefined}>
          <Input type="password" autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} />
        </Field>
        <div>
          <Button type="submit" size="sm" variant="primary" disabled={!cur || next.length < 10 || confirm !== next} loading={change.isPending}>
            Change password
          </Button>
        </div>
      </form>
    </FormGroup>
  );
}

function AuditLog() {
  const [action, setAction] = useState("");
  const dq = useDebounced(action, 300);
  const [page, setPage] = useState(1);
  const query: Query = { action: dq || undefined, page, page_size: 50 };
  const list = useQuery({ queryKey: qk.audit(query), queryFn: () => api.audit(query), placeholderData: keepPreviousData });
  const columns: Column<AuditEntry>[] = [
    { id: "ts", header: "Time", width: 170, cell: (e) => <span className="tnum text-fg-2">{formatDateTime(e.ts)}</span> },
    { id: "actor", header: "Actor", width: 110, cell: (e) => <span className="text-fg-2">{e.actor}</span> },
    { id: "action", header: "Action", width: 200, cell: (e) => <span className="font-mono text-xs text-fg">{e.action}</span> },
    { id: "entity", header: "Subject", width: 130, hideBelow: "md", cell: (e) => <span className="text-fg-3">{e.entity_type ? `${e.entity_type} #${e.entity_id ?? "—"}` : "—"}</span> },
    {
      id: "details",
      header: "Details",
      minWidth: 200,
      hideBelow: "lg",
      cell: (e) => {
        const s = Object.keys(e.details ?? {}).length ? JSON.stringify(e.details) : "";
        return (
          <span className="block max-w-[360px] truncate font-mono text-2xs text-fg-3" title={s}>
            {s || "—"}
          </span>
        );
      },
    },
    { id: "ip", header: "IP", width: 120, hideBelow: "xl", cell: (e) => <span className="tnum text-fg-3">{e.ip ?? "—"}</span> },
  ];
  return (
    <section>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-fg">Audit log</h2>
          <p className="mt-0.5 text-xs text-fg-3">Every sign-in, approval, submission, send and settings change. Secret values are never recorded — only which fields changed.</p>
        </div>
        <SearchInput
          value={action}
          onChange={(v) => {
            setAction(v);
            setPage(1);
          }}
          placeholder="Filter by action…"
          className="w-[220px]"
        />
      </div>
      <div className="mt-3 overflow-hidden rounded-lg border border-line bg-surface">
        {list.error && !list.data ? (
          <ErrorState error={list.error} what="the audit log" onRetry={() => list.refetch()} />
        ) : (
          <DataTable
            columns={columns}
            rows={list.data?.items}
            rowKey={(e) => e.id}
            loading={list.isLoading}
            fetching={list.isFetching && !list.isLoading}
            gutter="tight"
            empty={<EmptyState icon={<ScrollText />} title="No audit entries" description="Security-relevant actions are recorded here." />}
          />
        )}
        {list.data && list.data.total > list.data.page_size && <Pagination page={page} pageSize={list.data.page_size} total={list.data.total} onPage={setPage} noun="entries" />}
      </div>
    </section>
  );
}
