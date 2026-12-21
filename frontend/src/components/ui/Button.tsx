import { Slot } from "@radix-ui/react-slot";
import { forwardRef, type ButtonHTMLAttributes, type ReactNode } from "react";
import { cn } from "@/lib/cn";
import { Spinner } from "./Spinner";

export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger" | "danger-solid" | "link";
export type ButtonSize = "xs" | "sm" | "md" | "lg";

const base =
  "relative inline-flex shrink-0 select-none items-center justify-center gap-1.5 whitespace-nowrap rounded-md font-medium " +
  "transition-[background-color,border-color,color,box-shadow,opacity] duration-150 ease-out " +
  "disabled:pointer-events-none disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 " +
  "[&_svg]:shrink-0";

const variants: Record<ButtonVariant, string> = {
  primary:
    "bg-accent text-accent-fg hover:bg-accent-hover shadow-[0_1px_0_rgba(255,255,255,0.12)_inset,0_1px_2px_rgba(0,0,0,0.08)]",
  secondary:
    "border border-line-strong bg-surface text-fg shadow-[0_1px_1px_rgba(0,0,0,0.03)] hover:bg-surface-2 hover:border-line-strong",
  ghost: "text-fg-2 hover:bg-surface-2 hover:text-fg data-[state=open]:bg-surface-2 data-[state=open]:text-fg",
  danger: "border border-line-strong bg-surface text-crit-text hover:bg-crit-soft",
  "danger-solid": "bg-crit text-white hover:brightness-110",
  link: "h-auto px-0 text-accent-text hover:underline underline-offset-4",
};

const sizes: Record<ButtonSize, string> = {
  xs: "h-6 px-2 text-xs [&_svg]:size-3.5",
  sm: "h-7 px-2.5 text-sm [&_svg]:size-3.5",
  md: "h-8 px-3 text-sm [&_svg]:size-4",
  lg: "h-9 px-4 text-base [&_svg]:size-4",
};

const iconSizes: Record<ButtonSize, string> = {
  xs: "size-6 [&_svg]:size-3.5",
  sm: "size-7 [&_svg]:size-4",
  md: "size-8 [&_svg]:size-4",
  lg: "size-9 [&_svg]:size-4",
};

export function buttonClass(opts: { variant?: ButtonVariant; size?: ButtonSize; icon?: boolean; className?: string } = {}) {
  const { variant = "secondary", size = "md", icon = false, className } = opts;
  return cn(base, variants[variant], variant === "link" ? "" : icon ? iconSizes[size] : sizes[size], className);
}

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  /** Square icon-only button. Provide aria-label. */
  icon?: boolean;
  loading?: boolean;
  asChild?: boolean;
  leading?: ReactNode;
  trailing?: ReactNode;
}

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  { variant = "secondary", size = "md", icon = false, loading = false, asChild, leading, trailing, className, children, disabled, type, ...rest },
  ref,
) {
  const Comp = asChild ? Slot : "button";
  if (asChild) {
    return (
      <Comp ref={ref} className={buttonClass({ variant, size, icon, className })} {...rest}>
        {children}
      </Comp>
    );
  }
  return (
    <button
      ref={ref}
      type={type ?? "button"}
      className={buttonClass({ variant, size, icon, className })}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
      {...rest}
    >
      {loading ? <Spinner className="size-3.5" /> : leading}
      {children}
      {trailing}
    </button>
  );
});
