import React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const mocks = vi.hoisted(() => ({
  params: { workspaceId: "ws-1", jobId: "11111111-1111-4111-8111-111111111111" } as {
    workspaceId: string;
    jobId?: string;
    projectId?: string;
  },
  searchParams: new URLSearchParams(""),
  push: vi.fn(),
  replace: vi.fn(),
  capturedTerminalCb: undefined as (() => void) | undefined,
}));

vi.mock("next/navigation", () => ({
  useParams: () => mocks.params,
  useRouter: () => ({ push: mocks.push, replace: mocks.replace }),
  useSearchParams: () => mocks.searchParams,
}));

vi.mock("@/lib/sse/use-research-stream", () => ({
  useResearchStream: (options: { onTerminalStatus?: () => void }) => {
    mocks.capturedTerminalCb = options.onTerminalStatus;
    return {
      events: [],
      connectionStatus: "connected",
      isHistoryExpired: false,
      error: null,
      reloadStream: vi.fn(),
      reconnectStream: vi.fn(),
    };
  },
}));

import ResearchJobDetailPage from "@/app/w/[workspaceId]/research/[jobId]/page";
import NewResearchPage from "@/app/w/[workspaceId]/research/new/page";
import AllResearchPage from "@/app/w/[workspaceId]/research/page";
import IndividualProjectDashboardPage from "@/app/w/[workspaceId]/projects/[projectId]/page";
import { ResearchComposer } from "@/components/research/ResearchComposer";
import { WorkspaceKpiGrid } from "@/components/dashboard/WorkspaceKpiGrid";
import WorkspaceDashboardPage from "@/app/w/[workspaceId]/page";
import { AxiomThemeProvider } from "@/components/providers/AxiomThemeProvider";
import { researchApi } from "@/lib/api/research";
import { artifactsApi } from "@/lib/api/artifacts";
import { documentsApi } from "@/lib/api/documents";
import { projectsApi } from "@/lib/api/projects";
import { workspacesApi } from "@/lib/api/workspaces";
import { authApi } from "@/lib/api/auth";
import { workspaceKeys } from "@/lib/query-client";
import { useAuthStore } from "@/lib/auth-store";
import { ApiError } from "@/types/api";
import type { Project } from "@/types/project";
import type { ResearchJobResponse, ResearchJobStatus } from "@/types/research";

const JOB_ID = "11111111-1111-4111-8111-111111111111";
const PROJECT_ID = "22222222-2222-4222-8222-222222222222";

function makeJob(overrides: Partial<ResearchJobResponse> = {}): ResearchJobResponse {
  return {
    id: JOB_ID,
    project_id: PROJECT_ID,
    workspace_id: "ws-1",
    topic: "Evaluate cooperative cancellation guarantees\nwith multi-stage checkpoints",
    engine_type: "native",
    status: "running",
    idempotency_key: "idem-cancel-1",
    created_at: "2026-12-01T10:00:00Z",
    updated_at: "2026-12-01T10:05:00Z",
    polished_article: null,
    draft_article: null,
    error_message: null,
    execution_time_seconds: null,
    ...overrides,
  };
}

const mockProjects: Project[] = [
  {
    id: PROJECT_ID,
    workspace_id: "ws-1",
    name: "Safety Benchmarks",
    description: "Cancellation verification",
    created_at: "2026-11-01T00:00:00Z",
    updated_at: "2026-11-01T00:00:00Z",
  },
];

function createClient() {
  return new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
}

