import * as RT from "@radix-ui/react-tabs";
import type { ReactNode } from "react";
import { cn } from "@/lib/cn";

export const Tabs = RT.Root;
export const TabsContent = function TabsContent({
  value,
  children,
  className,
}: {
  value: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <RT.Content value={value} className={cn("focus-visible:outline-none", className)}>
      {children}
    </RT.Content>
  );
};

export function TabsList({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <RT.List className={cn("scrollbar-none flex items-center gap-4 overflow-x-auto border-b border-line", className)}>
      {children}
    </RT.List>
  );
}

export function TabsTrigger({
  value,
  children,
  count,
  className,
}: {
  value: string;
  children: ReactNode;
  count?: ReactNode;
  className?: string;
}) {
  return (
    <RT.Trigger
      value={value}
      className={cn(
        "group relative -mb-px inline-flex h-9 shrink-0 items-center gap-1.5 border-b-2 border-transparent px-0.5 text-sm font-medium text-fg-3 transition-colors",
        "hover:text-fg data-[state=active]:border-fg data-[state=active]:text-fg focus-visible:outline-offset-0",
        className,
      )}
    >
      {children}
      {count !== undefined && count !== null && (
        <span className="tnum rounded-full bg-surface-3 px-1.5 text-[11px] leading-[18px] text-fg-2">{count}</span>
      )}
    </RT.Trigger>
  );
}
