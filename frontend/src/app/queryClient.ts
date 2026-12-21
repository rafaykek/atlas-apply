import { MutationCache, QueryCache, QueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { ApiError, errorMessage } from "@/lib/api";

declare module "@tanstack/react-query" {
  interface Register {
    mutationMeta: { silentError?: boolean; successMessage?: string };
  }
}

function shouldRetry(failureCount: number, error: unknown) {
  if (error instanceof ApiError && error.status >= 400 && error.status < 500) return false;
  return failureCount < 2;
}

export const queryClient = new QueryClient({
  queryCache: new QueryCache(),
  mutationCache: new MutationCache({
    onError: (error, _vars, _ctx, mutation) => {
      if (mutation.options.meta?.silentError) return;
      if (error instanceof ApiError && error.status === 401) return; // redirect handles it
      toast.error(errorMessage(error));
    },
    onSuccess: (_data, _vars, _ctx, mutation) => {
      const msg = mutation.options.meta?.successMessage;
      if (msg) toast.success(msg);
    },
  }),
  defaultOptions: {
    queries: {
      staleTime: 15_000,
      gcTime: 5 * 60_000,
      retry: shouldRetry,
      refetchOnWindowFocus: true,
    },
    mutations: { retry: false },
  },
});
