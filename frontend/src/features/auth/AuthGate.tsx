import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, type ReactNode } from "react";
import { Navigate, useLocation, useNavigate } from "react-router";
import { LogoMark } from "@/components/layout/Logo";
import { Spinner } from "@/components/ui";
import { ApiError, UNAUTHORIZED_EVENT, api } from "@/lib/api";
import { qk } from "@/lib/queryKeys";

export function FullScreenLoader({ label = "Loading Atlas Apply" }: { label?: string }) {
  return (
    <div className="flex h-dvh flex-col items-center justify-center gap-4 bg-bg">
      <LogoMark className="size-7 opacity-90" />
      <Spinner className="size-4 text-fg-3" label={label} />
    </div>
  );
}

export function useMe() {
  return useQuery({ queryKey: qk.me, queryFn: api.auth.me, staleTime: 5 * 60_000, retry: false });
}

/** Gate for the authenticated app: first-run setup → login → app. */
export function AuthGate({ children }: { children: ReactNode }) {
  const location = useLocation();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const setup = useQuery({ queryKey: qk.setupStatus, queryFn: api.auth.setupStatus, staleTime: 60_000, retry: 1 });
  const me = useQuery({
    queryKey: qk.me,
    queryFn: api.auth.me,
    staleTime: 5 * 60_000,
    retry: false,
    enabled: setup.data ? !setup.data.needs_setup : setup.isError,
  });

  useEffect(() => {
    const onUnauthorized = () => {
      qc.clear();
      const next = location.pathname + location.search;
      navigate(`/login${next && next !== "/" ? `?next=${encodeURIComponent(next)}` : ""}`, { replace: true });
    };
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
  }, [location.pathname, location.search, navigate, qc]);

  if (setup.isLoading) return <FullScreenLoader />;
  if (setup.data?.needs_setup) return <Navigate to="/setup" replace />;
  if (me.isLoading || me.isPending) return <FullScreenLoader />;
  if (me.error) {
    if (me.error instanceof ApiError && me.error.status === 401) {
      const next = location.pathname + location.search;
      return <Navigate to={`/login${next && next !== "/" ? `?next=${encodeURIComponent(next)}` : ""}`} replace />;
    }
    return <ServerDown error={me.error} onRetry={() => void me.refetch()} />;
  }
  return <>{children}</>;
}

function ServerDown({ error, onRetry }: { error: unknown; onRetry: () => void }) {
  return (
    <div className="flex h-dvh flex-col items-center justify-center gap-3 bg-bg px-6 text-center">
      <LogoMark className="size-7" />
      <p className="text-sm font-medium text-fg">Atlas Apply can't reach its API</p>
      <p className="max-w-sm text-sm text-fg-3">
        {error instanceof ApiError ? error.detail : "The server isn't responding."} Start the API server, then retry.
      </p>
      <button onClick={onRetry} className="mt-1 text-sm text-accent-text hover:underline">
        Retry
      </button>
    </div>
  );
}
