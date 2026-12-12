import React from "react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Sidebar } from "@/components/dashboard/Sidebar";
import { WorkspaceNav } from "@/components/layout/WorkspaceNav";
import { AxiomThemeProvider } from "@/components/providers/AxiomThemeProvider";
import { useAuthStore } from "@/lib/auth-store";
import { useWorkspaceStore } from "@/lib/workspace-store";
import { authApi } from "@/lib/api/auth";
import { workspacesApi } from "@/lib/api/workspaces";
import { projectsApi } from "@/lib/api/projects";
import type { Workspace } from "@/types/workspace";

const { pushMock, mockWorkspaces } = vi.hoisted(() => {
  const pushMock = vi.fn();
  const mockWorkspaces = [
    {
      id: "ws-1",
      name: "AI Alignment Core",
      slug: "ai-alignment-core",
      description: "Core safety evaluations",
      owner_id: "user-123",
      organization_id: null,
      created_at: "2026-01-01T00:00:00Z",
    },
    {
      id: "ws-2",
      name: "Distributed Systems Lab",
      slug: "dist-sys-lab",
      description: "Scalability research",
      owner_id: "user-123",
      organization_id: null,
      created_at: "2026-01-02T00:00:00Z",
    },
  ];
  return { pushMock, mockWorkspaces };
});

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: pushMock }),
  usePathname: () => "/w/ws-1",
  useParams: () => ({ workspaceId: "ws-1" }),
}));

vi.mock("@/lib/api/auth", () => ({
  authApi: {
    logout: vi.fn().mockResolvedValue({ message: "Logged out" }),
    getPreferences: vi.fn().mockResolvedValue({ theme_preference: "system", max_search_results: 10, max_perspective_count: 3, is_persisted: true, created_at: null, updated_at: null }),
    updatePreferences: vi.fn(async (patch: { theme_preference?: string; max_search_results?: number; max_perspective_count?: number }) => ({
      theme_preference: patch.theme_preference ?? "system",
      max_search_results: patch.max_search_results ?? 10,
      max_perspective_count: patch.max_perspective_count ?? 3,
      is_persisted: true,
      created_at: null,
      updated_at: null,
    })),
    resetPreferences: vi.fn(),
  },
}));

vi.mock("@/lib/api/workspaces", () => ({
  workspacesApi: {
    listWorkspaces: vi.fn().mockResolvedValue(mockWorkspaces),
  },
}));

vi.mock("@/lib/api/projects", () => ({
  projectsApi: {
    listProjects: vi.fn().mockResolvedValue([
      { id: "proj-1", workspace_id: "ws-1", name: "Evaluation Matrix", description: "" },
      { id: "proj-2", workspace_id: "ws-1", name: "RLHF Policy Optimization", description: "" },
    ]),
  },
}));

function renderWithClient(ui: React.ReactElement) {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
      },
    },
  });

  return render(
    <QueryClientProvider client={queryClient}>
      <AxiomThemeProvider>{ui}</AxiomThemeProvider>
    </QueryClientProvider>
  );
}

const sidebarProps = {
  workspaceId: "ws-1",
  collapsed: false,
  onCollapsedChange: vi.fn(),
  mobileOpen: false,
  onMobileOpenChange: vi.fn(),
  resolvedTheme: "dark" as const,
};

