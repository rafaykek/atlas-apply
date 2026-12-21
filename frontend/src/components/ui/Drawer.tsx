import * as RD from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import type { ReactNode } from "react";
import { cn } from "@/lib/cn";
import { Button } from "./Button";
import { Kbd } from "./Kbd";

/**
 * Right-hand side panel for record details. Modal (focus-trapped), Esc closes, light overlay so the
 * list stays visible for context.
 */
export function Drawer({
  open,
  onOpenChange,
  title,
  subtitle,
  actions,
  children,
  footer,
  width = 640,
  label,
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  title?: ReactNode;
  subtitle?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  width?: number;
  label?: string;
}) {
  return (
    <RD.Root open={open} onOpenChange={onOpenChange}>
      <RD.Portal>
        <RD.Overlay className="fixed inset-0 z-40 animate-fade-in bg-overlay/40 dark:bg-overlay/60" />
        <RD.Content
          aria-describedby={undefined}
          style={{ width: `min(${width}px, 100vw)` }}
          className="fixed inset-y-0 right-0 z-40 flex animate-slide-in-right flex-col border-l border-line bg-surface shadow-panel focus:outline-none"
        >
          <div className="flex min-h-12 items-start justify-between gap-3 border-b border-line px-5 py-3">
            <div className="min-w-0 flex-1">
              <RD.Title className="truncate text-md font-semibold text-fg">{title ?? label ?? "Details"}</RD.Title>
              {subtitle && <div className="mt-0.5 text-sm text-fg-3">{subtitle}</div>}
            </div>
            <div className="flex shrink-0 items-center gap-1.5">
              {actions}
              <RD.Close asChild>
                <Button variant="ghost" size="sm" icon aria-label="Close panel" className="ml-1">
                  <X />
                </Button>
              </RD.Close>
            </div>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto">{children}</div>
          {footer && <div className="border-t border-line bg-surface px-5 py-3">{footer}</div>}
          <div className="pointer-events-none absolute right-5 bottom-3 hidden items-center gap-1 text-2xs text-fg-4 xl:flex">
            {!footer && (
              <>
                <Kbd>Esc</Kbd> to close
              </>
            )}
          </div>
        </RD.Content>
      </RD.Portal>
    </RD.Root>
  );
}

export function DrawerSection({
  title,
  children,
  className,
  aside,
}: {
  title?: ReactNode;
  children: ReactNode;
  className?: string;
  aside?: ReactNode;
}) {
  return (
    <section className={cn("border-b border-line px-5 py-4 last:border-b-0", className)}>
      {title && (
        <div className="mb-3 flex items-center justify-between gap-2">
          <h3 className="text-xs font-semibold text-fg-2">{title}</h3>
          {aside}
        </div>
      )}
      {children}
    </section>
  );
}
