import React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import KnowledgeLibraryPage from "@/app/w/[workspaceId]/knowledge/page";
import * as navigation from "next/navigation";
import * as query from "@tanstack/react-query";
import type { ResearchJobResponse } from "@/types/research";
import type { Project } from "@/types/project";
import type { DocumentListResponse } from "@/lib/api/documents";
import { documentsApi } from "@/lib/api/documents";
import { ApiError } from "@/types/api";

vi.mock("next/navigation", () => ({ useParams: vi.fn() }));
vi.mock("@tanstack/react-query", async () => {
  const actual = await vi.importActual<typeof import("@tanstack/react-query")>("@tanstack/react-query");
  return { ...actual, useQuery: vi.fn(), useInfiniteQuery: vi.fn() };
});

const mockProjects: Project[] = [{
  id: "proj-1", workspace_id: "ws-123", name: "AI Safety", description: "Alignment research",
  created_at: "2026-11-09T00:00:00Z", updated_at: "2026-11-09T00:00:00Z",
}];

const mockJobs: ResearchJobResponse[] = [{
  id: "job-1", project_id: "proj-1", workspace_id: "ws-123", topic: "Mechanistic Interpretability",
  engine_type: "storm", status: "completed", idempotency_key: "k-1", created_at: "2026-11-09T10:00:00Z",
  updated_at: "2026-11-09T10:15:00Z", execution_time_seconds: 900,
  polished_article: "# Findings", draft_article: "# Draft", error_message: null,
}];

const mockDocuments: DocumentListResponse = {
  items: [{
    id: "doc-1", project_id: "proj-1", workspace_id: "ws-123", title: "Research Source",
    original_filename: "source.pdf", file_type: ".pdf", sha256_checksum: "checksum",
    file_size_bytes: 2048, parsing_status: "completed", chunk_count: 14,
    created_at: "2026-11-09T10:00:00Z", updated_at: "2026-11-09T10:05:00Z",
    associated_project_ids: ["proj-1"],
  }],
  total: 2, skip: 0, limit: 100,
};

const mockArtifacts = [{
  id: "artifact-1", research_job_id: "job-1", workspace_id: "ws-123", artifact_type: "markdown",
  file_name: "article.md", content_type: "text/markdown", file_size_bytes: 12400, created_at: "2026-11-09T10:15:00Z",
}];
let artifactQueryState: { data?: typeof mockArtifacts; isLoading: boolean; isError: boolean; refetch: ReturnType<typeof vi.fn> };
let permanentDeleteEnabled = false;
let deletionPolicyError = false;
let deletionPolicyLoading = false;
let deletionPolicyRefetch: ReturnType<typeof vi.fn>;

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><KnowledgeLibraryPage /></QueryClientProvider>);
}

