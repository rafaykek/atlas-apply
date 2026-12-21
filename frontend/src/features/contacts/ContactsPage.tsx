import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Ban, Columns3, ExternalLink, Mail, MoreHorizontal, Pencil, Plus, Rows3, Send, Users } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router";
import { CRMStagePill, ContactStatusLabel, OutreachStatusPill } from "@/components/domain/labels";
import {
  Avatar,
  Badge,
  Button,
  Callout,
  ClearFilters,
  Count,
  DataTable,
  Dialog,
  Drawer,
  DrawerSection,
  EmptyState,
  ErrorState,
  ExternalA,
  Field,
  FilterSelect,
  Input,
  Menu,
  MenuContent,
  MenuItem,
  MenuLabel,
  MenuSeparator,
  MenuTrigger,
  Pagination,
  RelativeTime,
  SearchInput,
  SegmentedControl,
  Select,
  Skeleton,
  SkeletonText,
  StatusPill,
  Switch,
  Textarea,
  Toolbar,
  type Column,
} from "@/components/ui";
import { useDebounced } from "@/hooks/useDebounced";
import { useUrlState } from "@/hooks/useUrlState";
import { api, type Query } from "@/lib/api";
import { CHANNEL, CONTACT_ROLE, CONTACT_STATUS, CRM_STAGE, CRM_STAGES, meta, options } from "@/lib/enums";
import { formatNumber, formatPercent, hostname } from "@/lib/format";
import { qk } from "@/lib/queryKeys";
import type { ContactDetail, ContactPatch, ContactSummary } from "@/lib/types";
import { useEnqueue } from "@/features/shared/hooks";
import { CorrespondenceList } from "@/features/shared/review";

export default function ContactsPage() {
  const url = useUrlState();
  const view = url.get("view") === "table" ? "table" : "board";
  const contactId = Number(url.get("contact")) || null;
  const [adding, setAdding] = useState(false);
  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-wrap items-start justify-between gap-3 px-6 pt-5 pb-4">
        <div>
          <h1 className="text-lg font-semibold tracking-[-0.015em] text-fg">Recruiters & contacts</h1>
          <p className="mt-0.5 max-w-[760px] text-sm text-fg-3">
            People at target companies, how reachable they are, and where each conversation stands. Inferred emails are always marked unverified and never sent automatically.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <SegmentedControl
            value={view}
            onChange={(v) => url.set({ view: v === "board" ? null : v })}
            options={[
              { value: "board", label: "Board", icon: <Columns3 /> },
              { value: "table", label: "Table", icon: <Rows3 /> },
            ]}
          />
          <Button size="sm" leading={<Plus />} onClick={() => setAdding(true)}>
            Add contact
          </Button>
        </div>
      </div>
      <div className="min-h-0 flex-1 border-t border-line">{view === "board" ? <Board /> : <TableView />}</div>
      <ContactDrawer id={contactId} onClose={() => url.set({ contact: null }, { replace: false })} />
      <AddContactDialog open={adding} onOpenChange={setAdding} />
    </div>
  );
}

function useContactUpdate(id: number) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: ContactPatch) => api.contacts.update(id, body),
    onMutate: async (body) => {
      await qc.cancelQueries({ queryKey: qk.contactBoard });
      const prevBoard = qc.getQueryData(qk.contactBoard);
      if (body.crm_stage) {
        qc.setQueryData(qk.contactBoard, (old: unknown) => {
          const o = old as { columns: { stage: string; label: string; items: ContactSummary[] }[] } | undefined;
          if (!o) return old;
          const item = o.columns.flatMap((c) => c.items).find((c) => c.id === id);
          if (!item) return old;
          return {
            columns: o.columns.map((c) => ({
              ...c,
              items: c.stage === body.crm_stage ? [{ ...item, crm_stage: body.crm_stage! }, ...c.items.filter((x) => x.id !== id)] : c.items.filter((x) => x.id !== id),
            })),
          };
        });
      }
      return { prevBoard };
    },
    onError: (_e, _b, ctx) => ctx?.prevBoard && qc.setQueryData(qk.contactBoard, ctx.prevBoard),
    onSuccess: (d) => qc.setQueryData(qk.contact(id), d),
    onSettled: () => void qc.invalidateQueries({ queryKey: qk.contacts }),
  });
}

