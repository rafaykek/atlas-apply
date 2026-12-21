import { QueryClientProvider } from "@tanstack/react-query";
import { lazy, type ReactNode } from "react";
import { createBrowserRouter, Navigate, RouterProvider } from "react-router";
import { AppShell } from "@/components/layout/AppShell";
import { TooltipProvider } from "@/components/ui";
import { AuthGate } from "@/features/auth/AuthGate";
import { LoginPage, SetupPage } from "@/features/auth/AuthPages";
import { ThemeProvider } from "@/hooks/useTheme";
import { ActivityStreamProvider } from "./ActivityStream";
import { NotFoundPage } from "./NotFound";
import { queryClient } from "./queryClient";

const OverviewPage = lazy(() => import("@/features/overview/OverviewPage"));
const ApprovalsPage = lazy(() => import("@/features/approvals/ApprovalsPage"));
const JobsPage = lazy(() => import("@/features/jobs/JobsPage"));
const JobDetailPage = lazy(() => import("@/features/jobs/JobDetailPage"));
const CompaniesPage = lazy(() => import("@/features/companies/CompaniesPage"));
const CompanyDetailPage = lazy(() => import("@/features/companies/CompanyDetailPage"));
const ContactsPage = lazy(() => import("@/features/contacts/ContactsPage"));
const ApplicationsPage = lazy(() => import("@/features/applications/ApplicationsPage"));
const ApplicationDetailPage = lazy(() => import("@/features/applications/ApplicationDetailPage"));
const DocumentsPage = lazy(() => import("@/features/documents/DocumentsPage"));
const DocumentDetailPage = lazy(() => import("@/features/documents/DocumentDetailPage"));
const ActivityPage = lazy(() => import("@/features/activity/ActivityPage"));
const SettingsPage = lazy(() => import("@/features/settings/SettingsPage"));

function Protected({ children }: { children: ReactNode }) {
  return (
    <AuthGate>
      <ActivityStreamProvider enabled>{children}</ActivityStreamProvider>
    </AuthGate>
  );
}

const router = createBrowserRouter([
  { path: "/login", element: <LoginPage /> },
  { path: "/setup", element: <SetupPage /> },
  {
    element: (
      <Protected>
        <AppShell />
      </Protected>
    ),
    children: [
      { index: true, element: <OverviewPage /> },
      { path: "approvals", element: <ApprovalsPage /> },
      { path: "jobs", element: <JobsPage preset="all" /> },
      { path: "jobs/:id", element: <JobDetailPage /> },
      { path: "relocation", element: <JobsPage preset="relocation" /> },
      { path: "remote", element: <JobsPage preset="remote" /> },
      { path: "companies", element: <CompaniesPage /> },
      { path: "companies/:id", element: <CompanyDetailPage /> },
      { path: "contacts", element: <ContactsPage /> },
      { path: "applications", element: <ApplicationsPage /> },
      { path: "applications/:id", element: <ApplicationDetailPage /> },
      { path: "documents", element: <DocumentsPage /> },
      { path: "documents/:id", element: <DocumentDetailPage /> },
      { path: "activity", element: <ActivityPage /> },
      { path: "settings", element: <Navigate to="/settings/profile" replace /> },
      { path: "settings/:tab", element: <SettingsPage /> },
      { path: "*", element: <NotFoundPage /> },
    ],
  },
]);

export function App() {
  return (
    <ThemeProvider>
      <QueryClientProvider client={queryClient}>
        <TooltipProvider delayDuration={350} skipDelayDuration={150}>
          <RouterProvider router={router} />
        </TooltipProvider>
      </QueryClientProvider>
    </ThemeProvider>
  );
}
