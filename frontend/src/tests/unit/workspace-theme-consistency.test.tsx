import React from "react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import WorkspaceLayout from "@/app/w/[workspaceId]/layout";
import { AxiomThemeProvider, useAxiomTheme } from "@/components/providers/AxiomThemeProvider";
import { ProjectActionMenu } from "@/components/projects/ProjectManagement";
import { ResearchListingActions } from "@/components/research/ResearchListingActions";
import { Breadcrumbs } from "@/components/navigation/Breadcrumbs";
import { Button } from "@/components/ui/Button";
import { Alert } from "@/components/ui/Alert";
import { Badge } from "@/components/ui/Badge";
import { Card, CardTitle } from "@/components/ui/Card";
import { Input } from "@/components/ui/Input";
import { useAuthStore } from "@/lib/auth-store";
import { useWorkspaceStore } from "@/lib/workspace-store";
import { workspacesApi } from "@/lib/api/workspaces";
import { authApi } from "@/lib/api/auth";
import type { Project } from "@/types/project";
import type { ResearchListingItem } from "@/types/research";

const navigationState = vi.hoisted(() => ({
  pathname: "/w/ws-1/projects",
  workspaceId: "ws-1",
  push: vi.fn(),
  replace: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: navigationState.push, replace: navigationState.replace }),
  usePathname: () => navigationState.pathname,
  useParams: () => ({ workspaceId: navigationState.workspaceId }),
}));

vi.mock("@/lib/api/workspaces", () => ({
  workspacesApi: {
    getWorkspace: vi.fn(),
    listWorkspaces: vi.fn(),
  },
}));

vi.mock("@/lib/api/projects", () => ({
  projectsApi: {
    listProjects: vi.fn().mockResolvedValue([]),
  },
}));

vi.mock("@/lib/api/auth", () => ({
  authApi: {
    logout: vi.fn().mockResolvedValue({ message: "ok" }),
    getPreferences: vi.fn(),
    updatePreferences: vi.fn(),
    resetPreferences: vi.fn(),
  },
}));

function ThemeSwitcherHarness() {
  const { setPreference, preferencesLoaded, isSaving } = useAxiomTheme();
  return (
    <div>
      <button type="button" disabled={!preferencesLoaded || isSaving} onClick={() => setPreference("light")}>
        Switch to light
      </button>
      <button type="button" disabled={!preferencesLoaded || isSaving} onClick={() => setPreference("dark")}>
        Switch to dark
      </button>
    </div>
  );
}

function renderWithWorkspaceProviders(ui: React.ReactElement) {
  const client = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
    },
  });

  return render(
    <QueryClientProvider client={client}>
      <AxiomThemeProvider>{ui}</AxiomThemeProvider>
    </QueryClientProvider>
  );
}

const sampleProject: Project = {
  id: "proj-1",
  workspace_id: "ws-1",
  name: "Verification Suite",
  description: "Theme scope regression check",
  created_at: "2026-11-01T10:00:00Z",
  updated_at: "2026-11-01T10:00:00Z",
};

const sampleListingJob: ResearchListingItem = {
  id: "job-1",
  workspace_id: "ws-1",
  project_id: "proj-1",
  project_name: "Verification Suite",
  project_available: true,
  topic_label: "Theme Propagation Verification",
  status: "completed",
  engine_type: "native",
  engine_family: "native",
  created_at: "2026-11-01T10:00:00Z",
  updated_at: "2026-11-01T10:05:00Z",
  completed_at: "2026-11-01T10:05:00Z",
  execution_time_seconds: 120,
  report_available: true,
  has_polished_report: true,
  has_draft_report: false,
};