function StageMenu({ contact, trigger }: { contact: ContactSummary; trigger?: React.ReactNode }) {
  const update = useContactUpdate(contact.id);
  return (
    <Menu>
      <MenuTrigger asChild>
        {trigger ?? (
          <Button size="xs" variant="ghost" icon aria-label="Contact actions" onClick={(e) => e.stopPropagation()}>
            <MoreHorizontal />
          </Button>
        )}
      </MenuTrigger>
      <MenuContent align="end" className="max-h-[380px] w-[220px] overflow-y-auto">
        <MenuLabel>Move to stage</MenuLabel>
        {CRM_STAGES.filter((s) => s !== contact.crm_stage && s !== "do_not_contact").map((s) => (
          <MenuItem key={s} onSelect={() => update.mutate({ crm_stage: s })}>
            <StatusPill tone={CRM_STAGE[s].tone} label={CRM_STAGE[s].label} />
          </MenuItem>
        ))}
        <MenuSeparator />
        <MenuItem destructive={!contact.do_not_contact} icon={<Ban />} onSelect={() => update.mutate({ do_not_contact: !contact.do_not_contact })}>
          {contact.do_not_contact ? "Allow contact again" : "Do not contact"}
        </MenuItem>
      </MenuContent>
    </Menu>
  );
}

