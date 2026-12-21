import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import { qk } from "@/lib/queryKeys";
import type { ApplicationDetail, Approvals, BulkAction, RegenerateWhat } from "@/lib/types";
import { explainWaiting } from "@/lib/waiting";
import type { AnswerUpdate } from "@/features/shared/review";

/** All application mutations, with optimistic updates where it's safe. */
export function useApplicationActions() {
  const qc = useQueryClient();

  const refresh = (id?: number) => {
    void qc.invalidateQueries({ queryKey: qk.approvals });
    void qc.invalidateQueries({ queryKey: qk.applications });
    void qc.invalidateQueries({ queryKey: qk.overview });
    if (id) void qc.invalidateQueries({ queryKey: qk.application(id) });
  };

  const setDetail = (d: ApplicationDetail) => qc.setQueryData(qk.application(d.id), d);

  /** Remove applications from the approval queue optimistically. */
  const dropFromQueue = async (ids: number[]) => {
    await qc.cancelQueries({ queryKey: qk.approvals });
    const prev = qc.getQueryData<Approvals>(qk.approvals);
    if (prev) {
      const set = new Set(ids);
      const remaining = prev.applications.filter((a) => !set.has(a.id));
      qc.setQueryData<Approvals>(qk.approvals, {
        ...prev,
        applications: remaining,
        counts: {
          ...prev.counts,
          applications: remaining.filter((a) => a.status === "needs_review").length,
          needs_human: remaining.filter((a) => a.status === "needs_human").length,
        },
      });
    }
    return { prev };
  };

  const saveAnswer = useMutation({
    mutationFn: (v: { appId: number; updates: AnswerUpdate[] }) => api.applications.update(v.appId, { answers: v.updates }),
    onMutate: async ({ appId, updates }) => {
      await qc.cancelQueries({ queryKey: qk.approvals });
      const prev = qc.getQueryData<Approvals>(qk.approvals);
      const ids = new Set(updates.map((u) => u.id));
      if (prev) {
        qc.setQueryData<Approvals>(qk.approvals, {
          ...prev,
          applications: prev.applications.map((a) => {
            if (a.id !== appId) return a;
            const before = a.unresolved_questions.length;
            const unresolved = a.unresolved_questions.filter((q) => !ids.has(q.id));
            return { ...a, unresolved_questions: unresolved, unresolved_count: Math.max(0, a.unresolved_count - (before - unresolved.length)) };
          }),
        });
      }
      const prevDetail = qc.getQueryData<ApplicationDetail>(qk.application(appId));
      if (prevDetail) {
        const map = new Map(updates.map((u) => [u.id, u.answer]));
        const questions = prevDetail.questions.map((q) =>
          map.has(q.id) ? { ...q, answer: map.get(q.id)!, answer_source: "user", needs_user_input: false } : q,
        );
        setDetail({ ...prevDetail, questions, unresolved_count: questions.filter((q) => q.needs_user_input).length });
      }
      return { prev, prevDetail };
    },
    onError: (_e, v, ctx) => {
      if (ctx?.prev) qc.setQueryData(qk.approvals, ctx.prev);
      if (ctx?.prevDetail) qc.setQueryData(qk.application(v.appId), ctx.prevDetail);
    },
    onSuccess: (d) => setDetail(d),
    onSettled: (_d, _e, v) => {
      void qc.invalidateQueries({ queryKey: qk.approvals });
      void qc.invalidateQueries({ queryKey: qk.applicationList({}) });
      void qc.invalidateQueries({ queryKey: qk.application(v.appId) });
    },
    meta: { successMessage: "Answer saved" },
  });

  const approve = useMutation({
    mutationFn: (id: number) => api.applications.approve(id),
    onMutate: (id) => dropFromQueue([id]),
    onError: (_e, _id, ctx) => ctx?.prev && qc.setQueryData(qk.approvals, ctx.prev),
    onSuccess: (d) => {
      setDetail(d);
      toast.success("Approved — the application agent will submit it", { description: `${d.job_title} at ${d.company_name}` });
    },
    onSettled: (_d, _e, id) => refresh(id),
  });

  const reject = useMutation({
    mutationFn: (v: { id: number; reason?: string }) => api.applications.reject(v.id, v.reason),
    onMutate: (v) => dropFromQueue([v.id]),
    onError: (_e, _v, ctx) => ctx?.prev && qc.setQueryData(qk.approvals, ctx.prev),
    onSuccess: (d) => setDetail(d),
    onSettled: (_d, _e, v) => refresh(v.id),
    meta: { successMessage: "Draft discarded" },
  });

  const pause = useMutation({
    mutationFn: (id: number) => api.applications.pause(id),
    onSuccess: setDetail,
    onSettled: (_d, _e, id) => refresh(id),
    meta: { successMessage: "Application paused" },
  });
  const resume = useMutation({
    mutationFn: (id: number) => api.applications.resume(id),
    onSuccess: setDetail,
    onSettled: (_d, _e, id) => refresh(id),
    meta: { successMessage: "Application resumed" },
  });
  const regenerate = useMutation({
    mutationFn: (v: { id: number; what: RegenerateWhat; instructions?: string }) =>
      api.applications.regenerate(v.id, v.what, v.instructions),
    onSuccess: (r) => {
      const why = explainWaiting(r.waiting_reason);
      if (why) {
        toast.warning(`Queued, waiting until ${formatDateTime(r.run_at)}`, {
          description: why.budget ? `${why.text} Raise it in Settings → Budgets & models to run it now.` : why.text,
        });
      } else if (r.status === "running") {
        toast.info("Already in progress", { description: "Your request wasn't added to the running task; ask again once it finishes." });
      } else {
        toast.success("Regeneration queued", { description: `Task #${r.task_id}: the draft returns to review when done.` });
      }
    },
    onSettled: (_d, _e, v) => refresh(v.id),
  });
  const markSubmitted = useMutation({
    mutationFn: (v: { id: number; note: string; confirmation_url?: string }) =>
      api.applications.markSubmitted(v.id, { note: v.note, confirmation_url: v.confirmation_url }),
    onSuccess: setDetail,
    onSettled: (_d, _e, v) => refresh(v.id),
    meta: { successMessage: "Recorded as submitted" },
  });
  const retrySubmit = useMutation({
    mutationFn: (id: number) => api.applications.retrySubmit(id),
    onSuccess: setDetail,
    onSettled: (_d, _e, id) => refresh(id),
    meta: { successMessage: "Submission re-queued" },
  });
  const openForm = useMutation({
    mutationFn: (id: number) => api.applications.openForm(id),
    onSuccess: (d) => {
      setDetail(d);
      void qc.invalidateQueries({ queryKey: qk.handoffsActive });
      toast.success("Opening the form", {
        description: "Atlas Apply fills it and stops before submitting; you'll get a notification and a “Waiting for you” panel here when it's ready.",
      });
    },
    onSettled: (_d, _e, id) => refresh(id),
  });
  const setStatus = useMutation({
    mutationFn: (v: { id: number; status: string }) => api.applications.update(v.id, { status: v.status }),
    onSuccess: setDetail,
    onSettled: (_d, _e, v) => refresh(v.id),
    meta: { successMessage: "Status updated" },
  });
  const saveNotes = useMutation({
    mutationFn: (v: { id: number; notes?: string; outcome_notes?: string }) =>
      api.applications.update(v.id, { notes: v.notes, outcome_notes: v.outcome_notes }),
    onSuccess: setDetail,
    meta: { successMessage: "Notes saved" },
  });

  const bulk = useMutation({
    mutationFn: (v: { application_ids?: number[]; outreach_ids?: number[]; action: BulkAction }) => api.approvals.bulk(v),
    onMutate: (v) => (v.action === "pause" ? Promise.resolve({ prev: undefined }) : dropFromQueue(v.application_ids ?? [])),
    onError: (_e, _v, ctx) => ctx?.prev && qc.setQueryData(qk.approvals, ctx.prev),
    onSuccess: (res, v) => {
      const ok = res.results.filter((r) => r.ok).length;
      const failed = res.results.filter((r) => !r.ok);
      const verb = v.action === "approve" ? "approved" : v.action === "reject" ? "rejected" : "paused";
      if (failed.length === 0) toast.success(`${ok} item${ok === 1 ? "" : "s"} ${verb}`);
      else
        toast.warning(`${ok} ${verb}, ${failed.length} failed`, {
          description: failed
            .slice(0, 3)
            .map((f) => `#${f.id}: ${f.error ?? "error"}`)
            .join(" · "),
        });
    },
    onSettled: () => {
      refresh();
      void qc.invalidateQueries({ queryKey: qk.outreach });
    },
  });

  return { saveAnswer, approve, reject, pause, resume, regenerate, markSubmitted, retrySubmit, openForm, setStatus, saveNotes, bulk };
}
