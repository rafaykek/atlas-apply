import { useMutation, useQueryClient, type QueryKey } from "@tanstack/react-query";
import { toast } from "sonner";
import { formatDateTime } from "@/lib/format";
import type { TaskRef } from "@/lib/types";
import { explainWaiting } from "@/lib/waiting";

/**
 * Mutation for "enqueue" endpoints ({task_id}). Shows where to follow progress and refreshes
 * the given queries once the task is accepted. When the endpoint says the task will wait (e.g. the Claude
 * budget is used up), the toast says so and until when, instead of a plain "queued".
 */
export function useEnqueue<V = void>(
  fn: (vars: V) => Promise<TaskRef>,
  opts: { success: string | ((vars: V) => string); invalidate?: QueryKey[] },
) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSuccess: (res, vars) => {
      const msg = typeof opts.success === "function" ? opts.success(vars) : opts.success;
      const why = explainWaiting(res.waiting_reason);
      if (why) {
        toast.warning(`${msg}: waits until ${formatDateTime(res.run_at)}`, {
          description: why.budget ? `${why.text} Raise it in Settings → Budgets & models to continue today.` : why.text,
          action: why.budget ? { label: "Budgets", onClick: () => window.location.assign("/settings/budgets") } : undefined,
        });
      } else {
        toast.success(msg, {
          description: `Task #${res.task_id} queued — follow it in Agent Activity.`,
          action: { label: "View", onClick: () => window.location.assign("/activity?tab=tasks") },
        });
      }
      opts.invalidate?.forEach((k) => void qc.invalidateQueries({ queryKey: k }));
      void qc.invalidateQueries({ queryKey: ["tasks"] });
      void qc.invalidateQueries({ queryKey: ["agents"] });
    },
  });
}
