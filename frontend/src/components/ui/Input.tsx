import { Search, X } from "lucide-react";
import { forwardRef, type InputHTMLAttributes, type ReactNode, type TextareaHTMLAttributes } from "react";
import { cn } from "@/lib/cn";

export const inputBase =
  "w-full rounded-md border border-line-strong bg-surface text-sm text-fg placeholder:text-fg-4 " +
  "shadow-[0_1px_1px_rgba(0,0,0,0.02)] transition-[border-color,box-shadow] duration-150 " +
  "hover:border-fg-4/60 focus:border-accent focus:ring-3 focus:ring-accent-soft focus:outline-none " +
  "disabled:cursor-not-allowed disabled:opacity-60 aria-[invalid=true]:border-crit";

export interface InputProps extends InputHTMLAttributes<HTMLInputElement> {
  leading?: ReactNode;
  trailing?: ReactNode;
  inputSize?: "sm" | "md";
}

export const Input = forwardRef<HTMLInputElement, InputProps>(function Input(
  { className, leading, trailing, inputSize = "md", ...rest },
  ref,
) {
  const h = inputSize === "sm" ? "h-7" : "h-8";
  if (!leading && !trailing) {
    return <input ref={ref} className={cn(inputBase, h, "px-2.5", className)} {...rest} />;
  }
  return (
    <div className={cn("relative flex items-center", className)}>
      {leading && (
        <span className="pointer-events-none absolute left-2.5 flex text-fg-3 [&_svg]:size-3.5">{leading}</span>
      )}
      <input ref={ref} className={cn(inputBase, h, leading ? "pl-8" : "pl-2.5", trailing ? "pr-8" : "pr-2.5")} {...rest} />
      {trailing && <span className="absolute right-1.5 flex items-center text-fg-3">{trailing}</span>}
    </div>
  );
});

export const Textarea = forwardRef<HTMLTextAreaElement, TextareaHTMLAttributes<HTMLTextAreaElement>>(function Textarea(
  { className, ...rest },
  ref,
) {
  return <textarea ref={ref} className={cn(inputBase, "min-h-[72px] px-2.5 py-1.5 leading-5", className)} {...rest} />;
});

export function SearchInput({
  value,
  onChange,
  placeholder = "Search",
  className,
  autoFocus,
  inputRef,
}: {
  value: string;
  onChange: (v: string) => void;
  placeholder?: string;
  className?: string;
  autoFocus?: boolean;
  inputRef?: React.Ref<HTMLInputElement>;
}) {
  return (
    <Input
      ref={inputRef}
      value={value}
      autoFocus={autoFocus}
      onChange={(e) => onChange(e.target.value)}
      placeholder={placeholder}
      leading={<Search />}
      trailing={
        value ? (
          <button
            type="button"
            aria-label="Clear search"
            onClick={() => onChange("")}
            className="flex size-5 items-center justify-center rounded text-fg-3 hover:bg-surface-2 hover:text-fg [&_svg]:size-3.5"
          >
            <X />
          </button>
        ) : null
      }
      onKeyDown={(e) => {
        if (e.key === "Escape" && value) {
          e.stopPropagation();
          onChange("");
        }
      }}
      className={className}
      aria-label={placeholder}
      inputSize="sm"
    />
  );
}

export function Label({ children, htmlFor, className }: { children: ReactNode; htmlFor?: string; className?: string }) {
  return (
    <label htmlFor={htmlFor} className={cn("text-sm font-medium text-fg", className)}>
      {children}
    </label>
  );
}

/** Label + control + hint/error, vertically stacked. */
export function Field({
  label,
  hint,
  error,
  htmlFor,
  children,
  className,
  aside,
}: {
  label: ReactNode;
  hint?: ReactNode;
  error?: ReactNode;
  htmlFor?: string;
  children: ReactNode;
  className?: string;
  aside?: ReactNode;
}) {
  return (
    <div className={cn("flex flex-col gap-1.5", className)}>
      <div className="flex items-baseline justify-between gap-2">
        <Label htmlFor={htmlFor}>{label}</Label>
        {aside}
      </div>
      {children}
      {error ? (
        <p className="text-xs text-crit-text">{error}</p>
      ) : hint ? (
        <p className="text-xs text-fg-3">{hint}</p>
      ) : null}
    </div>
  );
}

/** Horizontal settings row: label/description left, control right. */
export function SettingRow({
  title,
  description,
  children,
  className,
  htmlFor,
}: {
  title: ReactNode;
  description?: ReactNode;
  children: ReactNode;
  className?: string;
  htmlFor?: string;
}) {
  return (
    <div className={cn("flex flex-col gap-3 py-4 sm:flex-row sm:items-start sm:justify-between sm:gap-8", className)}>
      <div className="min-w-0 sm:max-w-[60%]">
        <label htmlFor={htmlFor} className="block text-sm font-medium text-fg">
          {title}
        </label>
        {description && <p className="mt-0.5 text-xs leading-[18px] text-fg-3">{description}</p>}
      </div>
      <div className="flex shrink-0 items-center gap-2 sm:justify-end">{children}</div>
    </div>
  );
}
