/** "Fill with Atlas Apply" Chrome extension: install steps and the tokens it connects with. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, KeyRound, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button, Callout, ConfirmDialog, Input, RelativeTime, Skeleton } from "@/components/ui";
import { api } from "@/lib/api";
import { qk } from "@/lib/queryKeys";
import type { ExtensionToken, ExtensionTokenCreated } from "@/lib/types";
import { FormGroup } from "./form";

export function ExtensionSettings() {
  const qc = useQueryClient();
  const tokens = useQuery({ queryKey: qk.extensionTokens, queryFn: api.extension.tokens });
  const [name, setName] = useState("Chrome on my Mac");
  const [created, setCreated] = useState<ExtensionTokenCreated | null>(null);
  const [revoking, setRevoking] = useState<ExtensionToken | null>(null);
  const create = useMutation({
    mutationFn: () => api.extension.createToken(name.trim() || "Chrome extension"),
    onSuccess: (t) => {
      setCreated(t);
      void qc.invalidateQueries({ queryKey: qk.extensionTokens });
    },
  });
  const revoke = useMutation({
    mutationFn: (id: number) => api.extension.revokeToken(id),
    onSettled: () => void qc.invalidateQueries({ queryKey: qk.extensionTokens }),
    meta: { successMessage: "Token revoked" },
  });
  const active = (tokens.data ?? []).filter((t) => !t.revoked_at);

  return (
    <div className="pb-10">
      <FormGroup
        title="Install"
        description="The extension fills an application form in your own Chrome with the answers and documents Atlas Apply prepared. It never clicks Submit: you check the form, complete any CAPTCHA, and submit it yourself. Then one click records the submission here with a screenshot."
      >
        <ol className="list-decimal space-y-1.5 py-4 pl-5 text-sm text-fg-2">
          <li>
            In Chrome, open <code className="rounded bg-surface-2 px-1 font-mono text-xs">chrome://extensions</code> and turn on <b>Developer mode</b>.
          </li>
          <li>
            Click <b>Load unpacked</b> and pick the <code className="rounded bg-surface-2 px-1 font-mono text-xs">extension</code> folder in the Atlas Apply project.
          </li>
          <li>Create a token below, then open the extension and paste this Atlas Apply address and the token.</li>
          <li>
            On an application form, click the extension and choose <b>Fill this form</b>. After you submit, choose <b>I submitted it</b>.
          </li>
        </ol>
      </FormGroup>

      <FormGroup title="Tokens" description="Each token lets one browser read your prepared applications and record submissions. Revoke a token you no longer use.">
        <div className="py-4">
          <form
            className="flex max-w-[480px] items-center gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              create.mutate();
            }}
          >
            <Input value={name} onChange={(e) => setName(e.target.value)} maxLength={100} aria-label="Token name" placeholder="Name, e.g. Chrome on my Mac" />
            <Button type="submit" variant="primary" leading={<KeyRound />} loading={create.isPending}>
              Create token
            </Button>
          </form>
          {created && (
            <Callout tone="good" className="mt-3" title="Copy this token now: Atlas Apply won't show it again">
              <div className="mt-1 flex flex-wrap items-center gap-2">
                <code className="rounded bg-surface px-2 py-1 font-mono text-xs break-all text-fg">{created.token}</code>
                <Button
                  size="sm"
                  leading={<Copy />}
                  onClick={() => {
                    void navigator.clipboard.writeText(created.token).then(() => toast.success("Token copied"));
                  }}
                >
                  Copy
                </Button>
              </div>
              <p className="mt-1.5 text-xs">
                Atlas Apply address for the extension: <code className="font-mono">{window.location.origin}</code>
              </p>
            </Callout>
          )}
        </div>
        {tokens.isLoading ? (
          <div className="py-3">
            <Skeleton className="h-5 w-1/2" />
          </div>
        ) : (
          active.map((t) => (
            <div key={t.id} className="flex items-center gap-3 py-2.5 text-sm">
              <div className="min-w-0 flex-1">
                <p className="text-fg">{t.name}</p>
                <p className="text-xs text-fg-3">
                  <span className="font-mono">{t.prefix}…</span> · created <RelativeTime iso={t.created_at} />
                  {t.last_used_at ? (
                    <>
                      {" "}
                      · last used <RelativeTime iso={t.last_used_at} />
                    </>
                  ) : (
                    " · never used"
                  )}
                </p>
              </div>
              <Button size="sm" variant="ghost" leading={<Trash2 />} onClick={() => setRevoking(t)}>
                Revoke
              </Button>
            </div>
          ))
        )}
        {!tokens.isLoading && !active.length && <p className="py-3 text-sm text-fg-3">No tokens yet.</p>}
      </FormGroup>
      <ConfirmDialog
        open={revoking !== null}
        onOpenChange={(o) => !o && setRevoking(null)}
        title="Revoke this token?"
        description="The browser using it can no longer read your applications. You can create a new token any time."
        confirmLabel="Revoke"
        confirmVariant="danger-solid"
        onConfirm={async () => {
          if (revoking) await revoke.mutateAsync(revoking.id).catch(() => undefined);
          setRevoking(null);
        }}
      />
    </div>
  );
}
