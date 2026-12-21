import * as RP from "@radix-ui/react-popover";
import type { ReactNode } from "react";
import { cn } from "@/lib/cn";

export const Popover = RP.Root;
export const PopoverTrigger = RP.Trigger;
export const PopoverClose = RP.Close;
export const PopoverAnchor = RP.Anchor;

export function PopoverContent({
  children,
  className,
  align = "start",
  side = "bottom",
  sideOffset = 6,
  onOpenAutoFocus,
}: {
  children: ReactNode;
  className?: string;
  align?: "start" | "center" | "end";
  side?: "top" | "bottom" | "left" | "right";
  sideOffset?: number;
  onOpenAutoFocus?: (e: Event) => void;
}) {
  return (
    <RP.Portal>
      <RP.Content
        align={align}
        side={side}
        sideOffset={sideOffset}
        collisionPadding={8}
        onOpenAutoFocus={onOpenAutoFocus}
        className={cn(
          "z-[60] animate-pop-in rounded-lg border border-line bg-surface shadow-pop focus:outline-none",
          className,
        )}
      >
        {children}
      </RP.Content>
    </RP.Portal>
  );
}
