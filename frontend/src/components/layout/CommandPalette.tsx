import { useQuery } from "@tanstack/react-query";
import { Command } from "cmdk";
import { Building2, CornerDownLeft, Moon, Sun, Telescope, type LucideIcon } from "lucide-react";
import { useMemo, useState, type ReactNode } from "react";
import { useNavigate } from "react-router";
import * as RD from "@radix-ui/react-dialog";
import { Kbd, ScoreBar, Spinner } from "@/components/ui";
import { useDebounced } from "@/hooks/useDebounced";
import { useTheme } from "@/hooks/useTheme";
import { api } from "@/lib/api";
import { JOB_CATEGORY, meta } from "@/lib/enums";
import { useNavGroups } from "./Sidebar";

const SETTINGS_PAGES: { to: string; label: string; keywords: string }[] = [
  { to: "/settings/profile", label: "Settings · Profile & knowledge base", keywords: "cv facts answer bank defaults citizenship" },
  { to: "/settings/search", label: "Settings · Job search", keywords: "titles keywords countries seniority" },
  { to: "/settings/compensation", label: "Settings · Compensation", keywords: "salary minimum target" },
  { to: "/settings/scoring", label: "Settings · Scoring", keywords: "weights thresholds priority" },
  { to: "/settings/automation", label: "Settings · Automation & policies", keywords: "caps follow up submission mode cover letter" },
  { to: "/settings/schedules", label: "Settings · Schedules", keywords: "interval cron" },
  { to: "/settings/budgets", label: "Settings · Budgets & models", keywords: "llm cost model effort" },
  { to: "/settings/integrations", label: "Settings · Integrations", keywords: "claude anthropic smtp imap telegram hunter api key" },
  { to: "/settings/notifications", label: "Settings · Notifications", keywords: "telegram email digest quiet hours" },
  { to: "/settings/sources", label: "Settings · Sources", keywords: "job boards linkedin greenhouse lever" },
  { to: "/settings/security", label: "Settings · Security", keywords: "password audit log" },
];

function matches(text: string, q: string) {
  if (!q) return true;
  const hay = text.toLowerCase();
  return q
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .every((part) => hay.includes(part));
}

