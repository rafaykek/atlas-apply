import * as DM from "@radix-ui/react-dropdown-menu";
import { Check, ChevronRight } from "lucide-react";
import type { ReactNode } from "react";
import { cn } from "@/lib/cn";

export const Menu = DM.Root;
export const MenuTrigger = DM.Trigger;
export const MenuSub = DM.Sub;

const content =
  "z-[60] min-w-[180px] animate-pop-in overflow-hidden rounded-lg border border-line bg-surface p-1 shadow-pop";

export function MenuContent({
  children,
  align = "end",
  className,
  sideOffset = 4,
}: {
  children: ReactNode;
  align?: "start" | "center" | "end";
  className?: string;
  sideOffset?: number;
}) {
  return (
    <DM.Portal>
      <DM.Content align={align} sideOffset={sideOffset} collisionPadding={8} className={cn(content, className)}>
        {children}
      </DM.Content>
    </DM.Portal>
  );
}

const item =
  "relative flex cursor-default items-center gap-2 rounded-md px-2 py-1.5 text-sm text-fg outline-none select-none " +
  "data-[disabled]:pointer-events-none data-[disabled]:opacity-45 data-[highlighted]:bg-surface-2 [&_svg]:size-3.5 [&_svg]:text-fg-3";

export function MenuItem({
  children,
  onSelect,
  disabled,
  destructive,
  shortcut,
  icon,
}: {
  children: ReactNode;
  onSelect?: (e: Event) => void;
  disabled?: boolean;
  destructive?: boolean;
  shortcut?: ReactNode;
  icon?: ReactNode;
}) {
  return (
    <DM.Item
      disabled={disabled}
      onSelect={onSelect}
      className={cn(item, destructive && "text-crit-text [&_svg]:text-crit-text")}
    >
      {icon}
      <span className="flex-1">{children}</span>
      {shortcut && <span className="ml-4 text-xs text-fg-4">{shortcut}</span>}
    </DM.Item>
  );
}

export function MenuCheckboxItem({
  children,
  checked,
  onCheckedChange,
}: {
  children: ReactNode;
  checked: boolean;
  onCheckedChange: (v: boolean) => void;
}) {
  return (
    <DM.CheckboxItem
      checked={checked}
      onCheckedChange={onCheckedChange}
      onSelect={(e) => e.preventDefault()}
      className={cn(item, "pl-7")}
    >
      <DM.ItemIndicator className="absolute left-2 inline-flex">
        <Check className="!text-fg" strokeWidth={2.5} />
      </DM.ItemIndicator>
      {children}
    </DM.CheckboxItem>
  );
}

export function MenuRadioGroup({
  value,
  onValueChange,
  children,
}: {
  value: string;
  onValueChange: (v: string) => void;
  children: ReactNode;
}) {
  return (
    <DM.RadioGroup value={value} onValueChange={onValueChange}>
      {children}
    </DM.RadioGroup>
  );
}

export function MenuRadioItem({ value, children }: { value: string; children: ReactNode }) {
  return (
    <DM.RadioItem value={value} className={cn(item, "pl-7")}>
      <DM.ItemIndicator className="absolute left-2 inline-flex">
        <Check className="!text-fg" strokeWidth={2.5} />
      </DM.ItemIndicator>
      {children}
    </DM.RadioItem>
  );
}

export function MenuLabel({ children }: { children: ReactNode }) {
  return <DM.Label className="px-2 pt-1.5 pb-1 text-2xs font-medium text-fg-3">{children}</DM.Label>;
}

export function MenuSeparator() {
  return <DM.Separator className="-mx-1 my-1 h-px bg-line" />;
}

export function MenuSubTrigger({ children, icon }: { children: ReactNode; icon?: ReactNode }) {
  return (
    <DM.SubTrigger className={cn(item, "data-[state=open]:bg-surface-2")}>
      {icon}
      <span className="flex-1">{children}</span>
      <ChevronRight className="ml-auto" />
    </DM.SubTrigger>
  );
}

export function MenuSubContent({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <DM.Portal>
      <DM.SubContent sideOffset={6} collisionPadding={8} className={cn(content, "max-h-[360px] overflow-y-auto", className)}>
        {children}
      </DM.SubContent>
    </DM.Portal>
  );
}
