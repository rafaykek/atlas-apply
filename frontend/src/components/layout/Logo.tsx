import { cn } from "@/lib/cn";

export function LogoMark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 32 32" className={cn("size-6", className)} aria-hidden>
      <rect width="32" height="32" rx="8" className="fill-fg" />
      <circle cx="16" cy="16" r="8.5" fill="none" className="stroke-bg" strokeWidth="2" />
      <path
        d="M16 7.5c-3 2.6-4.5 5.4-4.5 8.5s1.5 5.9 4.5 8.5M16 7.5c3 2.6 4.5 5.4 4.5 8.5s-1.5 5.9-4.5 8.5M7.5 16h17"
        fill="none"
        className="stroke-bg"
        strokeWidth="1.6"
        strokeLinecap="round"
      />
      <circle cx="16" cy="16" r="2" className="fill-chart-1" />
    </svg>
  );
}

export function Logo({ className }: { className?: string }) {
  return (
    <span className={cn("inline-flex items-center gap-2", className)}>
      <LogoMark />
      <span className="text-[15px] font-semibold tracking-[-0.02em] text-fg">
        Atlas <span className="font-normal text-fg-3">Apply</span>
      </span>
    </span>
  );
}