export function CommandPalette({ open, onOpenChange }: { open: boolean; onOpenChange: (v: boolean) => void }) {
  const navigate = useNavigate();
  const groups = useNavGroups();
  const { resolved, toggle } = useTheme();
  const [q, setQ] = useState("");
  const dq = useDebounced(q.trim(), 180);
  const searching = dq.length >= 2;

  const jobs = useQuery({
    queryKey: ["palette", "jobs", dq],
    queryFn: ({ signal }) => api.jobs.list({ q: dq, page_size: 6, sort: "priority", order: "desc" }, signal),
    enabled: open && searching,
    staleTime: 30_000,
    retry: false,
  });
  const companies = useQuery({
    queryKey: ["palette", "companies", dq],
    queryFn: ({ signal }) => api.companies.list({ q: dq, page_size: 5 }, signal),
    enabled: open && searching,
    staleTime: 30_000,
    retry: false,
  });

  const navItems = useMemo(
    () =>
      groups
        .flatMap((g) => g.items)
        .map((i) => ({ to: i.to, label: i.label, icon: i.icon, keywords: i.keywords ?? "" }))
        .filter((i) => matches(`${i.label} ${i.keywords}`, q)),
    [groups, q],
  );
  const settingsItems = useMemo(() => SETTINGS_PAGES.filter((s) => matches(`${s.label} ${s.keywords}`, q)), [q]);

  const go = (to: string) => {
    onOpenChange(false);
    setQ("");
    navigate(to);
  };

  const loading = searching && (jobs.isFetching || companies.isFetching);

  return (
    <Command.Dialog
      open={open}
      onOpenChange={(v) => {
        onOpenChange(v);
        if (!v) setQ("");
      }}
      label="Command menu"
      shouldFilter={false}
      loop
      overlayClassName="fixed inset-0 z-[80] animate-fade-in bg-overlay"
      contentClassName="fixed top-[14vh] left-1/2 z-[80] w-[calc(100vw-32px)] max-w-[620px] -translate-x-1/2 animate-pop-in overflow-hidden rounded-xl border border-line bg-surface shadow-pop focus:outline-none"
    >
      <RD.Title className="sr-only">Command menu</RD.Title>
      <RD.Description className="sr-only">Search jobs and companies, or jump to a page</RD.Description>
      <div className="flex items-center gap-2 border-b border-line px-4">
        <Command.Input
          value={q}
          onValueChange={setQ}
          placeholder="Search jobs, companies, or jump to…"
          className="h-12 flex-1 bg-transparent text-md text-fg outline-none placeholder:text-fg-4"
        />
        {loading && <Spinner className="size-3.5 text-fg-3" />}
        <Kbd>Esc</Kbd>
      </div>
      <Command.List className="max-h-[min(440px,60vh)] scroll-py-2 overflow-y-auto p-2">
        <Command.Empty className="px-3 py-10 text-center text-sm text-fg-3">
          {searching && loading ? "Searching…" : `No results for “${q}”`}
        </Command.Empty>

        {searching && (jobs.data?.items.length ?? 0) > 0 && (
          <Group heading="Jobs">
            {jobs.data!.items.map((j) => (
              <Item key={`job-${j.id}`} value={`job-${j.id}`} onSelect={() => go(`/jobs/${j.id}`)} icon={Telescope}>
                <span className="min-w-0 flex-1 truncate">
                  <span className="text-fg">{j.title}</span>
                  <span className="text-fg-3"> · {j.company_name}</span>
                </span>
                <span className="hidden text-xs text-fg-3 sm:inline">{meta(JOB_CATEGORY, j.category).label}</span>
                <ScoreBar score={j.priority_score} showBar={false} />
              </Item>
            ))}
          </Group>
        )}

        {searching && (companies.data?.items.length ?? 0) > 0 && (
          <Group heading="Companies">
            {companies.data!.items.map((c) => (
              <Item key={`co-${c.id}`} value={`co-${c.id}`} onSelect={() => go(`/companies/${c.id}`)} icon={Building2}>
                <span className="min-w-0 flex-1 truncate text-fg">{c.name}</span>
                <span className="tnum text-xs text-fg-3">
                  {c.open_jobs} open job{c.open_jobs === 1 ? "" : "s"}
                </span>
              </Item>
            ))}
          </Group>
        )}

        {navItems.length > 0 && (
          <Group heading="Go to">
            {navItems.map((n) => (
              <Item key={n.to} value={`nav-${n.to}`} onSelect={() => go(n.to)} icon={n.icon}>
                <span className="flex-1 text-fg">{n.label}</span>
              </Item>
            ))}
          </Group>
        )}

        {settingsItems.length > 0 && q && (
          <Group heading="Settings">
            {settingsItems.map((s) => (
              <Item key={s.to} value={`set-${s.to}`} onSelect={() => go(s.to)}>
                <span className="flex-1 text-fg">{s.label}</span>
              </Item>
            ))}
          </Group>
        )}

        {matches("toggle theme dark light mode appearance", q) && (
          <Group heading="Actions">
            <Item
              value="toggle-theme"
              onSelect={() => {
                toggle();
                onOpenChange(false);
              }}
              icon={resolved === "dark" ? Sun : Moon}
            >
              <span className="flex-1 text-fg">Switch to {resolved === "dark" ? "light" : "dark"} theme</span>
            </Item>
          </Group>
        )}
      </Command.List>
      <div className="flex items-center gap-3 border-t border-line bg-surface-2/60 px-4 py-2 text-2xs text-fg-3">
        <span className="inline-flex items-center gap-1">
          <Kbd>↑</Kbd>
          <Kbd>↓</Kbd> navigate
        </span>
        <span className="inline-flex items-center gap-1">
          <Kbd>
            <CornerDownLeft className="size-2.5" />
          </Kbd>{" "}
          open
        </span>
        <span className="ml-auto">Type 2+ characters to search jobs and companies</span>
      </div>
    </Command.Dialog>
  );
}

function Group({ heading, children }: { heading: string; children: ReactNode }) {
  return (
    <Command.Group
      heading={heading}
      className="mb-1 [&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:pt-2 [&_[cmdk-group-heading]]:pb-1 [&_[cmdk-group-heading]]:text-2xs [&_[cmdk-group-heading]]:font-medium [&_[cmdk-group-heading]]:text-fg-4"
    >
      {children}
    </Command.Group>
  );
}

function Item({ value, onSelect, icon: Icon, children }: { value: string; onSelect: () => void; icon?: LucideIcon; children: ReactNode }) {
  return (
    <Command.Item
      value={value}
      onSelect={onSelect}
      className="flex h-9 cursor-default items-center gap-2.5 rounded-md px-2 text-sm select-none data-[selected=true]:bg-surface-2"
    >
      {Icon ? <Icon className="size-4 shrink-0 text-fg-3" strokeWidth={1.75} /> : <span className="size-4 shrink-0" />}
      {children}
    </Command.Item>
  );
}