function Board() {
  const url = useUrlState();
  const { data, isLoading, error, refetch } = useQuery({ queryKey: qk.contactBoard, queryFn: api.contacts.board });
  if (error) return <ErrorState error={error} what="the contact board" onRetry={() => refetch()} />;
  if (isLoading) {
    return (
      <div className="flex gap-3 p-6">
        {[0, 1, 2, 3].map((i) => (
          <div key={i} className="w-[264px] space-y-2">
            <Skeleton className="h-5 w-24" />
            <Skeleton className="h-20 w-full rounded-lg" />
          </div>
        ))}
      </div>
    );
  }
  const total = (data?.columns ?? []).reduce((s, c) => s + c.items.length, 0);
  if (total === 0) {
    return (
      <EmptyState
        className="mt-6"
        icon={<Users />}
        title="No contacts yet"
        description="For high-priority companies, the recruiter discovery agent finds founders, engineering leaders and recruiters from public pages — with sources — and labels how each can be reached."
      />
    );
  }
  const columns = (data?.columns ?? []).filter((c) => c.items.length > 0 || !["closed", "do_not_contact", "referral_offered", "opportunity_received"].includes(c.stage));
  return (
    <div className="flex h-full gap-3 overflow-x-auto px-6 py-4">
      {columns.map((col) => (
        <section key={col.stage} className="flex w-[264px] shrink-0 flex-col rounded-lg bg-surface-2/60">
          <header className="flex items-center justify-between px-3 pt-2.5 pb-2">
            <CRMStagePill stage={col.stage} />
            <Count value={col.items.length} />
          </header>
          <ul className="min-h-0 flex-1 space-y-2 overflow-y-auto px-2 pb-2">
            {col.items.map((c) => (
              <li key={c.id}>
                <div
                  role="button"
                  tabIndex={0}
                  onClick={() => url.set({ contact: c.id }, { replace: false })}
                  onKeyDown={(e) => e.key === "Enter" && url.set({ contact: c.id }, { replace: false })}
                  className="rounded-md border border-line bg-surface p-2.5 shadow-[0_1px_1px_rgba(0,0,0,0.03)] transition-[border-color] hover:border-line-strong"
                >
                  <div className="flex items-start gap-2">
                    <Avatar name={c.name} />
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-sm font-medium text-fg">{c.name}</p>
                      <p className="truncate text-xs text-fg-3">{c.title ?? meta(CONTACT_ROLE, c.role_category).label}</p>
                      <p className="truncate text-xs text-fg-3">{c.company_name}</p>
                    </div>
                    <StageMenu contact={c} />
                  </div>
                  <div className="mt-2 flex items-center justify-between gap-2">
                    <ContactStatusLabel status={c.contact_status} />
                    {c.next_follow_up_at && <RelativeTime iso={c.next_follow_up_at} short className="text-2xs text-fg-3" />}
                  </div>
                </div>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}

function TableView() {
  const url = useUrlState();
  const [search, setSearch] = useState(url.get("q"));
  const dq = useDebounced(search, 300);
  const setUrl = url.set;
  const urlQ = url.get("q");
  useEffect(() => {
    if (dq !== urlQ) setUrl({ q: dq });
  }, [dq]); // eslint-disable-line react-hooks/exhaustive-deps
  const page = Number(url.get("page")) || 1;
  const query: Query = {
    q: url.get("q") || undefined,
    crm_stage: url.get("crm_stage") || undefined,
    role_category: url.get("role_category") || undefined,
    contact_status: url.get("contact_status") || undefined,
    page,
    page_size: 50,
  };
  const list = useQuery({ queryKey: qk.contactList(query), queryFn: ({ signal }) => api.contacts.list(query, signal), placeholderData: keepPreviousData });
  const columns: Column<ContactSummary>[] = useMemo(
    () => [
      {
        id: "name",
        header: "Name",
        minWidth: 220,
        cell: (c) => (
          <div className="flex items-center gap-2.5">
            <Avatar name={c.name} />
            <div className="min-w-0">
              <div className="truncate font-medium text-fg">{c.name}</div>
              <div className="truncate text-xs text-fg-3">{c.title ?? "—"}</div>
            </div>
          </div>
        ),
      },
      { id: "company", header: "Company", width: 180, cell: (c) => <span className="text-fg-2">{c.company_name ?? "—"}</span> },
      { id: "role", header: "Role", width: 160, hideBelow: "lg", cell: (c) => <span className="text-fg-2">{meta(CONTACT_ROLE, c.role_category).label}</span> },
      { id: "reach", header: "Reachability", width: 190, cell: (c) => <ContactStatusLabel status={c.contact_status} /> },
      { id: "stage", header: "Stage", width: 150, hideBelow: "md", cell: (c) => (c.do_not_contact ? <CRMStagePill stage="do_not_contact" /> : <CRMStagePill stage={c.crm_stage} />) },
      { id: "last", header: "Last contacted", align: "right", width: 120, hideBelow: "xl", cell: (c) => <RelativeTime iso={c.last_contacted_at} className="text-fg-3" /> },
      { id: "menu", header: "", width: 44, align: "right", cell: (c) => <StageMenu contact={c} /> },
    ],
    [],
  );
  return (
    <div className="flex h-full flex-col">
      <div className="px-6 py-3">
        <Toolbar>
          <SearchInput value={search} onChange={setSearch} placeholder="Search name, company…" className="w-[240px]" />
          <FilterSelect label="Stage" options={options(CRM_STAGE)} value={url.getList("crm_stage")} onChange={(v) => url.set({ crm_stage: v })} />
          <FilterSelect label="Role" options={options(CONTACT_ROLE)} value={url.getList("role_category")} onChange={(v) => url.set({ role_category: v })} />
          <FilterSelect label="Reachability" options={options(CONTACT_STATUS)} value={url.getList("contact_status")} onChange={(v) => url.set({ contact_status: v })} />
          <ClearFilters show={["q", "crm_stage", "role_category", "contact_status"].some((k) => url.get(k))} onClear={() => { setSearch(""); url.clear(["view"]); }} />
          {list.data && <span className="ml-auto tnum text-xs text-fg-3">{formatNumber(list.data.total)} contacts</span>}
        </Toolbar>
      </div>
      <div className="min-h-0 flex-1 overflow-auto border-t border-line bg-surface">
        {list.error && !list.data ? (
          <ErrorState error={list.error} what="contacts" onRetry={() => list.refetch()} />
        ) : (
          <DataTable
            columns={columns}
            rows={list.data?.items}
            rowKey={(c) => c.id}
            loading={list.isLoading}
            fetching={list.isFetching && !list.isLoading}
            onRowClick={(c) => url.set({ contact: c.id }, { replace: false })}
            activeKey={Number(url.get("contact")) || null}
            empty={<EmptyState icon={<Users />} title="No contacts match" description="Contacts are discovered for high-priority companies." />}
          />
        )}
      </div>
      {list.data && list.data.total > 0 && <Pagination page={page} pageSize={list.data.page_size} total={list.data.total} onPage={(n) => url.set({ page: n })} noun="contacts" />}
    </div>
  );
}

function ContactDrawer({ id, onClose }: { id: number | null; onClose: () => void }) {
  const { data: c, isLoading, error, refetch } = useQuery({ queryKey: qk.contact(id ?? 0), queryFn: () => api.contacts.get(id!), enabled: !!id });
  const [editing, setEditing] = useState(false);
  return (
    <Drawer
      open={id !== null}
      onOpenChange={(o) => !o && onClose()}
      title={c?.name ?? "Contact"}
      subtitle={c ? [c.title, c.company_name].filter(Boolean).join(" · ") : undefined}
      width={640}
      actions={
        c && (
          <Button size="sm" variant="ghost" leading={<Pencil />} onClick={() => setEditing(true)}>
            Edit
          </Button>
        )
      }
    >
      {isLoading ? (
        <div className="space-y-6 p-5">
          <SkeletonText lines={3} />
          <SkeletonText lines={4} />
        </div>
      ) : error || !c ? (
        <ErrorState error={error} what="this contact" onRetry={() => refetch()} />
      ) : (
        <ContactBody c={c} />
      )}
      {c && <EditContactDialog key={c.id} c={c} open={editing} onOpenChange={setEditing} />}
    </Drawer>
  );
}

function ContactBody({ c }: { c: ContactDetail }) {
  const update = useContactUpdate(c.id);
  const draft = useEnqueue(() => api.contacts.draftOutreach(c.id, { job_id: c.job_id ?? undefined }), {
    success: `Drafting outreach to ${c.name}`,
    invalidate: [qk.contact(c.id)],
  });
  const canDraft = !c.do_not_contact && c.contact_status !== "unavailable";
  return (
    <>
      <DrawerSection>
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="primary" size="sm" leading={<Send />} disabled={!canDraft} loading={draft.isPending} onClick={() => draft.mutate()}>
            Draft outreach
          </Button>
          <StageMenu
            contact={c}
            trigger={
              <Button size="sm" variant="secondary">
                Stage: {meta(CRM_STAGE, c.do_not_contact ? "do_not_contact" : c.crm_stage).label}
              </Button>
            }
          />
          <label className="ml-auto flex items-center gap-2 text-xs text-fg-2">
            <Switch checked={c.do_not_contact} onCheckedChange={(v) => update.mutate({ do_not_contact: v })} aria-label="Do not contact" />
            Do not contact
          </label>
        </div>
        {!canDraft && !c.do_not_contact && <p className="mt-2 text-xs text-fg-3">No contact route found — add an email or profile to draft outreach.</p>}
      </DrawerSection>

      <DrawerSection title="Reachability">
        <div className="space-y-3">
          <ContactStatusLabel status={c.contact_status} soft />
          {c.contact_status === "inferred_email" && (
            <Callout tone="warn">
              <span className="font-medium text-fg">{c.email}</span> was inferred from the company's email pattern — <strong>unverified</strong>. Atlas Apply never sends to inferred addresses automatically.
            </Callout>
          )}
          <dl className="grid grid-cols-1 gap-2 text-sm sm:grid-cols-2">
            {c.email && (
              <div>
                <dt className="text-xs text-fg-3">Email</dt>
                <dd className="flex items-center gap-1.5 text-fg">
                  <Mail className="size-3.5 text-fg-3" />
                  {c.email}
                </dd>
                {c.email_source && (
                  <dd className="mt-0.5 text-xs text-fg-3">
                    Source: {/^https?:/.test(c.email_source) ? <ExternalA href={c.email_source} /> : c.email_source}
                  </dd>
                )}
              </div>
            )}
            {c.linkedin_url && (
              <div>
                <dt className="text-xs text-fg-3">LinkedIn</dt>
                <dd>
                  <ExternalA href={c.linkedin_url}>Profile</ExternalA>
                </dd>
              </div>
            )}
            {c.profile_url && (
              <div>
                <dt className="text-xs text-fg-3">Public profile</dt>
                <dd>
                  <ExternalA href={c.profile_url}>{hostname(c.profile_url)}</ExternalA>
                </dd>
              </div>
            )}
            {c.confidence !== null && (
              <div>
                <dt className="text-xs text-fg-3">Identity confidence</dt>
                <dd className="tnum text-fg">{formatPercent(c.confidence)}</dd>
              </div>
            )}
          </dl>
        </div>
      </DrawerSection>

      {(c.relevance || c.outreach_strategy) && (
        <DrawerSection title="Why this person">
          {c.relevance && <p className="text-sm leading-[21px] text-fg-2">{c.relevance}</p>}
          {c.outreach_strategy && (
            <div className="mt-3 rounded-md border border-line px-3 py-2">
              <p className="text-xs text-fg-3">Recommended approach</p>
              <p className="mt-0.5 text-sm text-fg">{c.outreach_strategy}</p>
            </div>
          )}
        </DrawerSection>
      )}

      <DrawerSection title={`Outreach (${c.outreach.length})`}>
        {c.outreach.length === 0 ? (
          <p className="text-sm text-fg-3">No messages yet.</p>
        ) : (
          <ul className="divide-y divide-line rounded-lg border border-line">
            {c.outreach.map((o) => (
              <li key={o.id} className="flex items-center justify-between gap-3 px-3 py-2">
                <div className="min-w-0">
                  <p className="truncate text-sm text-fg">{o.subject ?? `${meta(CHANNEL, o.channel).label} message`}</p>
                  <p className="text-xs text-fg-3">
                    {meta(CHANNEL, o.channel).label} · <RelativeTime iso={o.sent_at ?? o.created_at} />
                  </p>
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
      </DrawerSection>

      <DrawerSection title="Correspondence">
        <CorrespondenceList items={c.correspondence} empty={<p className="text-sm text-fg-3">No emails exchanged yet.</p>} />
      </DrawerSection>

      {c.related_job_ids.length > 0 && (
        <DrawerSection title="Related jobs">
          <div className="flex flex-wrap gap-1.5">
            {c.related_job_ids.map((j) => (
              <Link key={j} to={`/jobs/${j}`} className="inline-flex">
                <Badge icon={<ExternalLink />}>Job #{j}</Badge>
              </Link>
            ))}
          </div>
        </DrawerSection>
      )}

      {c.sources.length > 0 && (
        <DrawerSection title="Sources">
          <ul className="space-y-2">
            {c.sources.map((s, i) => (
              <li key={i} className="text-sm">
                <ExternalA href={s.url} />
                {s.quote && <p className="mt-0.5 text-xs text-fg-3">“{s.quote}”</p>}
              </li>
            ))}
          </ul>
        </DrawerSection>
      )}

      {c.notes && (
        <DrawerSection title="Notes">
          <p className="text-sm whitespace-pre-wrap text-fg-2">{c.notes}</p>
        </DrawerSection>
      )}
    </>
  );
}

function EditContactDialog({ c, open, onOpenChange }: { c: ContactDetail; open: boolean; onOpenChange: (v: boolean) => void }) {
  const update = useContactUpdate(c.id);
  const [title, setTitle] = useState(c.title ?? "");
  const [email, setEmail] = useState(c.email ?? "");
  const [notes, setNotes] = useState(c.notes ?? "");
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={`Edit ${c.name}`}
      footer={
        <>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            variant="primary"
            loading={update.isPending}
            onClick={() =>
              update.mutate(
                { title: title || undefined, email: email && email !== c.email ? email : undefined, notes },
                { onSuccess: () => onOpenChange(false) },
              )
            }
          >
            Save
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <Field label="Title">
          <Input value={title} onChange={(e) => setTitle(e.target.value)} />
        </Field>
        <Field label="Email" hint="An address you add yourself is treated as verified.">
          <Input type="email" value={email} onChange={(e) => setEmail(e.target.value)} />
        </Field>
        <Field label="Notes">
          <Textarea value={notes} onChange={(e) => setNotes(e.target.value)} rows={4} />
        </Field>
      </div>
    </Dialog>
  );
}

function AddContactDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (v: boolean) => void }) {
  const qc = useQueryClient();
  const url = useUrlState();
  const companies = useQuery({ queryKey: qk.companyList({ sort: "name", page_size: 200 }), queryFn: () => api.companies.list({ sort: "name", page_size: 200 }), enabled: open });
  const [form, setForm] = useState({ company_id: "", name: "", title: "", role_category: "other", linkedin_url: "", email: "", notes: "" });
  const create = useMutation({
    mutationFn: () =>
      api.contacts.create({
        company_id: Number(form.company_id),
        name: form.name.trim(),
        title: form.title || undefined,
        role_category: form.role_category,
        linkedin_url: form.linkedin_url || undefined,
        email: form.email || undefined,
        notes: form.notes || undefined,
      }),
    onSuccess: (c) => {
      void qc.invalidateQueries({ queryKey: qk.contacts });
      onOpenChange(false);
      setForm({ company_id: "", name: "", title: "", role_category: "other", linkedin_url: "", email: "", notes: "" });
      url.set({ contact: c.id }, { replace: false });
    },
    meta: { successMessage: "Contact added" },
  });
  const set = (k: keyof typeof form) => (v: string) => setForm((f) => ({ ...f, [k]: v }));
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title="Add a contact"
      description="Someone you already know or found yourself. Emails you add are marked verified."
      footer={
        <>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button variant="primary" disabled={!form.company_id || !form.name.trim()} loading={create.isPending} onClick={() => create.mutate()}>
            Add contact
          </Button>
        </>
      }
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Company" className="sm:col-span-2">
          <Select
            value={form.company_id}
            onValueChange={set("company_id")}
            placeholder={companies.isLoading ? "Loading companies…" : "Choose a company"}
            options={(companies.data?.items ?? []).map((co) => ({ value: String(co.id), label: co.name }))}
          />
        </Field>
        <Field label="Name">
          <Input value={form.name} onChange={(e) => set("name")(e.target.value)} />
        </Field>
        <Field label="Title">
          <Input value={form.title} onChange={(e) => set("title")(e.target.value)} />
        </Field>
        <Field label="Role">
          <Select value={form.role_category} onValueChange={set("role_category")} options={options(CONTACT_ROLE)} />
        </Field>
        <Field label="Email">
          <Input type="email" value={form.email} onChange={(e) => set("email")(e.target.value)} />
        </Field>
        <Field label="LinkedIn URL" className="sm:col-span-2">
          <Input value={form.linkedin_url} onChange={(e) => set("linkedin_url")(e.target.value)} placeholder="https://www.linkedin.com/in/…" />
        </Field>
        <Field label="Notes" className="sm:col-span-2">
          <Textarea value={form.notes} onChange={(e) => set("notes")(e.target.value)} rows={3} />
        </Field>
      </div>
    </Dialog>
  );
}
