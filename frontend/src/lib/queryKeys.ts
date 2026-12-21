import type { Query } from "./api";

/** TanStack Query keys, one namespace per resource so invalidation is predictable. */
export const qk = {
  me: ["auth", "me"] as const,
  setupStatus: ["auth", "setup-status"] as const,
  system: ["system", "status"] as const,
  overview: ["overview"] as const,

  jobs: ["jobs"] as const,
  jobList: (q: Query) => ["jobs", "list", q] as const,
  jobFacets: ["jobs", "facets"] as const,
  job: (id: number) => ["jobs", "detail", id] as const,

  companies: ["companies"] as const,
  companyList: (q: Query) => ["companies", "list", q] as const,
  company: (id: number) => ["companies", "detail", id] as const,

  contacts: ["contacts"] as const,
  contactList: (q: Query) => ["contacts", "list", q] as const,
  contactBoard: ["contacts", "board"] as const,
  contact: (id: number) => ["contacts", "detail", id] as const,

  applications: ["applications"] as const,
  applicationList: (q: Query) => ["applications", "list", q] as const,
  applicationBoard: ["applications", "board"] as const,
  application: (id: number) => ["applications", "detail", id] as const,
  handoffsActive: ["handoffs", "active"] as const,
  extensionTokens: ["extension", "tokens"] as const,

  approvals: ["approvals"] as const,

  outreach: ["outreach"] as const,
  outreachList: (q: Query) => ["outreach", "list", q] as const,
  outreachItem: (id: number) => ["outreach", "detail", id] as const,

  documents: ["documents"] as const,
  documentList: (q: Query) => ["documents", "list", q] as const,
  document: (id: number) => ["documents", "detail", id] as const,
  masterCv: ["master-cv"] as const,

  profile: ["profile"] as const,
  profileRevisions: ["profile", "revisions"] as const,

  activity: (q: Query) => ["activity", q] as const,
  tasks: (q: Query) => ["tasks", q] as const,
  agents: ["agents"] as const,
  schedules: ["schedules"] as const,

  settings: ["settings"] as const,
  modelChoices: ["settings", "model-choices"] as const,
  integrations: ["integrations"] as const,

  notifications: ["notifications"] as const,
  sources: ["sources"] as const,
  sourceRuns: (q: Query) => ["source-runs", q] as const,
  costs: (days: number) => ["costs", days] as const,
  audit: (q: Query) => ["audit", q] as const,
  strategy: ["strategy"] as const,
  conversations: (q: Query) => ["conversations", q] as const,
};