describe("Warm Graphite Sidebar & WorkspaceNav Unit Tests", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useAuthStore.setState({
      isAuthenticated: true,
      accessToken: "mock-jwt",
      user: {
        id: "user-123",
        email: "lead.researcher@axiom.internal",
        full_name: "Dr. Elena Vance",
        role: "principal_investigator",
        is_active: true,
        created_at: "2026-01-01T00:00:00Z",
      },
    });

    useWorkspaceStore.setState({
      currentWorkspaceId: "ws-1",
      workspaces: mockWorkspaces as Workspace[],
    });
  });

  describe("Sidebar Brand & Navigation", () => {
    it("renders geometric monogram, wordmark, and active workspace label", () => {
      renderWithClient(<Sidebar {...sidebarProps} />);

      expect(screen.getAllByText("AXIOM").length).toBeGreaterThanOrEqual(1);
      expect(screen.getAllByText(/active workspace/i).length).toBeGreaterThanOrEqual(1);
    });

    it("renders all required navigation destinations with correct hrefs", () => {
      renderWithClient(<Sidebar {...sidebarProps} />);

      // Overview
      const overviewLink = screen.getAllByRole("link", { name: /overview/i })[0];
      expect(overviewLink.getAttribute("href")).toBe("/w/ws-1");

      // Projects
      const projectsLink = screen.getAllByRole("link", { name: /research projects/i })[0];
      expect(projectsLink.getAttribute("href")).toBe("/w/ws-1/projects");

      const newResearchLink = screen.getAllByRole("link", { name: "New Research" })[0];
      expect(newResearchLink.getAttribute("href")).toBe("/w/ws-1/research/new");

      // All Research
      const researchLink = screen.getAllByRole("link", { name: /all research/i })[0];
      expect(researchLink.getAttribute("href")).toBe("/w/ws-1/research");

      // Activity uses its dedicated workspace route.
      const activityLink = screen.getAllByRole("link", { name: /activity/i })[0];
      expect(activityLink.getAttribute("href")).toBe("/w/ws-1/activity");

      // Knowledge Base
      const kbLink = screen.getAllByRole("link", { name: /knowledge base/i })[0];
      expect(kbLink.getAttribute("href")).toBe("/w/ws-1/knowledge");
      expect(screen.getAllByText("Beta").length).toBeGreaterThanOrEqual(1);

      // Analytics uses its dedicated workspace page.
      const analyticsLink = screen.getAllByRole("link", { name: /analytics/i })[0];
      expect(analyticsLink.getAttribute("href")).toBe("/w/ws-1/analytics");
    });

    it("routes Settings into the workspace Settings page", () => {
      renderWithClient(<Sidebar {...sidebarProps} />);

      const link = screen.getAllByRole("link", { name: /settings/i })[0];
      expect(link.getAttribute("href")).toBe("/w/ws-1/settings");
      expect(screen.queryByText("Coming soon")).toBeNull();
    });

    it("keeps collapsed controls discoverable and removes unsupported enterprise copy", () => {
      const { container } = renderWithClient(<Sidebar {...sidebarProps} collapsed />);

      expect(screen.getAllByRole("button", { name: "Expand sidebar" }).length).toBeGreaterThan(0);
      expect(screen.getAllByRole("link", { name: "New Research" }).length).toBeGreaterThan(0);
      expect(screen.queryByText(/research enterprise|unlimited research agents/i)).toBeNull();
      const ids = Array.from(container.querySelectorAll("[id]"), (element) => element.id);
      expect(new Set(ids).size).toBe(ids.length);
    });

    it("displays honest dynamic user identity and handles logout correctly", async () => {
      renderWithClient(<Sidebar {...sidebarProps} />);

      // User name and role from store
      expect(screen.getAllByText("Dr. Elena Vance").length).toBeGreaterThanOrEqual(1);
      expect(screen.getAllByText("principal_investigator").length).toBeGreaterThanOrEqual(1);

      // Logout button click
      fireEvent.click(screen.getAllByRole("button", { name: /open account menu/i })[0]);
      const logoutBtn = screen.getAllByRole("button", { name: "Sign out" })[0];
      fireEvent.click(logoutBtn);

      await waitFor(() => {
        expect(authApi.logout).toHaveBeenCalled();
        expect(pushMock).toHaveBeenCalledWith("/login");
      });
    });

    it("exposes Light, Dark, and System through the existing appearance provider", async () => {
      renderWithClient(<Sidebar {...sidebarProps} />);
      fireEvent.click(screen.getAllByRole("button", { name: /open account menu/i })[0]);

      expect(screen.getByRole("group", { name: "Appearance" })).toBeTruthy();
      const lightButton = screen.getByRole("button", { name: /Light/ });
      await waitFor(() => expect(lightButton).not.toBeDisabled());
      fireEvent.click(lightButton);
      await waitFor(() => expect(lightButton.getAttribute("aria-pressed")).toBe("true"));
      expect(screen.getByRole("button", { name: /Dark/ })).toBeTruthy();
      expect(screen.getByRole("button", { name: /System/ })).toBeTruthy();
    });

    it("displays dynamic project count badge when projects load", async () => {
      renderWithClient(<Sidebar {...sidebarProps} />);

      await waitFor(() => {
        // Project count should show '2'
        expect(screen.getAllByText("2").length).toBeGreaterThanOrEqual(1);
      });
    });
  });

  describe("WorkspaceNav Dropdown", () => {
    it("renders real workspace options and handles switching", () => {
      renderWithClient(<WorkspaceNav />);

      const select = screen.getByRole("combobox") as HTMLSelectElement;
      expect(select.value).toBe("ws-1");

      // Select another workspace
      fireEvent.change(select, { target: { value: "ws-2" } });

      expect(pushMock).toHaveBeenCalledWith("/w/ws-2");
    });

    it("uses unique IDs for selector instances and keeps its visible focus boundary", () => {
      const { container } = renderWithClient(
        <>
          <WorkspaceNav />
          <WorkspaceNav collapsed />
        </>
      );

      const ids = Array.from(container.querySelectorAll("select"), (select) => select.id);
      expect(new Set(ids).size).toBe(ids.length);
      expect(container.querySelectorAll("label[for]").length).toBeGreaterThanOrEqual(2);
    });
  });
});
