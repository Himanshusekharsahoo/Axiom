import React from "react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ResearchComposer } from "@/components/research/ResearchComposer";
import { QuickResearchPanel } from "@/components/dashboard/QuickResearchPanel";
import { projectsApi } from "@/lib/api/projects";
import { documentsApi, type DocumentListResponse } from "@/lib/api/documents";
import { researchApi } from "@/lib/api/research";
import { authApi } from "@/lib/api/auth";
import { useAuthStore } from "@/lib/auth-store";
import type { Project } from "@/types/project";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
}));

const multiProjects: Project[] = [
  {
    id: "proj-newest-empty",
    workspace_id: "ws-1",
    name: "new test",
    description: "Newest empty project",
    created_at: "2026-11-26T17:16:00Z",
    updated_at: "2026-11-26T17:16:00Z",
  },
  {
    id: "proj-e2e-docs",
    workspace_id: "ws-1",
    name: "Research E2E Verification",
    description: "Project with indexed PDFs",
    created_at: "2026-11-26T14:58:00Z",
    updated_at: "2026-11-26T14:58:00Z",
  },
];

const workspaceDocs: DocumentListResponse = {
  items: [
    {
      id: "doc-pg",
      project_id: "proj-e2e-docs",
      workspace_id: "ws-1",
      title: "postgresql-19-A4",
      original_filename: "postgresql-19-A4.pdf",
      file_type: ".pdf",
      sha256_checksum: null,
      file_size_bytes: 1024000,
      parsing_status: "completed",
      chunk_count: 4992,
      created_at: "2026-11-26T15:41:00Z",
      updated_at: "2026-11-26T15:41:30Z",
    },
  ],
  total: 1,
  skip: 0,
  limit: 100,
};

