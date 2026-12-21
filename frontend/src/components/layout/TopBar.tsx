import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  Bell,
  CheckCheck,
  Keyboard,
  LogOut,
  Menu as MenuIcon,
  Monitor,
  Moon,
  Search,
  Settings,
  Shield,
  Sun,
} from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router";
import { useNotifications, useSystemStatus } from "@/app/queries";
import {
  Button,
  Dot,
  Kbd,
  Menu,
  MenuContent,
  MenuItem,
  MenuLabel,
  MenuRadioGroup,
  MenuRadioItem,
  MenuSeparator,
  MenuSub,
  MenuSubContent,
  MenuSubTrigger,
  MenuTrigger,
  Popover,
  PopoverContent,
  PopoverTrigger,
  RelativeTime,
  Skeleton,
  Tooltip,
  modKey,
} from "@/components/ui";
import { useMe } from "@/features/auth/AuthGate";
import { useTheme, type ThemePref } from "@/hooks/useTheme";
import { api } from "@/lib/api";
import { cn } from "@/lib/cn";
import { SEVERITY, humanize, meta, type Tone } from "@/lib/enums";
import { formatNumber } from "@/lib/format";
import { qk } from "@/lib/queryKeys";
import type { Notification } from "@/lib/types";

export function TopBar({
  onOpenPalette,
  onOpenNav,
  onOpenShortcuts,
}: {
  onOpenPalette: () => void;
  onOpenNav: () => void;
  onOpenShortcuts: () => void;
}) {
  return (
    <header className="flex h-12 shrink-0 items-center gap-2 border-b border-line bg-bg/80 px-3 backdrop-blur-[6px] sm:px-4">
      <Button variant="ghost" size="sm" icon aria-label="Open navigation" className="lg:hidden" onClick={onOpenNav}>
        <MenuIcon />
      </Button>
      <button
        type="button"
        onClick={onOpenPalette}
        className="group flex h-7 w-full max-w-[380px] items-center gap-2 rounded-md border border-line bg-surface px-2.5 text-sm text-fg-3 shadow-[0_1px_1px_rgba(0,0,0,0.02)] transition-colors hover:border-line-strong hover:text-fg-2"
      >
        <Search className="size-3.5" />
        <span className="flex-1 truncate text-left">Search jobs, companies, pages…</span>
        <span className="hidden items-center gap-0.5 sm:flex">
          <Kbd>{modKey}</Kbd>
          <Kbd>K</Kbd>
        </span>
      </button>
      <div className="ml-auto flex items-center gap-1">
        <SystemStatusPill />
        <NotificationsButton />
        <ThemeToggle />
        <UserMenu onOpenShortcuts={onOpenShortcuts} />
      </div>
    </header>
  );
}

// --- system status --------------------------------------------------------------------------------

