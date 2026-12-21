/**
 * Typed fetch wrapper for the Atlas Apply API (same origin; cookie session; CSRF header on mutations).
 * Every endpoint in docs/API.md has a function here so screens never build URLs by hand.
 */
import type * as T from "./types";

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;
  readonly body: unknown;

  constructor(status: number, detail: string, body: unknown) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.body = body;
  }

  get isNotFound() {
    return this.status === 404;
  }
  get isUnauthorized() {
    return this.status === 401;
  }
  get isConflict() {
    return this.status === 409;
  }
}

export const UNAUTHORIZED_EVENT = "atlas:unauthorized";

type QueryValue = string | number | boolean | null | undefined | (string | number)[];
export type Query = Record<string, QueryValue>;

export function buildQuery(query?: Query): string {
  if (!query) return "";
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null || value === "") continue;
    if (Array.isArray(value)) {
      if (value.length === 0) continue;
      params.set(key, value.join(","));
    } else {
      params.set(key, String(value));
    }
  }
  const s = params.toString();
  return s ? `?${s}` : "";
}

function extractDetail(body: unknown, fallback: string): string {
  if (body && typeof body === "object" && "detail" in body) {
    const detail = (body as { detail: unknown }).detail;
    if (typeof detail === "string") return detail;
    // FastAPI validation errors: [{loc, msg, type}]
    if (Array.isArray(detail) && detail.length > 0) {
      return detail
        .slice(0, 3)
        .map((d) => {
          const item = d as { loc?: unknown[]; msg?: string };
          const field = Array.isArray(item.loc) ? item.loc.filter((p) => p !== "body").join(".") : "";
          return field ? `${field}: ${item.msg ?? "invalid"}` : (item.msg ?? "Invalid input");
        })
        .join("; ");
    }
  }
  return fallback;
}

interface RequestOptions {
  query?: Query;
  body?: unknown;
  form?: FormData;
  signal?: AbortSignal;
}

async function request<R>(method: string, path: string, opts: RequestOptions = {}): Promise<R> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (method !== "GET" && method !== "HEAD") headers["X-Atlas-CSRF"] = "1";
  let body: BodyInit | undefined;
  if (opts.form) {
    body = opts.form;
  } else if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.body);
  }

  let res: Response;
  try {
    res = await fetch(`${path}${buildQuery(opts.query)}`, {
      method,
      headers,
      body,
      credentials: "include",
      signal: opts.signal,
    });
  } catch (err) {
    if ((err as Error).name === "AbortError") throw err;
    throw new ApiError(0, "Can't reach the Atlas Apply API. Is the server running?", null);
  }

  const text = await res.text();
  let parsed: unknown = null;
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = text;
    }
  }

  if (!res.ok) {
    const fallback =
      res.status === 404
        ? "Not found"
        : res.status === 403
          ? "You don't have permission to do that"
          : res.status >= 500
            ? `Server error (${res.status})`
            : `Request failed (${res.status})`;
    const error = new ApiError(res.status, extractDetail(parsed, fallback), parsed);
    if (res.status === 401 && !path.startsWith("/api/auth/login")) {
      window.dispatchEvent(new CustomEvent(UNAUTHORIZED_EVENT));
    }
    throw error;
  }
  return parsed as R;
}

const get = <R>(path: string, query?: Query, signal?: AbortSignal) => request<R>("GET", path, { query, signal });
const post = <R>(path: string, body?: unknown) => request<R>("POST", path, { body: body ?? {} });
const put = <R>(path: string, body?: unknown) => request<R>("PUT", path, { body });
const patch = <R>(path: string, body?: unknown) => request<R>("PATCH", path, { body });
const del = <R>(path: string) => request<R>("DELETE", path);

export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.detail;
  if (err instanceof Error) return err.message;
  return "Something went wrong";
}

// ---------------------------------------------------------------------------------------------
// Endpoints
// ---------------------------------------------------------------------------------------------

