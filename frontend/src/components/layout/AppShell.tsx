import * as RD from "@radix-ui/react-dialog";
import { Suspense, useState } from "react";
import { Outlet, useLocation } from "react-router";
import { Toaster } from "sonner";
import { Dialog, Kbd, Skeleton, modKey } from "@/components/ui";
import { useHotkeys } from "@/hooks/useHotkeys";
import { useTheme } from "@/hooks/useTheme";
import { HandoffBanner } from "@/features/handoff/HandoffBanner";
import { CommandPalette } from "./CommandPalette";
import { Sidebar } from "./Sidebar";
import { TopBar } from "./TopBar";

export function AppShell() {
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [navOpen, setNavOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const { resolved } = useTheme();
  const location = useLocation();

  useHotkeys(
    {
      "mod+k": (e) => {
        e.preventDefault();
        setPaletteOpen((o) => !o);
      },
      "/": (e) => {
        e.preventDefault();
        setPaletteOpen(true);
      },
      "?": () => setShortcutsOpen(true),
    },
    { allowInInputs: ["mod+k"] },
  );

  return (
    <div className="flex h-dvh overflow-hidden bg-bg">
      <aside className="hidden w-[232px] shrink-0 border-r border-line bg-bg lg:block">
        <Sidebar />
      </aside>

      <RD.Root open={navOpen} onOpenChange={setNavOpen}>
        <RD.Portal>
          <RD.Overlay className="fixed inset-0 z-50 animate-fade-in bg-overlay lg:hidden" />
          <RD.Content
            aria-describedby={undefined}
            className="fixed inset-y-0 left-0 z-50 w-[264px] border-r border-line bg-bg shadow-pop focus:outline-none lg:hidden"
          >
            <RD.Title className="sr-only">Navigation</RD.Title>
            <Sidebar onNavigate={() => setNavOpen(false)} />
          </RD.Content>
        </RD.Portal>
      </RD.Root>

      <div className="flex min-w-0 flex-1 flex-col">
        <TopBar
          onOpenPalette={() => setPaletteOpen(true)}
          onOpenNav={() => setNavOpen(true)}
          onOpenShortcuts={() => setShortcutsOpen(true)}
        />
        <HandoffBanner />
        <main id="main" className="relative min-h-0 flex-1 overflow-y-auto">
          <Suspense fallback={<PageFallback />} key={location.pathname.split("/")[1]}>
            <Outlet />
          </Suspense>
        </main>
      </div>

      <CommandPalette open={paletteOpen} onOpenChange={setPaletteOpen} />
      <ShortcutsDialog open={shortcutsOpen} onOpenChange={setShortcutsOpen} />
      <Toaster theme={resolved} position="bottom-right" closeButton duration={5000} gap={8} visibleToasts={4} />
    </div>
  );
}

function PageFallback() {
  return (
    <div className="px-6 pt-5" aria-busy>
      <Skeleton className="h-5 w-40" />
      <Skeleton className="mt-2 h-3 w-72" />
      <div className="mt-8 space-y-3">
        {Array.from({ length: 6 }).map((_, i) => (
          <Skeleton key={i} className="h-8 w-full" />
        ))}
      </div>
    </div>
  );
}

const SHORTCUTS: { group: string; items: [string[], string][] }[] = [
  {
    group: "Global",
    items: [
      [[modKey, "K"], "Search and jump to"],
      [["/"], "Open search"],
      [["?"], "Show keyboard shortcuts"],
      [["Esc"], "Close panel or dialog"],
    ],
  },
  {
    group: "Approval Center",
    items: [
      [["J"], "Next item"],
      [["K"], "Previous item"],
      [["X"], "Select / deselect"],
      [["A"], "Approve (with confirmation)"],
      [["E"], "Edit answers / message"],
    ],
  },
];

function ShortcutsDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (v: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange} title="Keyboard shortcuts" size="sm">
      <div className="space-y-5 pb-1">
        {SHORTCUTS.map((g) => (
          <div key={g.group}>
            <p className="mb-2 text-xs font-medium text-fg-3">{g.group}</p>
            <ul className="space-y-1.5">
              {g.items.map(([keys, label]) => (
                <li key={label} className="flex items-center justify-between text-sm text-fg-2">
                  {label}
                  <span className="flex gap-1">
                    {keys.map((k) => (
                      <Kbd key={k}>{k}</Kbd>
                    ))}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
    </Dialog>
  );
}