describe("Project Selection & Project-Scoped Document Visibility (Fix A)", () => {
  let queryClient: QueryClient;

  beforeEach(() => {
    queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    vi.restoreAllMocks();
    useAuthStore.getState().setSession("test-token", 900, { id: "project-test-user", email: "project@example.test", full_name: "Project Test", is_active: true, is_verified: true, created_at: new Date().toISOString() });
    vi.spyOn(authApi, "getPreferences").mockResolvedValue({ theme_preference: "system", max_search_results: 12, max_perspective_count: 4, is_persisted: true, created_at: null, updated_at: null });
    vi.spyOn(projectsApi, "listProjects").mockResolvedValue(multiProjects);
    vi.spyOn(documentsApi, "listDocuments").mockResolvedValue(workspaceDocs);
  });

  it("ResearchComposer does not silently auto-select newest project when multiple projects exist without default", async () => {
    const submitSpy = vi.spyOn(researchApi, "submitJob");
    const { container } = render(
      <QueryClientProvider client={queryClient}>
        <ResearchComposer workspaceId="ws-1" />
      </QueryClientProvider>
    );

    const select = (await screen.findByLabelText(/Research project/i)) as HTMLSelectElement;
    await waitFor(() => {
      expect(screen.getByText("-- Select a target project --")).toBeDefined();
    });
    expect(select.value).toBe("");

    const textarea = screen.getByPlaceholderText(/Describe the question, context, scope/i);
    fireEvent.change(textarea, { target: { value: "Compare PostgreSQL and MySQL" } });
    fireEvent.submit(container.querySelector("form")!);

    expect(await screen.findByText(/Please select a target research project/i)).toBeDefined();
    expect(submitSpy).not.toHaveBeenCalled();
  });

  it("ResearchComposer respects explicit defaultProjectId and shows project documents", async () => {
    render(
      <QueryClientProvider client={queryClient}>
        <ResearchComposer
          workspaceId="ws-1"
          defaultProjectId="proj-e2e-docs"
        />
      </QueryClientProvider>
    );

    const select = (await screen.findByLabelText(/Research project/i)) as HTMLSelectElement;
    expect(select.value).toBe("proj-e2e-docs");

    await waitFor(() => {
      expect(screen.getByText("Associated")).toBeDefined();
      expect(screen.getByText("Indexed")).toBeDefined();
      expect(screen.getByText("1")).toBeDefined();
      expect(screen.getByText("postgresql-19-A4")).toBeDefined();
    });
  });

  it("ResearchComposer shows empty-project warning without blocking submission when empty project is chosen", async () => {
    const submitSpy = vi.spyOn(researchApi, "submitJob").mockResolvedValue({
      id: "job-empty-proj",
      project_id: "proj-newest-empty",
      workspace_id: "ws-1",
      topic: "External query",
      engine_type: "native",
      status: "queued",
      idempotency_key: "k-1",
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      polished_article: null,
      draft_article: null,
      error_message: null,
      execution_time_seconds: null,
    });

    const { container } = render(
      <QueryClientProvider client={queryClient}>
        <ResearchComposer workspaceId="ws-1" />
      </QueryClientProvider>
    );

    const select = (await screen.findByLabelText(/Research project/i)) as HTMLSelectElement;
    await waitFor(() => {
      expect(screen.getByText("-- Select a target project --")).toBeDefined();
    });

    // Explicitly pick empty project "new test"
    fireEvent.change(select, { target: { value: "proj-newest-empty" } });

    await waitFor(() => {
      expect(screen.getByText(/No documents are associated with this project/i)).toBeDefined();
      expect(screen.getByText("Associated")).toBeDefined();
      expect(screen.getByText("0")).toBeDefined();
      expect(screen.getByText(/Local research evidence may be unavailable/i)).toBeDefined();
    });

    // User can still submit against the chosen project ID
    const textarea = screen.getByPlaceholderText(/Describe the question, context, scope/i);
    fireEvent.change(textarea, { target: { value: "External query" } });
    fireEvent.submit(container.querySelector("form")!);

    await waitFor(() => {
      expect(submitSpy).toHaveBeenCalledWith(
        "ws-1",
        expect.objectContaining({ project_id: "proj-newest-empty" })
      );
    });
  });

  it("QuickResearchPanel does not pick newest project implicitly and submits chosen project ID", async () => {
    const submitSpy = vi.spyOn(researchApi, "submitJob").mockResolvedValue({
      id: "job-quick-1",
      project_id: "proj-e2e-docs",
      workspace_id: "ws-1",
      topic: "MVCC Analysis",
      engine_type: "native",
      status: "queued",
      idempotency_key: "k-2",
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      polished_article: null,
      draft_article: null,
      error_message: null,
      execution_time_seconds: null,
    });

    const { container } = render(
      <QueryClientProvider client={queryClient}>
        <QuickResearchPanel workspaceId="ws-1" projects={multiProjects} />
      </QueryClientProvider>
    );

    const select = screen.getByLabelText(/Assign Project/i) as HTMLSelectElement;
    expect(select.value).toBe("");

    fireEvent.change(select, { target: { value: "proj-e2e-docs" } });
    expect(select.value).toBe("proj-e2e-docs");

    const textarea = screen.getByPlaceholderText(/KV Cache Compression/i);
    fireEvent.change(textarea, { target: { value: "MVCC Analysis" } });
    fireEvent.submit(container.querySelector("form")!);

    await waitFor(() => {
      expect(submitSpy).toHaveBeenCalledWith(
        "ws-1",
        expect.objectContaining({ project_id: "proj-e2e-docs" })
      );
    });
    expect(submitSpy.mock.calls[0][1].engine_type).toBe("native");
    expect(submitSpy.mock.calls[0][1].parameters).toEqual({ max_search_results: 12, max_perspective_count: 4 });
  });

  it("labels document status counts as loaded-scope when the API total exceeds the loaded page", async () => {
    vi.spyOn(documentsApi, "listDocuments").mockResolvedValue({
      ...workspaceDocs,
      total: 4,
    });
    render(
      <QueryClientProvider client={queryClient}>
        <ResearchComposer workspaceId="ws-1" defaultProjectId="proj-e2e-docs" />
      </QueryClientProvider>
    );
    await screen.findByText(/Loaded-scope status only \(1 of 4 documents\)/i);
    expect(screen.getByText(/Unavailable for full set/i)).toBeDefined();
    expect(screen.getByText(/Counts are not complete project-wide/i)).toBeDefined();
  });
});
