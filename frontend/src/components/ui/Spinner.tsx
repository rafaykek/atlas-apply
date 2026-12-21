import { LoaderCircle } from "lucide-react";
import { cn } from "@/lib/cn";

export function Spinner({ className, label }: { className?: string; label?: string }) {
  return (
    <LoaderCircle
      className={cn("size-4 animate-spin text-current opacity-80", className)}
      aria-label={label ?? "Loading"}
      role="status"
    />
  );
}
