import * as RS from "@radix-ui/react-switch";
import { cn } from "@/lib/cn";

export function Switch({
  checked,
  onCheckedChange,
  disabled,
  id,
  className,
  ...aria
}: {
  checked: boolean;
  onCheckedChange: (v: boolean) => void;
  disabled?: boolean;
  id?: string;
  className?: string;
  "aria-label"?: string;
}) {
  return (
    <RS.Root
      id={id}
      checked={checked}
      disabled={disabled}
      onCheckedChange={onCheckedChange}
      onClick={(e) => e.stopPropagation()}
      className={cn(
        "relative inline-flex h-[18px] w-[30px] shrink-0 items-center rounded-full border border-transparent transition-colors duration-150",
        "bg-surface-3 data-[state=checked]:bg-accent disabled:cursor-not-allowed disabled:opacity-50",
        "shadow-[inset_0_0_0_1px_var(--line-strong)] data-[state=checked]:shadow-none",
        className,
      )}
      {...aria}
    >
      <RS.Thumb className="block size-3.5 translate-x-[1px] rounded-full bg-white shadow-[0_1px_2px_rgba(0,0,0,0.25)] transition-transform duration-150 data-[state=checked]:translate-x-[13px]" />
    </RS.Root>
  );
}
