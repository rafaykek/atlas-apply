import type { ReactNode } from "react";
import { Navigate, NavLink, useParams } from "react-router";
import { useSystemStatus } from "@/app/queries";
import { Dot } from "@/components/ui";
import { cn } from "@/lib/cn";
import { AutomationSettings, BudgetSettings, CompensationSettings, NotificationSettings, ScheduleSettings, ScoringSettings, SearchSettings } from "./PrefsSections";
import { ExtensionSettings } from "./ExtensionSettings";
import { ProfileSettings } from "./ProfileSettings";
import { IntegrationsSettings, SecuritySettings, SourcesSettings } from "./SystemSections";

interface TabDef {
  id: string;
  label: string;
  title: string;
  description: string;
  render: () => ReactNode;
}

const GROUPS: { label: string; tabs: TabDef[] }[] = [
  {
    label: "You",
    tabs: [
      { id: "profile", label: "Profile", title: "Profile", description: "The verified facts every document and form answer is built from.", render: () => <ProfileSettings /> },
      { id: "search", label: "Job search", title: "Job search", description: "What discovery looks for and where.", render: () => <SearchSettings /> },
      { id: "compensation", label: "Compensation", title: "Compensation", description: "Salary floors and targets for relocation and remote roles.", render: () => <CompensationSettings /> },
      { id: "scoring", label: "Scoring", title: "Scoring", description: "How matches and priorities are weighed against your goals.", render: () => <ScoringSettings /> },
    ],
  },
  {
    label: "Agents",
    tabs: [
      { id: "automation", label: "Automation & policies", title: "Automation & policies", description: "What agents may do on their own, daily caps and outreach etiquette.", render: () => <AutomationSettings /> },
      { id: "schedules", label: "Schedules", title: "Schedules", description: "How often recurring jobs run.", render: () => <ScheduleSettings /> },
      { id: "budgets", label: "Budgets & models", title: "Budgets & models", description: "LLM spend limits and which model each agent uses.", render: () => <BudgetSettings /> },
      { id: "sources", label: "Sources", title: "Sources", description: "Where jobs are discovered.", render: () => <SourcesSettings /> },
    ],
  },
  {
    label: "System",
    tabs: [
      { id: "integrations", label: "Integrations", title: "Integrations", description: "Connect Claude, email, inbox, Telegram and email discovery.", render: () => <IntegrationsSettings /> },
      { id: "extension", label: "Browser extension", title: "Browser extension", description: "Fill application forms in your own Chrome with what Atlas Apply prepared.", render: () => <ExtensionSettings /> },
      { id: "notifications", label: "Notifications", title: "Notifications", description: "Where and when Atlas Apply tells you things.", render: () => <NotificationSettings /> },
      { id: "security", label: "Security", title: "Security", description: "Password and audit log.", render: () => <SecuritySettings /> },
    ],
  },
];
const ALL = GROUPS.flatMap((g) => g.tabs);

export default function SettingsPage() {
  const { tab } = useParams();
  const status = useSystemStatus();
  const current = ALL.find((t) => t.id === tab);
  if (!current) return <Navigate to="/settings/profile" replace />;
  const integrationsNeedAttention = status.data ? !status.data.llm_configured : false;

  return (
    <div className="flex h-full min-h-0 flex-col md:flex-row">
      <nav aria-label="Settings" className="shrink-0 border-b border-line px-4 py-4 md:w-[220px] md:border-r md:border-b-0 md:px-3 md:py-5">
        <h1 className="px-2 text-lg font-semibold tracking-[-0.015em] text-fg md:text-base">Settings</h1>
        <div className="mt-3 flex gap-1 overflow-x-auto md:flex-col md:gap-4 md:overflow-visible">
          {GROUPS.map((g) => (
            <div key={g.label} className="flex gap-1 md:flex-col md:gap-0.5">
              <p className="hidden px-2 pb-1 text-2xs font-medium tracking-wide text-fg-4 uppercase md:block">{g.label}</p>
              {g.tabs.map((t) => (
                <NavLink
                  key={t.id}
                  to={`/settings/${t.id}`}
                  className={({ isActive }) =>
                    cn(
                      "flex h-7 shrink-0 items-center justify-between gap-2 rounded-md px-2 text-sm whitespace-nowrap transition-colors",
                      isActive ? "bg-surface-3 font-medium text-fg" : "text-fg-2 hover:bg-surface-2 hover:text-fg",
                    )
                  }
                >
                  {t.label}
                  {t.id === "integrations" && integrationsNeedAttention && <Dot tone="warn" />}
                </NavLink>
              ))}
            </div>
          ))}
        </div>
      </nav>
      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto max-w-[880px] px-6 py-6">
          <header className="mb-6">
            <h2 className="text-lg font-semibold tracking-[-0.015em] text-fg">{current.title}</h2>
            <p className="mt-0.5 text-sm text-fg-3">{current.description}</p>
          </header>
          <div key={current.id}>{current.render()}</div>
        </div>
      </div>
    </div>
  );
}