function SystemStatusPill() {
  const { data, isLoading, isError } = useSystemStatus();
  const navigate = useNavigate();
  if (isLoading) return <Skeleton className="mr-1 h-6 w-24 rounded-full" />;
  let tone: Tone = "good";
  let label = "Operational";
  if (isError || !data) {
    tone = "crit";
    label = "API unreachable";
  } else if (!data.worker.alive) {
    tone = "serious";
    label = "Worker offline";
  } else if (!data.llm_configured) {
    tone = "warn";
    label = "Claude not configured";
  } else if (Object.keys(data.module_errors ?? {}).length > 0) {
    tone = "warn";
    label = "Degraded";
  }
  const errors = Object.entries(data?.module_errors ?? {});
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          className="mr-1 hidden h-7 items-center gap-2 rounded-full border border-line bg-surface px-2.5 text-xs font-medium text-fg-2 transition-colors hover:bg-surface-2 hover:text-fg data-[state=open]:bg-surface-2 md:inline-flex"
        >
          <Dot tone={tone} />
          {label}
          {data?.submission_dry_run && (
            <span className="rounded-sm bg-warn-soft px-1 text-2xs font-semibold text-warn-text">DRY RUN</span>
          )}
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-[320px] p-0">
        <div className="border-b border-line px-3.5 py-2.5">
          <p className="text-sm font-semibold text-fg">System status</p>
          <p className="text-xs text-fg-3">
            {data ? `${humanize(data.environment)} · ${data.database === "postgresql" ? "PostgreSQL" : "SQLite"}` : "No data"}
          </p>
        </div>
        {data && (
          <div className="space-y-2.5 px-3.5 py-3 text-sm">
            <StatusRow
              tone={data.worker.alive ? "good" : "serious"}
              label="Background worker"
              value={
                data.worker.alive ? (
                  <>
                    Alive{data.worker.age_seconds !== undefined ? ` · beat ${data.worker.age_seconds}s ago` : ""}
                  </>
                ) : (
                  "Not running — agents are paused"
                )
              }
            />
            <StatusRow
              tone={data.llm_configured ? "good" : "warn"}
              label="Claude"
              value={data.llm_configured ? "Configured" : "Not configured — AI features paused"}
            />
            <StatusRow
              tone={data.submission_dry_run ? "warn" : "neutral"}
              label="Submissions"
              value={data.submission_dry_run ? "Dry run: forms are filled, never submitted" : "Live (always after your approval)"}
            />
            <div className="grid grid-cols-5 gap-1 rounded-md border border-line bg-surface-2/60 p-2 text-center">
              {(["queued", "running", "succeeded", "dead", "cancelled"] as const).map((k) => (
                <div key={k}>
                  <div className="tnum text-sm font-medium text-fg">{formatNumber(data.queue[k] ?? 0)}</div>
                  <div className="text-2xs text-fg-3">{k === "dead" ? "failed" : k}</div>
                </div>
              ))}
            </div>
            {Object.keys(data.integrations ?? {}).length > 0 && (
              <div className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-fg-3">
                {Object.entries(data.integrations).map(([k, v]) => (
                  <span key={k} className="inline-flex items-center gap-1.5">
                    <Dot tone={v === "ok" ? "good" : v === "error" ? "crit" : "muted"} />
                    {humanize(k)}
                  </span>
                ))}
              </div>
            )}
            {errors.length > 0 && (
              <div className="rounded-md bg-warn-soft p-2 text-xs text-warn-text">
                <p className="font-medium">{errors.length} module{errors.length === 1 ? "" : "s"} failed to load</p>
                <ul className="mt-1 space-y-0.5 font-mono text-[10.5px] break-all opacity-90">
                  {errors.slice(0, 4).map(([k]) => (
                    <li key={k}>{k}</li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        )}
        <div className="border-t border-line px-3.5 py-2">
          <button className="text-xs text-accent-text hover:underline" onClick={() => navigate("/activity")}>
            Open agent activity →
          </button>
        </div>
      </PopoverContent>
    </Popover>
  );
}

function StatusRow({ tone, label, value }: { tone: Tone; label: string; value: React.ReactNode }) {
  return (
    <div className="flex items-start gap-2">
      <Dot tone={tone} className="mt-[7px]" />
      <div className="min-w-0">
        <div className="text-sm text-fg">{label}</div>
        <div className="text-xs text-fg-3">{value}</div>
      </div>
    </div>
  );
}

// --- notifications ------------------------------------------------------------------------------

function NotificationsButton() {
  const { data, isLoading, isError } = useNotifications();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const markRead = useMutation({
    mutationFn: (id: number) => api.notifications.read(id),
    meta: { silentError: true },
    onMutate: async (id) => {
      await qc.cancelQueries({ queryKey: qk.notifications });
      const prev = qc.getQueryData<typeof data>(qk.notifications);
      if (prev) {
        qc.setQueryData(qk.notifications, {
          items: prev.items.map((n) => (n.id === id ? { ...n, read_at: n.read_at ?? new Date().toISOString() } : n)),
          unread: Math.max(0, prev.unread - (prev.items.find((n) => n.id === id && !n.read_at) ? 1 : 0)),
        });
      }
      return { prev };
    },
    onError: (_e, _id, ctx) => ctx?.prev && qc.setQueryData(qk.notifications, ctx.prev),
    onSettled: () => qc.invalidateQueries({ queryKey: qk.notifications }),
  });
  const readAll = useMutation({
    mutationFn: api.notifications.readAll,
    onSuccess: () => qc.invalidateQueries({ queryKey: qk.notifications }),
  });
  const unread = data?.unread ?? 0;

  const openItem = (n: Notification) => {
    if (!n.read_at) markRead.mutate(n.id);
    if (n.action_url) {
      setOpen(false);
      if (/^https?:/.test(n.action_url)) window.open(n.action_url, "_blank", "noopener");
      else navigate(n.action_url);
    }
  };

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <Tooltip content="Notifications">
        <PopoverTrigger asChild>
          <Button variant="ghost" size="sm" icon aria-label={`Notifications${unread ? `, ${unread} unread` : ""}`} className="relative">
            <Bell />
            {unread > 0 && (
              <span className="tnum absolute -top-0.5 -right-0.5 flex h-[15px] min-w-[15px] items-center justify-center rounded-full bg-accent px-1 text-[9.5px] leading-none font-semibold text-accent-fg ring-2 ring-bg">
                {unread > 99 ? "99+" : unread}
              </span>
            )}
          </Button>
        </PopoverTrigger>
      </Tooltip>
      <PopoverContent align="end" className="flex max-h-[min(560px,80vh)] w-[380px] flex-col p-0">
        <div className="flex items-center justify-between border-b border-line px-3.5 py-2.5">
          <p className="text-sm font-semibold text-fg">
            Notifications {unread > 0 && <span className="tnum font-normal text-fg-3">· {unread} unread</span>}
          </p>
          <Button variant="ghost" size="xs" leading={<CheckCheck />} disabled={unread === 0} loading={readAll.isPending} onClick={() => readAll.mutate()}>
            Mark all read
          </Button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto">
          {isLoading && (
            <div className="space-y-3 p-3.5">
              {[0, 1, 2].map((i) => (
                <div key={i} className="space-y-1.5">
                  <Skeleton className="h-3 w-2/3" />
                  <Skeleton className="h-3 w-full" />
                </div>
              ))}
            </div>
          )}
          {isError && <p className="px-3.5 py-8 text-center text-sm text-fg-3">Notifications aren't available yet.</p>}
          {data && data.items.length === 0 && (
            <div className="px-6 py-10 text-center">
              <p className="text-sm font-medium text-fg">You're all caught up</p>
              <p className="mt-1 text-xs text-fg-3">
                Atlas Apply notifies you about high-priority jobs, items ready for approval, replies and anything that needs your
                action.
              </p>
            </div>
          )}
          {data?.items.map((n) => {
            const sev = meta(SEVERITY, n.severity);
            return (
              <button
                key={n.id}
                type="button"
                onClick={() => openItem(n)}
                className={cn(
                  "flex w-full items-start gap-2.5 border-b border-line px-3.5 py-2.5 text-left transition-colors last:border-b-0 hover:bg-surface-2",
                  !n.read_at && "bg-accent-soft/40",
                )}
              >
                <Dot tone={n.read_at ? "muted" : sev.tone === "neutral" ? "accent" : sev.tone} className="mt-[7px]" />
                <span className="min-w-0 flex-1">
                  <span className={cn("block text-sm", n.read_at ? "text-fg-2" : "font-medium text-fg")}>{n.title}</span>
                  {n.body && <span className="mt-0.5 line-clamp-2 block text-xs text-fg-3">{n.body}</span>}
                  <span className="mt-1 block text-2xs text-fg-4">
                    <RelativeTime iso={n.ts} />
                    {n.severity !== "info" && ` · ${sev.label}`}
                  </span>
                </span>
              </button>
            );
          })}
        </div>
      </PopoverContent>
    </Popover>
  );
}

// --- theme & user ----------------------------------------------------------------------------------

function ThemeToggle() {
  const { resolved, toggle } = useTheme();
  return (
    <Tooltip content={resolved === "dark" ? "Switch to light theme" : "Switch to dark theme"}>
      <Button variant="ghost" size="sm" icon aria-label="Toggle theme" onClick={toggle}>
        {resolved === "dark" ? <Sun /> : <Moon />}
      </Button>
    </Tooltip>
  );
}

function UserMenu({ onOpenShortcuts }: { onOpenShortcuts: () => void }) {
  const me = useMe();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { pref, setPref } = useTheme();
  const logout = useMutation({
    mutationFn: api.auth.logout,
    onSettled: () => {
      qc.clear();
      navigate("/login", { replace: true });
    },
  });
  const name = me.data?.name || me.data?.email || "Account";
  const initials = name
    .split(/[\s@.]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((s) => s[0]?.toUpperCase())
    .join("");
  return (
    <Menu>
      <MenuTrigger asChild>
        <button
          type="button"
          aria-label="Account menu"
          className="ml-1 flex size-7 items-center justify-center rounded-full border border-line bg-surface-2 text-[10.5px] font-semibold text-fg-2 transition-colors hover:border-line-strong hover:text-fg"
        >
          {initials || "A"}
        </button>
      </MenuTrigger>
      <MenuContent className="w-[240px]">
        <div className="px-2 py-1.5">
          <p className="truncate text-sm font-medium text-fg">{me.data?.name ?? "Owner"}</p>
          <p className="truncate text-xs text-fg-3">{me.data?.email}</p>
        </div>
        <MenuSeparator />
        <MenuItem icon={<Settings />} onSelect={() => navigate("/settings")}>
          Settings
        </MenuItem>
        <MenuItem icon={<Shield />} onSelect={() => navigate("/settings/security")}>
          Security & audit log
        </MenuItem>
        <MenuSub>
          <MenuSubTrigger icon={pref === "dark" ? <Moon /> : pref === "light" ? <Sun /> : <Monitor />}>Theme</MenuSubTrigger>
          <MenuSubContent className="w-[160px]">
            <MenuRadioGroup value={pref} onValueChange={(v) => setPref(v as ThemePref)}>
              <MenuRadioItem value="system">System</MenuRadioItem>
              <MenuRadioItem value="light">Light</MenuRadioItem>
              <MenuRadioItem value="dark">Dark</MenuRadioItem>
            </MenuRadioGroup>
          </MenuSubContent>
        </MenuSub>
        <MenuItem icon={<Keyboard />} onSelect={onOpenShortcuts} shortcut="?">
          Keyboard shortcuts
        </MenuItem>
        <MenuSeparator />
        <MenuLabel>Signed in as owner</MenuLabel>
        <MenuItem icon={<LogOut />} onSelect={() => logout.mutate()}>
          Log out
        </MenuItem>
      </MenuContent>
    </Menu>
  );
}
