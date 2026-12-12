import React from "react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import IndividualProjectDashboardPage from "@/app/w/[workspaceId]/projects/[projectId]/page";
import { projectsApi } from "@/lib/api/projects";
import { researchApi } from "@/lib/api/research";
import { workspacesApi } from "@/lib/api/workspaces";
import { useAuthStore } from "@/lib/auth-store";

vi.mock("next/navigation", () => ({
  useParams: () => ({ workspaceId: "ws-1", projectId: "proj-1" }),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/w/ws-1/projects/proj-1",
}));

const mockProject = {
  id: "proj-1",
  workspace_id: "ws-1",
  name: "LLM Interpretability",
  description: "Sparse autoencoders and feature steering",
  created_at: "2026-11-01T12:00:00Z",
  updated_at: "2026-11-01T12:00:00Z",
};

const mockProjectJobs = [
  {
    id: "job-101",
    project_id: "proj-1",
    workspace_id: "ws-1",
    topic: "Monosemanticity in Deep Representations",
    engine_type: "storm",
    status: "completed",
    idempotency_key: "k-101",
    created_at: "2026-11-02T12:00:00Z",
    updated_at: "2026-11-02T12:30:00Z",
    polished_article: "# Monosemantic Features",
    draft_article: null,
    error_message: null,
    execution_time_seconds: 55,
  },
  {
    id: "job-102",
    project_id: "proj-1",
    workspace_id: "ws-1",
    topic: "Feature Steering in Safety Alignment",
    engine_type: "costorm",
    status: "running",
    idempotency_key: "k-102",
    created_at: "2026-11-03T12:00:00Z",
    updated_at: "2026-11-03T12:05:00Z",
    polished_article: null,
    draft_article: null,
    error_message: null,
    execution_time_seconds: null,
  },
];

describe("Individual Project Dashboard Unit Tests", () => {
  let queryClient: QueryClient;

  beforeEach(() => {
    queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    vi.restoreAllMocks();

    useAuthStore.getState().setSession("token-1", 900, {
      id: "user-1",
      email: "researcher@example.test",
      full_name: "Researcher User",
      is_active: true,
      is_verified: true,
      created_at: "2026-01-01T00:00:00Z",
    });
    vi.spyOn(projectsApi, "getProject").mockResolvedValue(mockProject as any);
    vi.spyOn(researchApi, "listJobs").mockResolvedValue(mockProjectJobs as any);
    vi.spyOn(workspacesApi, "listMembers").mockResolvedValue([
      { id: "mem-1", workspace_id: "ws-1", user_id: "user-1", role: "researcher", created_at: "2026-01-01T00:00:00Z" },
    ] as any);
  });

  const renderPage = () => {
    return render(
      <QueryClientProvider client={queryClient}>
        <IndividualProjectDashboardPage />
      </QueryClientProvider>
    );
  };

  it("renders project title, description, and scoped statistics", async () => {
    renderPage();

    const titles = await screen.findAllByText("LLM Interpretability");
    expect(titles.length).toBeGreaterThanOrEqual(1);
    expect(
      screen.getByText("Sparse autoencoders and feature steering")
    ).toBeDefined();

    // Project-specific metrics (2 total, 1 completed, 1 active)
    expect(await screen.findByText("Project Inquiries")).toBeDefined();
    expect(screen.getByText("Monosemanticity in Deep Representations")).toBeDefined();
    expect(screen.getByText("Feature Steering in Safety Alignment")).toBeDefined();
  });

  it("renders launcher trigger pre-configured for this project", async () => {
    renderPage();

    const launcherBtn = await screen.findByText("New Project Research");
    expect(launcherBtn).toBeDefined();
  });

  it("exposes Edit research only on eligible terminal jobs for workspace managers", async () => {
    const firstView = renderPage();

    const editLinks = await screen.findAllByRole("link", { name: /Edit research/i });
    expect(editLinks).toHaveLength(1);
    expect(editLinks[0].getAttribute("href")).toBe("/w/ws-1/research/new?prefillJobId=job-101");
    firstView.unmount();

    vi.spyOn(workspacesApi, "listMembers").mockResolvedValue([
      { id: "mem-1", workspace_id: "ws-1", user_id: "user-1", role: "viewer", created_at: "2026-01-01T00:00:00Z" },
    ] as any);
    queryClient.clear();
    renderPage();
    await screen.findByText("Monosemanticity in Deep Representations");
    expect(screen.queryByRole("link", { name: /Edit research/i })).toBeNull();
  });
});
