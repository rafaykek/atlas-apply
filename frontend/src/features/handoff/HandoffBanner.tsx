/**
 * App-wide strip: a browser page is waiting for the user (a portal check or their final click). Shown on every
 * page except the waiting application's own, where the full "Waiting for you" panel is.
 */
import { useQuery } from "@tanstack/react-query";
import { Hand } from "lucide-react";
import { Link, useLocation } from "react-router";
import { api } from "@/lib/api";
import { qk } from "@/lib/queryKeys";
import type { Handoff } from "@/lib/types";
import { HANDOFF_KIND, formatLeft, useSecondsLeft } from "./HandoffPanel";

export function HandoffBanner() {
  const location = useLocation();
  const { data } = useQuery({
    queryKey: qk.handoffsActive,
    queryFn: api.handoffs.active,
    refetchInterval: (q) => ((q.state.data?.length ?? 0) > 0 ? 3_000 : 6_000),
    refetchIntervalInBackground: true,
    retry: false,
  });
  const here = /^\/applications\/(\d+)/.exec(location.pathname)?.[1];
  const items = (data ?? []).filter((h) => String(h.application_id) !== here).slice(0, 3);
  if (!items.length) return null;
  return (
    <div role="status" className="border-b border-warn/40 bg-warn-soft">
      {items.map((h) => (
        <BannerRow key={h.id} h={h} />
      ))}
    </div>
  );
}

function BannerRow({ h }: { h: Handoff }) {
  const left = useSecondsLeft(h.deadline);
  const what = HANDOFF_KIND[h.kind]?.short ?? "check needed";
  return (
    <div className="flex items-center gap-2 px-4 py-1.5 text-sm sm:px-6">
      <Hand className="size-4 shrink-0 text-warn-text" />
      <p className="min-w-0 flex-1 truncate text-fg">
        <span className="font-medium">Waiting for you:</span> {h.company_name ?? "Application"}
        {h.job_title ? ` · ${h.job_title}` : ""} <span className="text-fg-2">({what})</span>
      </p>
      <span className={`font-mono text-xs tabular-nums ${left < 120 ? "text-crit-text" : "text-fg-3"}`}>{formatLeft(left)}</span>
      <Link
        to={`/applications/${h.application_id}`}
        className="shrink-0 rounded-md bg-surface px-2 py-0.5 text-xs font-medium text-fg shadow-[0_1px_1px_rgba(0,0,0,0.06)] hover:bg-surface-2"
      >
        Open
      </Link>
    </div>
  );
}