describe("Cancel Research behavioral regressions (J-11G.3.2 Workstream E)", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    mocks.params = { workspaceId: "ws-1", jobId: JOB_ID };
    mocks.searchParams = new URLSearchParams("");
    mocks.push.mockReset();
    mocks.replace.mockReset();
    mocks.capturedTerminalCb = undefined;
    useAuthStore.getState().setSession("token-1", 900, {
      id: "user-1",
      email: "researcher@example.test",
      full_name: "Researcher User",
      is_active: true,
      is_verified: true,
      created_at: "2026-01-01T00:00:00Z",
    });
    vi.spyOn(workspacesApi, "listMembers").mockResolvedValue([
      {
        id: "mem-1",
        workspace_id: "ws-1",
        user_id: "user-1",
        role: "researcher",
        created_at: "2026-01-01T00:00:00Z",
      },
    ]);
    vi.spyOn(projectsApi, "getProject").mockResolvedValue(mockProjects[0]);
    vi.spyOn(projectsApi, "listProjects").mockResolvedValue(mockProjects);
    vi.spyOn(documentsApi, "listDocuments").mockResolvedValue({ items: [], total: 0, skip: 0, limit: 100 });
    vi.spyOn(documentsApi, "listProjectDocuments").mockResolvedValue({ items: [], total: 0, skip: 0, limit: 1 });
    vi.spyOn(artifactsApi, "listArtifacts").mockResolvedValue([]);
    vi.spyOn(researchApi, "listCitations").mockResolvedValue([]);
    vi.spyOn(authApi, "getPreferences").mockResolvedValue({
      theme_preference: "system",
      max_search_results: 10,
      max_perspective_count: 3,
      is_persisted: true,
      created_at: null,
      updated_at: null,
    });
  });

  it("enforces status eligibility, shared confirmation, duplicate prevention, and Keep researching cancel", async () => {
    let activeStatus: ResearchJobStatus = "running";
    const cancelSpy = vi.spyOn(researchApi, "cancelJob").mockImplementation(async () => {
      activeStatus = "cancel_requested";
      return makeJob({ status: "cancel_requested" });
    });

    for (const status of ["queued", "dispatching", "running"] as ResearchJobStatus[]) {
      vi.spyOn(researchApi, "getJob").mockResolvedValueOnce(makeJob({ status }));
      const qc = createClient();
      const view = render(
        <QueryClientProvider client={qc}>
          <ResearchJobDetailPage />
        </QueryClientProvider>
      );

      const trigger = await screen.findByRole("button", { name: "Cancel research" });
      fireEvent.click(trigger);
      const dialog = screen.getByRole("alertdialog", { name: "Cancel research?" });
      expect(within(dialog).getByRole("button", { name: "Keep researching" })).toHaveFocus();

      fireEvent.click(within(dialog).getByRole("button", { name: "Keep researching" }));
      expect(screen.queryByRole("alertdialog")).toBeNull();
      expect(cancelSpy).not.toHaveBeenCalled();
      view.unmount();
    }

    vi.spyOn(researchApi, "getJob").mockImplementation(async () => makeJob({ status: activeStatus }));
    const qc = createClient();
    const detailView = render(
      <QueryClientProvider client={qc}>
        <ResearchJobDetailPage />
      </QueryClientProvider>
    );

    fireEvent.click(await screen.findByRole("button", { name: "Cancel research" }));
    const confirmBtn = within(screen.getByRole("alertdialog")).getByRole("button", { name: "Cancel research" });
    fireEvent.click(confirmBtn);
    fireEvent.click(confirmBtn);

    await waitFor(() => expect(cancelSpy).toHaveBeenCalledTimes(1));
    expect(await screen.findByText("Cancelling research…")).toBeDefined();
    expect(screen.queryByRole("button", { name: "Cancel research" })).toBeNull();
    detailView.unmount();

    for (const ineligible of ["cancel_requested", "completed", "failed", "cancelled"] as ResearchJobStatus[]) {
      vi.spyOn(researchApi, "getJob").mockResolvedValueOnce(makeJob({ status: ineligible }));
      const qc2 = createClient();
      const view = render(
        <QueryClientProvider client={qc2}>
          <ResearchJobDetailPage />
        </QueryClientProvider>
      );
      await waitFor(() => expect(screen.queryByText(/Loading research job/i)).toBeNull());
      expect(screen.queryByRole("button", { name: "Cancel research" })).toBeNull();
      view.unmount();
    }
  });

  it("reconciles uncertain cancellation failures without auto-replay and preserves concurrent completion", async () => {
    const cancelSpy = vi.spyOn(researchApi, "cancelJob").mockRejectedValueOnce(new ApiError(0, "network failure"));
    const getJobSpy = vi.spyOn(researchApi, "getJob")
      .mockResolvedValueOnce(makeJob({ status: "running" }))
      .mockResolvedValueOnce(makeJob({ status: "completed", polished_article: "# Completed Report" }));

    const qc = createClient();
    render(
      <QueryClientProvider client={qc}>
        <ResearchJobDetailPage />
      </QueryClientProvider>
    );

    fireEvent.click(await screen.findByRole("button", { name: "Cancel research" }));
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Cancel research" }));

    await waitFor(() => expect(cancelSpy).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(getJobSpy).toHaveBeenCalledTimes(2));
    expect(await screen.findByText("Completed")).toBeDefined();
    expect(screen.queryByText("Cancelled")).toBeNull();
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("renders dedicated cancelled-state presentation without false report or artifact availability", async () => {
    vi.spyOn(researchApi, "getJob").mockResolvedValue(
      makeJob({
        status: "cancelled",
        draft_article: "# Incomplete draft should not appear as report",
        polished_article: null,
        error_message: "Job cancelled by user request",
      })
    );

    const qc = createClient();
    render(
      <QueryClientProvider client={qc}>
        <ResearchJobDetailPage />
      </QueryClientProvider>
    );

    expect(await screen.findByText("Research cancelled")).toBeDefined();
    expect(screen.getByText("No completed report is available.")).toBeDefined();
    expect(screen.getByRole("link", { name: "Back to research" })).toHaveAttribute("href", "/w/ws-1/research");
    expect(screen.getByRole("link", { name: "Edit research" }).closest("a")).toHaveAttribute(
      "href",
      `/w/ws-1/research/new?prefillJobId=${JOB_ID}`
    );
    expect(screen.queryByRole("link", { name: "Run again" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Research again" })).toBeNull();
    expect(screen.queryByRole("button", { name: /View completed research report/i })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /Artifacts & Downloads/i }));
    expect(await screen.findByText(/No completed artifact files are available for this cancelled research/i)).toBeDefined();

    fireEvent.click(screen.getByRole("button", { name: /Compiled Report/i }));
    expect(screen.queryByText(/Incomplete draft should not appear as report/i)).toBeNull();
  });

  it("enforces fail-closed authorization and ignores stale cancel responses across account switches", async () => {
    vi.spyOn(workspacesApi, "listMembers").mockResolvedValueOnce([
      {
        id: "mem-1",
        workspace_id: "ws-1",
        user_id: "user-1",
        role: "viewer",
        created_at: "2026-01-01T00:00:00Z",
      },
    ]);
    vi.spyOn(researchApi, "getJob").mockResolvedValue(makeJob({ status: "running" }));

    const viewerClient = createClient();
    const viewerView = render(
      <QueryClientProvider client={viewerClient}>
        <ResearchJobDetailPage />
      </QueryClientProvider>
    );
    await waitFor(() => expect(screen.queryByText(/Loading research job/i)).toBeNull());
    expect(screen.queryByRole("button", { name: "Cancel research" })).toBeNull();
    viewerView.unmount();

    vi.spyOn(workspacesApi, "listMembers").mockRejectedValueOnce(new ApiError(500, "role fetch failed"));
    const errorRoleClient = createClient();
    const errorRoleView = render(
      <QueryClientProvider client={errorRoleClient}>
        <ResearchJobDetailPage />
      </QueryClientProvider>
    );
    await waitFor(() => expect(screen.queryByText(/Loading research job/i)).toBeNull());
    expect(screen.queryByRole("button", { name: "Cancel research" })).toBeNull();
    errorRoleView.unmount();

    vi.spyOn(workspacesApi, "listMembers").mockResolvedValue([
      {
        id: "mem-1",
        workspace_id: "ws-1",
        user_id: "user-1",
        role: "workspace_admin",
        created_at: "2026-01-01T00:00:00Z",
      },
    ]);
    let resolveCancel: ((job: ResearchJobResponse) => void) | undefined;
    vi.spyOn(researchApi, "cancelJob").mockImplementation(
      () => new Promise((resolve) => { resolveCancel = resolve; })
    );

    const adminClient = createClient();
    render(
      <QueryClientProvider client={adminClient}>
        <ResearchJobDetailPage />
      </QueryClientProvider>
    );
    fireEvent.click(await screen.findByRole("button", { name: "Cancel research" }));
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Cancel research" }));

    await waitFor(() => expect(resolveCancel).toBeTypeOf("function"));

    useAuthStore.getState().setSession("token-2", 900, {
      id: "user-2",
      email: "other@example.test",
      full_name: "Other User",
      is_active: true,
      is_verified: true,
      created_at: "2026-01-01T00:00:00Z",
    });
    resolveCancel?.(makeJob({ status: "cancel_requested" }));

    await waitFor(() => {
      const cached = adminClient.getQueryData<ResearchJobResponse>(workspaceKeys.researchJob("ws-1", JOB_ID));
      expect(cached?.status).toBe("running");
    });
  });

  it("reconciles ResearchJob queries when SSE signals terminal job completion or cancellation", async () => {
    let status: ResearchJobStatus = "cancel_requested";
    const getJobSpy = vi.spyOn(researchApi, "getJob").mockImplementation(async () => makeJob({ status }));

    const qc = createClient();
    render(
      <QueryClientProvider client={qc}>
        <ResearchJobDetailPage />
      </QueryClientProvider>
    );

    expect(await screen.findByText("Cancelling research…")).toBeDefined();
    expect(mocks.capturedTerminalCb).toBeTypeOf("function");
    const callsBefore = getJobSpy.mock.calls.length;
    status = "cancelled";
    mocks.capturedTerminalCb?.();

    await waitFor(() => expect(getJobSpy.mock.calls.length).toBeGreaterThan(callsBefore));
    expect(await screen.findByText("Cancelled")).toBeDefined();
  });

  it("prefills Edit research composer without auto-submitting or resuming, locks missing project, and requires retired-engine acknowledgement", async () => {
    const fullTopic = "Line 1 topic\n\nDetailed methodology check";
    vi.spyOn(researchApi, "getJob").mockResolvedValueOnce(
      makeJob({
        status: "cancelled",
        topic: fullTopic,
        project_id: "33333333-3333-4333-8333-333333333333",
        engine_type: "storm",
      })
    );
    const submitSpy = vi.spyOn(researchApi, "submitJob");
    const resumeSpy = vi.spyOn(researchApi, "resumeJob");

    const qc = createClient();
    const { container } = render(
      <QueryClientProvider client={qc}>
        <ResearchComposer workspaceId="ws-1" prefillJobId={JOB_ID} />
      </QueryClientProvider>
    );

    expect(await screen.findByText(/Create a new research from an existing one/i)).toBeDefined();
    expect(screen.getByText(/Original engine cannot be reused/i)).toBeDefined();
    expect(screen.getByText(/Original project unavailable/i)).toBeDefined();
    expect(screen.getByRole("textbox", { name: /What would you like to research/i })).toHaveValue(fullTopic);
    const unavailableProject = screen.getByRole("textbox", { name: "Research project" });
    expect(unavailableProject).toHaveAttribute("readonly");
    expect(unavailableProject).toHaveValue("Original project unavailable");
    expect(submitSpy).not.toHaveBeenCalled();
    expect(resumeSpy).not.toHaveBeenCalled();

    const submitButton = screen.getByRole("button", { name: "Start New Research" });
    expect(submitButton).toBeDisabled();

    fireEvent.click(screen.getByRole("checkbox"));
    expect(submitButton).toBeDisabled();

    fireEvent.submit(container.querySelector("form")!);
    expect(submitSpy).not.toHaveBeenCalled();
  });

  it("enforces fail-closed management permission and recoveryJobId precedence on NewResearchPage while preserving Resume research", async () => {
    mocks.searchParams = new URLSearchParams(`prefillJobId=${JOB_ID}`);
    vi.spyOn(workspacesApi, "listMembers").mockResolvedValueOnce([
      { id: "mem-v", workspace_id: "ws-1", user_id: "user-1", role: "viewer", created_at: "2026-01-01T00:00:00Z" },
    ]);
    const getJobSpy = vi.spyOn(researchApi, "getJob");

    const qcViewer = createClient();
    const viewerView = render(
      <QueryClientProvider client={qcViewer}>
        <NewResearchPage />
      </QueryClientProvider>
    );
    expect(await screen.findByRole("heading", { name: "Edit Research" })).toBeDefined();
    expect(await screen.findByText(/Your workspace role does not allow editing or creating research/i)).toBeDefined();
    expect(getJobSpy).not.toHaveBeenCalled();
    viewerView.unmount();

    // Preserves recoveryJobId precedence over prefillJobId
    mocks.searchParams = new URLSearchParams(`recoveryJobId=${JOB_ID}&prefillJobId=other-id`);
    getJobSpy.mockResolvedValueOnce(makeJob({ status: "failed", engine_type: "native" }));
    const qcRecovery = createClient();
    const recView = render(
      <QueryClientProvider client={qcRecovery}>
        <NewResearchPage />
      </QueryClientProvider>
    );
    expect(await screen.findByRole("heading", { name: "New Research" })).toBeDefined();
    expect(await screen.findByRole("button", { name: "Create new research" })).toBeDefined();
    recView.unmount();

    // Preserves Resume research alongside consolidated Edit research on failed Native job for managers, hidden for viewers
    mocks.searchParams = new URLSearchParams("");
    getJobSpy.mockResolvedValue(
      makeJob({ status: "failed", engine_type: "native", resume_eligible: true, resume_checkpoint_stage: "knowledge_ready" })
    );
    const qcDetail = createClient();
    const detailView = render(
      <QueryClientProvider client={qcDetail}>
        <ResearchJobDetailPage />
      </QueryClientProvider>
    );
    expect(await screen.findByRole("button", { name: /Resume research from the saved checkpoint/i })).toBeDefined();
    expect(screen.getByRole("link", { name: "Edit research" }).closest("a")).toHaveAttribute(
      "href",
      `/w/ws-1/research/new?prefillJobId=${JOB_ID}`
    );
    expect(screen.queryByRole("link", { name: "Research again" })).toBeNull();
    detailView.unmount();

    // The page must remount the composer when the same source UUID changes mode.
    mocks.searchParams = new URLSearchParams(`prefillJobId=${JOB_ID}`);
    vi.spyOn(researchApi, "getJob").mockResolvedValue(makeJob({
      status: "failed",
      engine_type: "storm",
      topic: "Original mode-transition topic",
      resume_eligible: true,
    }));
    const transitionClient = createClient();
    const transitionView = render(
      <QueryClientProvider client={transitionClient}>
        <NewResearchPage />
      </QueryClientProvider>
    );
    expect(await screen.findByRole("heading", { name: "Edit Research" })).toBeDefined();
    const editTopic = await screen.findByRole("textbox", { name: /What would you like to research/i });
    fireEvent.change(editTopic, { target: { value: "Edit-only topic" } });
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(screen.getByRole("button", { name: /Advanced settings/i }));
    fireEvent.change(screen.getByLabelText(/Evidence retrieval budget/i), { target: { value: "24" } });

    mocks.searchParams = new URLSearchParams(`recoveryJobId=${JOB_ID}`);
    transitionView.rerender(
      <QueryClientProvider client={transitionClient}>
        <NewResearchPage />
      </QueryClientProvider>
    );
    expect(await screen.findByRole("heading", { name: "New Research" })).toBeDefined();
    expect(screen.getByRole("textbox", { name: /What would you like to research/i })).toHaveValue("Original mode-transition topic");
    expect(screen.getByRole("combobox", { name: /Research project/i })).not.toHaveAttribute("readonly");
    expect(screen.getByRole("checkbox")).not.toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: /Advanced settings/i }));
    expect(screen.getByLabelText(/Evidence retrieval budget/i)).not.toHaveValue("24");

    fireEvent.change(screen.getByRole("textbox", { name: /What would you like to research/i }), { target: { value: "Recovery-only topic" } });
    mocks.searchParams = new URLSearchParams(`prefillJobId=${JOB_ID}`);
    transitionView.rerender(
      <QueryClientProvider client={transitionClient}>
        <NewResearchPage />
      </QueryClientProvider>
    );
    expect(await screen.findByRole("heading", { name: "Edit Research" })).toBeDefined();
    expect(screen.getByRole("textbox", { name: /What would you like to research/i })).toHaveValue("Original mode-transition topic");
    expect(screen.getByRole("textbox", { name: "Research project" })).toHaveAttribute("readonly");
    expect(screen.getByRole("checkbox")).not.toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: /Advanced settings/i }));
    expect(screen.getByLabelText(/Evidence retrieval budget/i)).not.toHaveValue("24");
    expect(screen.getByRole("button", { name: "Start New Research" })).toBeDefined();
    transitionView.unmount();
  });

  it("hides Edit and Resume research from viewers on eligible failed jobs", async () => {
    vi.spyOn(workspacesApi, "listMembers").mockResolvedValueOnce([
      { id: "mem-viewer", workspace_id: "ws-1", user_id: "user-1", role: "viewer", created_at: "2026-01-01T00:00:00Z" },
    ]);
    vi.spyOn(researchApi, "getJob").mockResolvedValue(makeJob({
      status: "failed", engine_type: "native", resume_eligible: true, resume_checkpoint_stage: "knowledge_ready",
    }));
    const viewerClient = createClient();
    render(<QueryClientProvider client={viewerClient}><ResearchJobDetailPage /></QueryClientProvider>);
    await waitFor(() => expect(screen.queryByText(/Loading research job/i)).toBeNull());
    expect(screen.queryByRole("link", { name: "Edit research" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Resume research from the saved checkpoint/i })).toBeNull();
  });

  it("includes cancel_requested in active dashboard counts, excludes cancelled, and stops polling when idle", async () => {
    render(
      <WorkspaceKpiGrid
        projects={mockProjects}
        jobs={[
          makeJob({ id: "j-1", status: "cancel_requested" }),
          makeJob({ id: "j-2", status: "cancelled" }),
          makeJob({ id: "j-3", status: "completed" }),
        ]}
        isLoading={false}
      />
    );

    const activeCard = screen.getByText("Active Research").parentElement?.parentElement;
    expect(activeCard).toHaveTextContent("1");

    const listMgmtSpy = vi.spyOn(researchApi, "listManagement").mockResolvedValue({
      items: [],
      total: 0,
      skip: 0,
      limit: 1,
      has_more: false,
      summary: { inquiries: 2, completed: 1, active: 0, failed_or_cancelled: 1 },
    });
    vi.spyOn(researchApi, "listJobs").mockResolvedValue([makeJob({ status: "cancelled" })]);

    const qc = createClient();
    render(
      <QueryClientProvider client={qc}>
        <AxiomThemeProvider>
          <WorkspaceDashboardPage />
        </AxiomThemeProvider>
      </QueryClientProvider>
    );

    await waitFor(() => expect(listMgmtSpy).toHaveBeenCalledTimes(1));
    const query = qc.getQueryCache().find({ queryKey: [...workspaceKeys.research("ws-1"), "active-summary"] });
    const refetchInterval = (query?.options as { refetchInterval?: (q: unknown) => number | false } | undefined)?.refetchInterval;
    expect(typeof refetchInterval).toBe("function");
    expect(refetchInterval?.({ state: query?.state })).toBe(false);
  });

  it("isolates in-flight cancellation settlement across workspace switches on AllResearchPage", async () => {
    const ws1Item = {
      id: JOB_ID,
      workspace_id: "ws-1",
      project_id: PROJECT_ID,
      project_name: "Safety Benchmarks",
      project_available: true,
      topic: "Workspace one active inquiry",
      topic_label: "Workspace one active inquiry",
      engine_type: "native",
      engine_family: "native" as const,
      status: "running" as ResearchJobStatus,
      report_available: false,
      has_polished_report: false,
      has_draft_report: false,
      error_message: null,
      execution_time_seconds: null,
      created_at: "2026-12-01T10:00:00Z",
      updated_at: "2026-12-01T10:05:00Z",
      completed_at: null,
    };
    const ws2Item = {
      ...ws1Item,
      id: "job-ws-2",
      workspace_id: "ws-2",
      project_id: "proj-ws-2",
      project_name: "Workspace Two Project",
      topic: "Workspace two queued inquiry",
      topic_label: "Workspace two queued inquiry",
      status: "queued" as ResearchJobStatus,
    };

    vi.spyOn(workspacesApi, "listMembers").mockImplementation(async (workspaceId) => [
      { id: `mem-${workspaceId}`, workspace_id: workspaceId, user_id: "user-1", role: "researcher", created_at: "2026-01-01T00:00:00Z" },
    ]);
    vi.spyOn(projectsApi, "listProjects").mockImplementation(async (workspaceId) => [
      { ...mockProjects[0], id: workspaceId === "ws-1" ? PROJECT_ID : "proj-ws-2", workspace_id: workspaceId },
    ]);
    vi.spyOn(researchApi, "listManagement").mockImplementation(async (workspaceId) => ({
      items: [workspaceId === "ws-1" ? ws1Item : ws2Item],
      total: 1,
      skip: 0,
      limit: 25,
      has_more: false,
      summary: { inquiries: 1, completed: 0, active: 1, failed_or_cancelled: 0 },
    }));

    let resolveCancel!: (value: ResearchJobResponse) => void;
    let rejectCancel!: (reason: Error) => void;
    const cancelSpy = vi.spyOn(researchApi, "cancelJob")
      .mockImplementationOnce(() => new Promise((resolve) => { resolveCancel = resolve; }))
      .mockImplementationOnce(() => new Promise((_, reject) => { rejectCancel = reject; }));

    const qc = createClient();
    const view = render(
      <QueryClientProvider client={qc}>
        <AxiomThemeProvider>
          <AllResearchPage />
        </AxiomThemeProvider>
      </QueryClientProvider>
    );

    expect(await screen.findByText("Workspace one active inquiry")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Actions for Workspace one active inquiry" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Cancel research" }));
    const dialog1 = screen.getByRole("alertdialog", { name: "Cancel research?" });
    fireEvent.click(within(dialog1).getByRole("button", { name: "Cancel research" }));
    await waitFor(() => expect(cancelSpy).toHaveBeenCalledWith("ws-1", JOB_ID));

    mocks.params = { workspaceId: "ws-2", jobId: "job-ws-2" };
    view.rerender(
      <QueryClientProvider client={qc}>
        <AxiomThemeProvider>
          <AllResearchPage />
        </AxiomThemeProvider>
      </QueryClientProvider>
    );

    expect(await screen.findByText("Workspace two queued inquiry")).toBeDefined();
    expect(screen.queryByRole("alertdialog")).toBeNull();

    const invalidateSpy = vi.spyOn(qc, "invalidateQueries");
    resolveCancel(makeJob({ id: JOB_ID, workspace_id: "ws-1", status: "cancel_requested" }));
    await waitFor(() => expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: workspaceKeys.research("ws-1") }));

    expect(invalidateSpy).not.toHaveBeenCalledWith({ queryKey: workspaceKeys.research("ws-2") });
    expect(screen.queryByText(/Cancellation request accepted/i)).toBeNull();
    expect(within(screen.getByText("Workspace two queued inquiry").closest("tr")!).getByText("Queued")).toBeDefined();

    fireEvent.click(screen.getByRole("button", { name: "Actions for Workspace two queued inquiry" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Cancel research" }));
    const dialog2 = screen.getByRole("alertdialog", { name: "Cancel research?" });
    fireEvent.click(within(dialog2).getByRole("button", { name: "Cancel research" }));
    await waitFor(() => expect(cancelSpy).toHaveBeenCalledWith("ws-2", "job-ws-2"));

    mocks.params = { workspaceId: "ws-1", jobId: JOB_ID };
    mocks.searchParams = new URLSearchParams("");
    view.rerender(
      <QueryClientProvider client={qc}>
        <AxiomThemeProvider>
          <AllResearchPage />
        </AxiomThemeProvider>
      </QueryClientProvider>
    );

    expect(await screen.findByText("Workspace one active inquiry")).toBeDefined();
    expect(screen.queryByRole("alertdialog")).toBeNull();

    rejectCancel(new ApiError(500, "delayed failure from ws-2"));
    await waitFor(() => expect(cancelSpy).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(screen.queryByText(/Authoritative status could not be refreshed/i)).toBeNull();
  });

  it("maintains project polling while cancel_requested is active, stops when cancelled, and isolates project scopes", async () => {
    mocks.params = { workspaceId: "ws-1", projectId: PROJECT_ID };
    let projectOneStatus: ResearchJobStatus = "cancel_requested";
    const listJobsSpy = vi.spyOn(researchApi, "listJobs").mockImplementation(async (workspaceId, params) => {
      if (params?.project_id === "proj-2") {
        return [
          makeJob({
            id: "job-proj-2",
            workspace_id: workspaceId,
            project_id: "proj-2",
            topic: "Isolated second project inquiry",
            status: "cancelled",
          }),
        ];
      }
      return [
        makeJob({
          id: "job-proj-1",
          workspace_id: workspaceId,
          project_id: PROJECT_ID,
          topic: "Project cancellation polling job",
          status: projectOneStatus,
        }),
      ];
    });
    vi.spyOn(projectsApi, "getProject").mockImplementation(async (workspaceId, projectId) => ({
      ...mockProjects[0],
      id: projectId,
      workspace_id: workspaceId,
      name: projectId === "proj-2" ? "Project Two" : "Safety Benchmarks",
    }));

    const qc = createClient();
    const view = render(
      <QueryClientProvider client={qc}>
        <AxiomThemeProvider>
          <IndividualProjectDashboardPage />
        </AxiomThemeProvider>
      </QueryClientProvider>
    );

    await waitFor(() =>
      expect(listJobsSpy).toHaveBeenCalledWith("ws-1", { project_id: PROJECT_ID, skip: 0, limit: 100 })
    );
    expect(await screen.findByText("Project cancellation polling job")).toBeDefined();
    expect(screen.getAllByText(/Cancelling/i).length).toBeGreaterThan(0);
    expect(within(screen.getByText("Active").closest("article")!).getByText("1")).toBeDefined();

    const keyProj1 = [...workspaceKeys.research("ws-1"), { project_id: PROJECT_ID, limit: 100 }];
    const queryProj1 = qc.getQueryCache().find({ queryKey: keyProj1 });
    const intervalProj1 = (queryProj1?.options as { refetchInterval?: (q: unknown) => number | false } | undefined)?.refetchInterval;
    expect(typeof intervalProj1).toBe("function");
    expect(intervalProj1?.({ state: queryProj1?.state })).toBe(8000);

    projectOneStatus = "cancelled";
    await qc.invalidateQueries({ queryKey: keyProj1 });
    await waitFor(() => expect(screen.getAllByText("Cancelled").length).toBeGreaterThan(0));
    expect(within(screen.getByText("Active").closest("article")!).getByText("0")).toBeDefined();

    const updatedProj1 = qc.getQueryCache().find({ queryKey: keyProj1 });
    expect(intervalProj1?.({ state: updatedProj1?.state })).toBe(false);

    projectOneStatus = "cancel_requested";
    await qc.invalidateQueries({ queryKey: keyProj1 });
    await waitFor(() => expect(intervalProj1?.({ state: qc.getQueryCache().find({ queryKey: keyProj1 })?.state })).toBe(8000));

    mocks.params = { workspaceId: "ws-1", projectId: "proj-2" };
    view.rerender(
      <QueryClientProvider client={qc}>
        <AxiomThemeProvider>
          <IndividualProjectDashboardPage />
        </AxiomThemeProvider>
      </QueryClientProvider>
    );

    expect(await screen.findByText("Isolated second project inquiry")).toBeDefined();
    expect(screen.queryByText("Project cancellation polling job")).toBeNull();

    const keyProj2 = [...workspaceKeys.research("ws-1"), { project_id: "proj-2", limit: 100 }];
    const queryProj2 = qc.getQueryCache().find({ queryKey: keyProj2 });
    const intervalProj2 = (queryProj2?.options as { refetchInterval?: (q: unknown) => number | false } | undefined)?.refetchInterval;
    expect(intervalProj2?.({ state: queryProj2?.state })).toBe(false);
    expect(intervalProj1?.({ state: qc.getQueryCache().find({ queryKey: keyProj1 })?.state })).toBe(8000);
  });
});
