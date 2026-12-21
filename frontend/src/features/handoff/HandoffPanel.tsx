/**
 * "Waiting for you": a portal check (CAPTCHA, emailed code, "verify you're human") or — in assisted mode — the final
 * click, in a browser page Atlas Apply keeps open. Atlas Apply never completes such a check itself; this panel lets the user do
 * it from wherever they are: the raised window on the Mac running Atlas Apply, a pasted code, or the live view.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Eye, EyeOff, Hand, KeyRound, Loader2, MonitorUp, X } from "lucide-react";
import { useEffect, useState } from "react";
import { Button, Input } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { qk } from "@/lib/queryKeys";
import type { Handoff } from "@/lib/types";
import { LiveView } from "./LiveView";

/** Seconds until ``deadline``, ticking every second. */
export function useSecondsLeft(deadline: string | undefined): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!deadline) return;
    const t = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(t);
  }, [deadline]);
  if (!deadline) return 0;
  return Math.max(0, Math.round((new Date(deadline).getTime() - now) / 1000));
}

export function formatLeft(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

export const HANDOFF_KIND: Record<string, { title: string; short: string }> = {
  code: { title: "Enter the code the portal sent you", short: "code needed" },
  captcha: { title: "Complete the CAPTCHA", short: "CAPTCHA" },
  check: { title: "Complete the portal's check", short: "check needed" },
  assisted: { title: "Review the filled form and click Submit yourself", short: "your final click" },
};

export function HandoffPanel({ handoff, applicationId }: { handoff: Handoff; applicationId: number }) {
  const qc = useQueryClient();
  const left = useSecondsLeft(handoff.deadline);
  const [live, setLive] = useState(!handoff.window); // no window on this machine: the live view is the way in
  const [code, setCode] = useState("");
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: qk.application(applicationId) });
    void qc.invalidateQueries({ queryKey: qk.handoffsActive });
  };
  const sendCode = useMutation({
    mutationFn: (c: string) => api.handoffs.code(handoff.id, c),
    onSuccess: () => {
      setCode("");
      refresh();
    },
  });
  const show = useMutation({ mutationFn: () => api.handoffs.show(handoff.id), onSettled: refresh });
  const cancel = useMutation({ mutationFn: () => api.handoffs.cancel(handoff.id), onSettled: refresh });

  const kind = HANDOFF_KIND[handoff.kind] ?? HANDOFF_KIND.check;
  const checking = handoff.status === "checking_code";
  const urgent = left > 0 && left < 120;

  return (
    <section
      aria-label="Waiting for you"
      className="rounded-lg border border-warn/40 bg-warn-soft px-3.5 py-3 text-sm shadow-[0_1px_2px_rgba(0,0,0,0.04)]"
    >
      <div className="flex flex-wrap items-start gap-x-3 gap-y-2">
        <span className="mt-0.5 flex text-warn-text [&_svg]:size-4">{handoff.kind === "code" ? <KeyRound /> : <Hand />}</span>
        <div className="min-w-0 flex-1">
          <p className="font-medium text-fg">
            Waiting for you · {kind.title}
            <span className={`ml-2 font-mono text-xs tabular-nums ${urgent ? "text-crit-text" : "text-fg-3"}`}>{formatLeft(left)} left</span>
          </p>
          <p className="mt-0.5 text-fg-2">
            {handoff.kind === "code" ? (
              <>
                The portal sent a verification code{handoff.code_sent_to ? ` to ${handoff.code_sent_to}` : " to your email"}. Paste it here and Atlas Apply
                types it into the waiting form and submits.
              </>
            ) : handoff.kind === "assisted" ? (
              <>Atlas Apply filled the form and stopped before submitting. Check it, then click the portal's Submit button yourself.</>
            ) : (
              <>Atlas Apply doesn't solve these checks. Complete it yourself and Atlas Apply carries on and records the confirmation.</>
            )}{" "}
            {handoff.window
              ? "The browser window is open on the Mac running Atlas Apply, or use the live view below."
              : "Use the live view below; there's no browser window on the machine running Atlas Apply."}
          </p>
          {handoff.detail && (handoff.kind === "captcha" || handoff.kind === "check") && <p className="mt-1 text-xs text-fg-3">{handoff.detail}</p>}

          {handoff.kind === "code" && (
            <form
              className="mt-2.5 flex flex-wrap items-center gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                if (code.trim()) sendCode.mutate(code.trim());
              }}
            >
              <Input
                value={code}
                onChange={(e) => setCode(e.target.value)}
                placeholder={handoff.code_length ? `${handoff.code_length}-character code` : "Code"}
                aria-label="Verification code"
                autoComplete="one-time-code"
                spellCheck={false}
                autoFocus
                maxLength={40}
                disabled={checking}
                aria-invalid={Boolean(handoff.code_error || sendCode.error)}
                className="w-48 font-mono tracking-[0.15em]"
              />
              <Button type="submit" variant="primary" size="md" loading={sendCode.isPending || checking} disabled={!code.trim() || checking}>
                {checking ? "Checking…" : "Submit code"}
              </Button>
              {checking && (
                <span className="inline-flex items-center gap-1 text-xs text-fg-3">
                  <Loader2 className="size-3.5 animate-spin" /> Atlas Apply entered the code and pressed Submit; waiting for the portal
                </span>
              )}
            </form>
          )}
          {(handoff.code_error || sendCode.error) && (
            <p className="mt-1.5 text-xs text-crit-text" role="alert">
              {sendCode.error ? errorMessage(sendCode.error) : handoff.code_error}
              {handoff.code_attempts > 0 && !sendCode.error ? ` (attempt ${handoff.code_attempts})` : ""}
            </p>
          )}
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-1.5">
          {handoff.window && (
            <Button size="sm" leading={<MonitorUp />} loading={show.isPending} onClick={() => show.mutate()}>
              Show window
            </Button>
          )}
          {handoff.live && (
            <Button size="sm" leading={live ? <EyeOff /> : <Eye />} onClick={() => setLive((v) => !v)}>
              {live ? "Hide live view" : "Live view"}
            </Button>
          )}
          <Button size="sm" variant="ghost" leading={<X />} loading={cancel.isPending} onClick={() => cancel.mutate()}>
            Stop waiting
          </Button>
        </div>
      </div>
      {(show.error || cancel.error) && <p className="mt-1.5 text-xs text-crit-text">{errorMessage(show.error ?? cancel.error)}</p>}
      {live && handoff.live && <LiveView handoff={handoff} className="mt-3" />}
    </section>
  );
}