describe("Global Workspace Theme Consistency", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(authApi.getPreferences).mockResolvedValue({ theme_preference: "light", max_search_results: 10, max_perspective_count: 3, is_persisted: true, created_at: null, updated_at: null });
    vi.mocked(authApi.updatePreferences).mockImplementation(async (changes) => ({ theme_preference: changes.theme_preference ?? "light", max_search_results: 10, max_perspective_count: 3, is_persisted: true, created_at: null, updated_at: null }));
    window.localStorage.clear();
    navigationState.pathname = "/w/ws-1/projects";
    navigationState.workspaceId = "ws-1";

    useAuthStore.setState({
      isInitializing: false,
      isAuthenticated: true,
      accessToken: "token",
      user: {
        id: "user-theme-1",
        email: "researcher@axiom.dev",
        full_name: "Dr. Morgan",
        role: "researcher",
        is_active: true,
        created_at: "2026-01-01T00:00:00Z",
      },
    });
    useWorkspaceStore.setState({
      currentWorkspaceId: "ws-1",
      workspaces: [
        {
          id: "ws-1",
          name: "Core Lab",
          slug: "core-lab",
          description: "Lab",
          owner_id: "user-theme-1",
          organization_id: null,
          created_at: "2026-01-01T00:00:00Z",
        },
      ],
    });
    vi.mocked(workspacesApi.getWorkspace).mockResolvedValue({
      id: "ws-1",
      name: "Core Lab",
      slug: "core-lab",
      description: "Lab",
      owner_id: "user-theme-1",
      organization_id: null,
      created_at: "2026-01-01T00:00:00Z",
    });
    vi.mocked(workspacesApi.listWorkspaces).mockResolvedValue([
      {
        id: "ws-1",
        name: "Core Lab",
        slug: "core-lab",
        description: "Lab",
        owner_id: "user-theme-1",
        organization_id: null,
        created_at: "2026-01-01T00:00:00Z",
      },
    ]);
  });

  it.each([
    "/w/ws-1",
    "/w/ws-1/projects",
    "/w/ws-1/projects/proj-1",
    "/w/ws-1/knowledge",
    "/w/ws-1/research",
    "/w/ws-1/research/new",
    "/w/ws-1/activity",
  ])(
    "applies .axiom-design-scope and resolved theme across main workspace content for %s",
    async (routePath) => {
      navigationState.pathname = routePath;
      window.localStorage.setItem("axiom:appearance:v1:user-theme-1", "light");

      const { container } = renderWithWorkspaceProviders(
        <WorkspaceLayout>
          <div data-testid="page-body">
            <ThemeSwitcherHarness />
          </div>
        </WorkspaceLayout>
      );

      await waitFor(() => {
        expect(screen.getByTestId("page-body")).toBeDefined();
      });

      const shell = container.querySelector<HTMLElement>("[data-axiom-theme]");
      expect(shell).not.toBeNull();
      expect(shell?.className).toContain("axiom-design-scope");
      expect(shell?.getAttribute("data-axiom-theme")).toBe("light");
      expect(shell?.contains(screen.getByTestId("page-body"))).toBe(true);

      const switchButton = screen.getByRole("button", { name: "Switch to dark" });
      await waitFor(() => expect(switchButton).not.toHaveProperty("disabled", true));
      fireEvent.click(switchButton);
      await waitFor(() => expect(shell?.getAttribute("data-axiom-theme")).toBe("dark"));
    }
  );

  it("keeps WorkspaceShell scoped on loading and error states", async () => {
    window.localStorage.setItem("axiom:appearance:v1:user-theme-1", "light");
    vi.mocked(workspacesApi.getWorkspace).mockReturnValueOnce(new Promise(() => {}));

    const { container, unmount } = renderWithWorkspaceProviders(
      <WorkspaceLayout>
        <div>Content</div>
      </WorkspaceLayout>
    );

    const loadingShell = container.querySelector<HTMLElement>("[data-axiom-theme]");
    expect(loadingShell?.className).toContain("axiom-design-scope");
    expect(loadingShell?.getAttribute("data-axiom-theme")).toBe("light");
    unmount();

    vi.mocked(workspacesApi.getWorkspace).mockRejectedValueOnce(new Error("Forbidden"));
    const errorRender = renderWithWorkspaceProviders(
      <WorkspaceLayout>
        <div>Content</div>
      </WorkspaceLayout>
    );

    await waitFor(() => {
      expect(screen.getByText("Unable to access workspace")).toBeDefined();
    });
    const errorShell = errorRender.container.querySelector<HTMLElement>("[data-axiom-theme]");
    expect(errorShell?.className).toContain("axiom-design-scope");
    expect(errorShell?.getAttribute("data-axiom-theme")).toBe("light");
  });

  it("syncs portalled ProjectActionMenu and ResearchListingActions theme wrappers dynamically", () => {
    function DynamicScope({ children }: { children: React.ReactNode }) {
      const [theme, setTheme] = React.useState<"light" | "dark">("light");
      return (
        <div className="axiom-design-scope" data-axiom-theme={theme}>
          <button type="button" onClick={() => setTheme("dark")}>
            Toggle dark
          </button>
          {children}
        </div>
      );
    }

    render(
      <DynamicScope>
        <ProjectActionMenu
          workspaceId="ws-1"
          project={sampleProject}
          onEdit={vi.fn()}
          onDelete={vi.fn()}
        />
        <ResearchListingActions
          workspaceId="ws-1"
          job={sampleListingJob}
          canManage
          onCancel={vi.fn()}
        />
      </DynamicScope>
    );

    fireEvent.click(screen.getByLabelText("Actions for Verification Suite"));
    const projectMenu = screen.getByRole("menu", { name: "Project actions for Verification Suite" });
    expect(projectMenu.parentElement?.className).toContain("axiom-design-scope");
    expect(projectMenu.parentElement?.getAttribute("data-axiom-theme")).toBe("light");

    fireEvent.click(screen.getByRole("button", { name: "Toggle dark" }));
    return waitFor(() => {
      expect(projectMenu.parentElement?.getAttribute("data-axiom-theme")).toBe("dark");
    }).then(() => {
      fireEvent.click(screen.getByLabelText("Actions for Theme Propagation Verification"));
      const listingMenu = screen.getByRole("menu", { name: "Research actions for Theme Propagation Verification" });
      expect(listingMenu.parentElement?.className).toContain("axiom-design-scope");
      expect(listingMenu.parentElement?.getAttribute("data-axiom-theme")).toBe("dark");
    });
  });

  it("uses CSS-variable semantic tokens rather than hardcoded dark Tailwind classes on shared UI primitives", () => {
    const { container } = render(
      <div className="axiom-design-scope" data-axiom-theme="light">
        <Breadcrumbs items={[{ label: "Workspace", href: "/w/ws-1" }, { label: "Knowledge Base" }]} />
        <Card>
          <CardTitle>Title</CardTitle>
          <Input label="Project Name" />
          <Alert variant="warning" title="Notice">Body</Alert>
          <Badge variant="success">Indexed</Badge>
          <Button variant="neutralPrimary">Primary</Button>
          <Button variant="neutralSecondary">Secondary</Button>
          <Button variant="mutedDanger">Delete</Button>
        </Card>
      </div>
    );

    const html = container.innerHTML;
    expect(html).not.toContain("dark:bg-slate-900");
    expect(html).not.toContain("dark:text-slate-100");
    expect(html).not.toContain("bg-zinc-900");
    expect(html).not.toContain("bg-zinc-200");
    expect(html).toContain("--axiom-surface-elevated");
    expect(html).toContain("--axiom-neutral-btn-bg");
  });
});