describe("Knowledge Base", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    artifactQueryState = { data: mockArtifacts, isLoading: false, isError: false, refetch: vi.fn() };
    permanentDeleteEnabled = false;
    deletionPolicyError = false;
    deletionPolicyLoading = false;
    deletionPolicyRefetch = vi.fn();
    vi.mocked(navigation.useParams).mockReturnValue({ workspaceId: "ws-123" });
    vi.mocked(query.useInfiniteQuery).mockImplementation((options: any) => {
      const isDocumentsQuery = options.queryKey.includes("documents");
      const page = isDocumentsQuery ? mockDocuments : mockJobs;
      return {
        data: { pages: [page], pageParams: [0] }, isLoading: false, isError: false,
        isFetching: false, isFetchingNextPage: false, isFetchNextPageError: false,
        hasNextPage: isDocumentsQuery ? mockDocuments.items.length < mockDocuments.total : false, refetch: vi.fn(), fetchNextPage: vi.fn(),
      } as any;
    });
    vi.mocked(query.useQuery).mockImplementation((options: any) => {
      const key = options.queryKey as unknown[];
      if (key.includes("deletion-policy")) return { data: deletionPolicyError || deletionPolicyLoading ? undefined : { permanent_delete_enabled: permanentDeleteEnabled }, isLoading: deletionPolicyLoading, isSuccess: !deletionPolicyError && !deletionPolicyLoading, isFetching: deletionPolicyLoading, isError: deletionPolicyError, refetch: deletionPolicyRefetch } as any;
      if (key.includes("cleanup-status")) return { data: undefined, isLoading: false, isError: false, refetch: vi.fn() } as any;
      if (key.includes("projects")) return { data: mockProjects, isLoading: false, isError: false, refetch: vi.fn() } as any;
      if (key.includes("artifacts")) return artifactQueryState as any;
      if (key.includes("detail")) return { data: mockDocuments.items[0], isLoading: false, isError: false, refetch: vi.fn() } as any;
      return { data: undefined, isLoading: false, isError: false, refetch: vi.fn() } as any;
    });
  });

  it("renders exactly two accessible tabs and defaults to Documents", () => {
    renderPage();
    expect(screen.getAllByRole("tab")).toHaveLength(2);
    expect(screen.getByRole("tab", { name: "Documents" }).getAttribute("aria-selected")).toBe("true");
    expect(screen.getByRole("tab", { name: "Reports" }).getAttribute("aria-selected")).toBe("false");
  });

  it("shows document metadata and distinguishes loaded records from the server total", () => {
    renderPage();
    expect(screen.getAllByText("Research Source").length).toBeGreaterThan(0);
    expect(screen.getByText("source.pdf")).toBeDefined();
    expect(screen.getByText("Indexed")).toBeDefined();
    expect(screen.getByText(/2 documents in this server scope · 1 loaded · 1 matching loaded/)).toBeDefined();
    expect(screen.getByText(/load more to include additional records/i)).toBeDefined();
  });

  it("opens the shared uploader from the Documents context", () => {
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: /upload documents/i }));
    expect(screen.getByRole("dialog", { name: "Upload Documents" })).toBeDefined();
    expect(screen.getByLabelText("Target project")).toBeDefined();
    expect(screen.getByText(/Files are sent sequentially as separate upload requests/)).toBeDefined();
  });

  it("preserves completed report access and exposes artifacts on demand", () => {
    renderPage();
    fireEvent.click(screen.getByRole("tab", { name: "Reports" }));
    expect(screen.getByText("Mechanistic Interpretability")).toBeDefined();
    expect(screen.getByRole("link", { name: "Read Report" }).getAttribute("href")).toBe("/w/ws-123/research/job-1/report");
    expect(screen.getByText("Polished report")).toBeDefined();
    expect(screen.getByText("Draft also available")).toBeDefined();
    expect(screen.queryByText("article.md")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Artifacts" }));
    expect(screen.getByText("article.md")).toBeDefined();
  });

  it("shows artifact request failure rather than disguising it as an empty list", () => {
    artifactQueryState = { data: undefined, isLoading: false, isError: true, refetch: vi.fn() };
    renderPage();
    fireEvent.click(screen.getByRole("tab", { name: "Reports" }));
    fireEvent.click(screen.getByRole("button", { name: "Artifacts" }));
    expect(screen.getByText("Artifact list could not be loaded")).toBeDefined();
    expect(screen.queryByText("No artifacts are available for this report.")).toBeNull();
  });

  it("shows an empty state when the artifact request succeeds with no artifacts", () => {
    artifactQueryState = { data: [], isLoading: false, isError: false, refetch: vi.fn() };
    renderPage();
    fireEvent.click(screen.getByRole("tab", { name: "Reports" }));
    fireEvent.click(screen.getByRole("button", { name: "Artifacts" }));
    expect(screen.getByText("No artifacts are available for this report.")).toBeDefined();
  });

  it("keeps permanent deletion unavailable when the server policy is disabled", async () => {
    vi.spyOn(window, "confirm");
    const deleteRequest = vi.spyOn(documentsApi, "deleteDocument");
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Details" }));
    const deleteButton = await screen.findByRole("button", { name: "Delete permanently" });
    expect(deleteButton).toBeDisabled();
    expect(screen.getByText("Permanent document deletion is currently unavailable.")).toBeDefined();
    expect(screen.queryByRole("alertdialog", { name: "Permanently delete document?" })).toBeNull();
    expect(deleteRequest).not.toHaveBeenCalled();
    expect(window.confirm).not.toHaveBeenCalled();
  });

  it("calls the existing delete endpoint only after explicit confirmation", async () => {
    permanentDeleteEnabled = true;
    vi.spyOn(documentsApi, "deleteDocument").mockResolvedValue({ message: "Deleted", id: "doc-1" });
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Details" }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete permanently" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete permanently" }));

    await waitFor(() => expect(documentsApi.deleteDocument).toHaveBeenCalledTimes(1));
    expect(documentsApi.deleteDocument).toHaveBeenCalledWith("ws-123", "doc-1");
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
  });

  it("uses one permanent-delete request for associated documents when the server policy is enabled", async () => {
    permanentDeleteEnabled = true;
    vi.spyOn(documentsApi, "deleteDocument").mockResolvedValue({
      message: "Document deleted; source-file cleanup is pending.", id: "doc-1",
      cleanup_operation_id: "cleanup-1", cleanup_status: "pending", associated_project_ids: ["proj-1"],
    });
    const detachRequest = vi.spyOn(documentsApi, "detachDocument");
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Details" }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete permanently" }));
    expect(screen.getByText(/removed from your Knowledge Base and all associated projects/i)).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Delete permanently" }));
    await waitFor(() => expect(screen.getByText(/Source-file cleanup is pending/i)).toBeDefined());
    expect(documentsApi.deleteDocument).toHaveBeenCalledTimes(1);
    expect(detachRequest).not.toHaveBeenCalled();
  });

  it("fails closed when the server deletion policy cannot be verified", async () => {
    deletionPolicyError = true;
    const deleteRequest = vi.spyOn(documentsApi, "deleteDocument");
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Details" }));
    expect(await screen.findByRole("button", { name: "Delete permanently" })).toBeDisabled();
    expect(screen.getByText("Permanent document deletion is currently unavailable.")).toBeDefined();
    expect(screen.queryByRole("alertdialog", { name: "Permanently delete document?" })).toBeNull();
    expect(deleteRequest).not.toHaveBeenCalled();
  });

  it("keeps permanent deletion unavailable while the server policy is loading", async () => {
    deletionPolicyLoading = true;
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Details" }));
    expect(await screen.findByRole("button", { name: "Delete permanently" })).toBeDisabled();
    expect(screen.queryByRole("alertdialog", { name: "Permanently delete document?" })).toBeNull();
  });

  it("blocks confirmation if the policy becomes disabled while the dialog is open", async () => {
    permanentDeleteEnabled = true;
    const deleteRequest = vi.spyOn(documentsApi, "deleteDocument");
    const view = renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Details" }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete permanently" }));
    expect(screen.getByRole("alertdialog", { name: "Permanently delete document?" })).toBeDefined();

    permanentDeleteEnabled = false;
    view.rerender(<QueryClientProvider client={new QueryClient()}><KnowledgeLibraryPage /></QueryClientProvider>);

    const confirmation = screen.getByRole("alertdialog", { name: "Permanently delete document?" });
    expect(screen.getByRole("button", { name: "Delete permanently" })).toBeDisabled();
    expect(within(confirmation).getAllByText("Permanent document deletion is currently unavailable.").length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "Delete permanently" }));
    expect(deleteRequest).not.toHaveBeenCalled();
    expect(confirmation).toBeDefined();
  });

  it("keeps the document visible and refreshes policy after a server disabled-feature rejection", async () => {
    permanentDeleteEnabled = true;
    vi.spyOn(documentsApi, "deleteDocument").mockRejectedValue(
      new ApiError(409, "Permanent document deletion is currently unavailable", "PERMANENT_DELETION_DISABLED"),
    );
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Details" }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete permanently" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete permanently" }));

    expect(await screen.findByText("Permanent document deletion is currently unavailable. The document was not deleted.")).toBeDefined();
    expect(screen.getAllByText("Research Source").length).toBeGreaterThan(0);
    expect(deletionPolicyRefetch).toHaveBeenCalled();
    expect(screen.queryByText(/Document removed from your Knowledge Base|was removed from the Knowledge Base/i)).toBeNull();
  });

  it("opens document details without exposing internal storage metadata", () => {
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Details" }));
    expect(screen.getByRole("dialog", { name: "Document details" })).toBeDefined();
    expect(screen.getByText("14")).toBeDefined();
  });
});