export const api = {
  auth: {
    setupStatus: () => get<T.SetupStatus>("/api/auth/setup-status"),
    setup: (body: { email: string; password: string; name?: string; setup_token?: string }) =>
      post<T.User>("/api/auth/setup", body),
    login: (body: { email: string; password: string }) => post<T.User>("/api/auth/login", body),
    logout: () => post<T.Ok>("/api/auth/logout"),
    me: () => get<T.User>("/api/auth/me"),
    changePassword: (body: { current_password: string; new_password: string }) =>
      post<T.Ok>("/api/auth/change-password", body),
  },

  system: {
    status: () => get<T.SystemStatus>("/api/system/status"),
  },

  overview: () => get<T.Overview>("/api/overview"),

  jobs: {
    list: (q: Query, signal?: AbortSignal) => get<T.Paged<T.JobSummary>>("/api/jobs", q, signal),
    facets: (q?: Query) => get<T.JobFacets>("/api/jobs/facets", q),
    get: (id: number) => get<T.JobDetail>(`/api/jobs/${id}`),
    update: (id: number, body: T.JobPatch) => patch<T.JobDetail>(`/api/jobs/${id}`, body),
    prepareApplication: (id: number) => post<T.TaskRef>(`/api/jobs/${id}/prepare-application`),
    rescore: (id: number) => post<T.TaskRef>(`/api/jobs/${id}/rescore`),
    verify: (id: number) => post<T.TaskRef>(`/api/jobs/${id}/verify`),
  },

  companies: {
    list: (q: Query, signal?: AbortSignal) => get<T.Paged<T.CompanySummary>>("/api/companies", q, signal),
    get: (id: number) => get<T.CompanyDetail>(`/api/companies/${id}`),
    create: (body: T.CompanyCreate) => post<T.CompanyDetail>("/api/companies", body),
    update: (id: number, body: { track_jobs?: boolean; notes?: string; ats_type?: string; ats_slug?: string }) =>
      patch<T.CompanyDetail>(`/api/companies/${id}`, body),
    research: (id: number) => post<T.TaskRef>(`/api/companies/${id}/research`),
    discoverContacts: (id: number) => post<T.TaskRef>(`/api/companies/${id}/discover-contacts`),
  },

  contacts: {
    list: (q: Query, signal?: AbortSignal) => get<T.Paged<T.ContactSummary>>("/api/contacts", q, signal),
    board: () => get<T.ContactBoard>("/api/contacts/board"),
    get: (id: number) => get<T.ContactDetail>(`/api/contacts/${id}`),
    create: (body: T.ContactCreate) => post<T.ContactDetail>("/api/contacts", body),
    update: (id: number, body: T.ContactPatch) => patch<T.ContactDetail>(`/api/contacts/${id}`, body),
    draftOutreach: (id: number, body: { job_id?: number; kind?: string } = {}) =>
      post<T.TaskRef>(`/api/contacts/${id}/draft-outreach`, body),
  },

  applications: {
    list: (q: Query, signal?: AbortSignal) => get<T.Paged<T.ApplicationSummary>>("/api/applications", q, signal),
    board: () => get<T.ApplicationBoard>("/api/applications/board"),
    get: (id: number) => get<T.ApplicationDetail>(`/api/applications/${id}`),
    update: (id: number, body: T.ApplicationPatch) => patch<T.ApplicationDetail>(`/api/applications/${id}`, body),
    approve: (id: number) => post<T.ApplicationDetail>(`/api/applications/${id}/approve`),
    reject: (id: number, reason?: string) => post<T.ApplicationDetail>(`/api/applications/${id}/reject`, { reason }),
    pause: (id: number) => post<T.ApplicationDetail>(`/api/applications/${id}/pause`),
    resume: (id: number) => post<T.ApplicationDetail>(`/api/applications/${id}/resume`),
    regenerate: (id: number, what: T.RegenerateWhat, instructions?: string) =>
      post<T.TaskRef>(`/api/applications/${id}/regenerate`, { what, instructions }),
    markSubmitted: (id: number, body: { note: string; confirmation_url?: string }) =>
      post<T.ApplicationDetail>(`/api/applications/${id}/mark-submitted`, body),
    retrySubmit: (id: number) => post<T.ApplicationDetail>(`/api/applications/${id}/retry-submit`),
    openForm: (id: number) => post<T.ApplicationDetail>(`/api/applications/${id}/open-form`),
  },

  extension: {
    tokens: () => get<T.ExtensionToken[]>("/api/extension/tokens"),
    createToken: (name: string) => post<T.ExtensionTokenCreated>("/api/extension/tokens", { name }),
    revokeToken: (id: number) => del<T.ExtensionToken>(`/api/extension/tokens/${id}`),
  },

  handoffs: {
    active: () => get<T.Handoff[]>("/api/handoffs/active"),
    get: (id: number) => get<T.Handoff>(`/api/handoffs/${id}`),
    code: (id: number, code: string) => post<T.Handoff>(`/api/handoffs/${id}/code`, { code }),
    input: (id: number, body: T.HandoffInput) => post<void>(`/api/handoffs/${id}/input`, body),
    show: (id: number) => post<T.Handoff>(`/api/handoffs/${id}/show`),
    cancel: (id: number) => post<T.Handoff>(`/api/handoffs/${id}/cancel`),
  },

  approvals: {
    list: () => get<T.Approvals>("/api/approvals"),
    bulk: (body: { application_ids?: number[]; outreach_ids?: number[]; action: T.BulkAction }) =>
      post<T.BulkResult>("/api/approvals/bulk", body),
  },

  humanRequests: {
    answer: (id: number, body: { answer: string; remember?: boolean }) =>
      post<T.HumanRequest>(`/api/human-requests/${id}/answer`, body),
    dismiss: (id: number) => post<T.HumanRequest>(`/api/human-requests/${id}/dismiss`),
  },

  outreach: {
    list: (q: Query, signal?: AbortSignal) => get<T.Paged<T.OutreachSummary>>("/api/outreach", q, signal),
    get: (id: number) => get<T.OutreachDetail>(`/api/outreach/${id}`),
    update: (id: number, body: { subject?: string; body?: string; to_address?: string }) =>
      patch<T.OutreachDetail>(`/api/outreach/${id}`, body),
    approve: (id: number) => post<T.OutreachDetail>(`/api/outreach/${id}/approve`),
    reject: (id: number, reason?: string) => post<T.OutreachDetail>(`/api/outreach/${id}/reject`, { reason }),
    markSent: (id: number) => post<T.OutreachDetail>(`/api/outreach/${id}/mark-sent`),
  },

  documents: {
    list: (q: Query, signal?: AbortSignal) => get<T.Paged<T.DocumentSummary>>("/api/documents", q, signal),
    get: (id: number) => get<T.DocumentDetail>(`/api/documents/${id}`),
    update: (id: number, body: { text?: string; content?: Record<string, unknown>; status?: string }) =>
      patch<T.DocumentDetail>(`/api/documents/${id}`, body),
    fileUrl: (id: number, format: "pdf" | "docx" | "md" = "pdf", inline = false) =>
      `/api/documents/${id}/file${buildQuery({ format, inline: inline ? 1 : undefined })}`,
  },

  masterCv: {
    list: () => get<T.MasterCVList>("/api/master-cv"),
    upload: (file: File) => {
      const form = new FormData();
      form.append("file", file);
      return request<T.MasterCV>("POST", "/api/master-cv", { form });
    },
    fileUrl: (id: number) => `/api/master-cv/${id}/file`,
  },

  profile: {
    get: () => get<T.Profile>("/api/profile"),
    put: (data: T.ProfileData, reason: string) => put<T.Profile>("/api/profile", { data, reason }),
    updateDefaults: (body: Partial<T.ApplicationDefaults>) =>
      patch<T.Profile>("/api/profile/application-defaults", body),
    revisions: () => get<T.ProfileRevision[]>("/api/profile/revisions"),
    addAnswer: (body: { key: string; question: string; answer: string }) =>
      post<T.Profile>("/api/profile/answer-bank", body),
    deleteAnswer: (key: string) => del<T.Profile>(`/api/profile/answer-bank/${encodeURIComponent(key)}`),
  },

  activity: {
    list: (q: Query) => get<T.ActivityPage>("/api/activity", q),
    streamUrl: (afterId?: number) => `/api/activity/stream${buildQuery({ after_id: afterId })}`,
  },

  tasks: {
    list: (q: Query) => get<T.Paged<T.TaskOut>>("/api/tasks", q),
    retry: (id: number) => post<T.TaskOut>(`/api/tasks/${id}/retry`),
    cancel: (id: number) => post<T.TaskOut>(`/api/tasks/${id}/cancel`),
  },

  agents: () => get<T.AgentStatus[]>("/api/agents"),

  schedules: {
    list: () => get<T.Schedule[]>("/api/schedules"),
    update: (name: string, body: { enabled: boolean }) =>
      patch<T.Schedule>(`/api/schedules/${encodeURIComponent(name)}`, body),
    run: (name: string) => post<T.TaskRef>(`/api/schedules/${encodeURIComponent(name)}/run`),
  },

  settings: {
    get: () => get<T.Settings>("/api/settings"),
    update: <K extends T.SettingsSection>(section: K, body: Partial<T.Settings[K]>) =>
      put<T.Settings[K]>(`/api/settings/${section}`, body),
    modelChoices: () => get<T.ModelChoice[]>("/api/settings/model-choices"),
  },

  integrations: {
    list: () => get<T.Integration[]>("/api/integrations"),
    update: (provider: string, body: { values: Record<string, string>; enabled?: boolean }) =>
      put<T.Integration>(`/api/integrations/${provider}`, body),
    test: (provider: string) => post<{ ok: boolean; message: string }>(`/api/integrations/${provider}/test`),
    remove: (provider: string) => del<T.Ok>(`/api/integrations/${provider}`),
  },

  notifications: {
    list: (q: Query = {}) => get<T.NotificationList>("/api/notifications", q),
    read: (id: number) => post<T.Ok>(`/api/notifications/${id}/read`),
    readAll: () => post<T.Ok>("/api/notifications/read-all"),
  },

  sources: {
    list: () => get<T.SourceInfo[]>("/api/sources"),
    update: (name: string, body: { enabled: boolean }) => patch<T.SourceInfo>(`/api/sources/${name}`, body),
    run: (name: string) => post<T.TaskRef>(`/api/sources/${name}/run`),
    runs: (q: Query) => get<T.Paged<T.SourceRun>>("/api/source-runs", q),
  },

  costs: (days = 30) => get<T.Costs>("/api/costs", { days }),
  audit: (q: Query) => get<T.Paged<T.AuditEntry>>("/api/audit", q),

  strategy: {
    reports: () => get<T.StrategyReport[]>("/api/strategy/reports"),
    run: () => post<T.TaskRef>("/api/strategy/run"),
  },

  conversations: (q: Query) => get<T.Paged<T.Correspondence>>("/api/conversations", q),
  inboxSync: () => post<T.TaskRef>("/api/inbox/sync"),
};
