/** Shared queries used by the shell (nav counts, status) and several pages. */
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { qk } from "@/lib/queryKeys";

export function useOverview() {
  return useQuery({ queryKey: qk.overview, queryFn: api.overview, refetchInterval: 60_000 });
}

export function useApprovals() {
  return useQuery({ queryKey: qk.approvals, queryFn: api.approvals.list, refetchInterval: 30_000 });
}

export function useSystemStatus() {
  return useQuery({ queryKey: qk.system, queryFn: api.system.status, refetchInterval: 30_000 });
}

export function useNotifications() {
  return useQuery({
    queryKey: qk.notifications,
    queryFn: () => api.notifications.list({ limit: 30 }),
    refetchInterval: 30_000,
  });
}

export function useSettings() {
  return useQuery({ queryKey: qk.settings, queryFn: api.settings.get, staleTime: 60_000 });
}
