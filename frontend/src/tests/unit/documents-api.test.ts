import { describe, it, expect, vi, beforeEach } from "vitest";
import { documentsApi, documentKeys } from "@/lib/api/documents";
import * as clientModule from "@/lib/api/client";

vi.mock("@/lib/api/client", () => ({
  apiClient: vi.fn(),
}));

describe("documentsApi helper", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("lists documents with workspace scoping and parameters", async () => {
    const mockResponse = {
      items: [
        {
          id: "doc-1",
          project_id: "p-1",
          workspace_id: "ws-1",
          title: "Doc 1",
          original_filename: "doc1.pdf",
          file_type: ".pdf",
          parsing_status: "completed",
          created_at: "2026-11-09T00:00:00Z",
          updated_at: "2026-11-09T00:00:00Z",
        },
      ],
      total: 1,
      skip: 0,
      limit: 50,
    };

    vi.mocked(clientModule.apiClient).mockResolvedValueOnce(mockResponse);

    const res = await documentsApi.listDocuments("ws-1", {
      project_id: "p-1",
      skip: 0,
      limit: 50,
    });

    expect(clientModule.apiClient).toHaveBeenCalledWith(
      "/api/v1/workspaces/ws-1/documents",
      {
        params: {
          project_id: "p-1",
          skip: 0,
          limit: 50,
        },
      }
    );
    expect(res).toEqual(mockResponse);
  });

  it("uploads a document as multipart/form-data with project_id and file", async () => {
    const mockCreatedDoc = {
      id: "doc-new",
      project_id: "p-1",
      workspace_id: "ws-1",
      title: "Custom Title",
      original_filename: "test.pdf",
      file_type: ".pdf",
      parsing_status: "pending",
      created_at: "2026-11-09T00:00:00Z",
      updated_at: "2026-11-09T00:00:00Z",
    };

    vi.mocked(clientModule.apiClient).mockResolvedValueOnce(mockCreatedDoc);

    const testFile = new File(["test content"], "test.pdf", { type: "application/pdf" });

    const res = await documentsApi.uploadDocument("ws-1", {
      projectId: "p-1",
      file: testFile,
      title: "Custom Title",
    });

    expect(clientModule.apiClient).toHaveBeenCalledTimes(1);
    const [endpoint, options] = vi.mocked(clientModule.apiClient).mock.calls[0];

    expect(endpoint).toBe("/api/v1/workspaces/ws-1/documents");
    expect(options?.method).toBe("POST");
    expect(options?.body).toBeInstanceOf(FormData);

    const formData = options?.body as FormData;
    expect(formData.get("project_id")).toBe("p-1");
    expect(formData.get("title")).toBe("Custom Title");
    expect(formData.get("file")).toBe(testFile);

    expect(res).toEqual(mockCreatedDoc);
  });

  it("fetches single document details by ID", async () => {
    const mockDoc = {
      id: "doc-123",
      project_id: "p-1",
      workspace_id: "ws-1",
      title: "Doc 123",
      original_filename: "doc.docx",
      file_type: ".docx",
      parsing_status: "completed",
      chunk_count: 5,
      created_at: "2026-11-09T00:00:00Z",
      updated_at: "2026-11-09T00:00:00Z",
    };

    vi.mocked(clientModule.apiClient).mockResolvedValueOnce(mockDoc);

    const res = await documentsApi.getDocument("ws-1", "doc-123");

    expect(clientModule.apiClient).toHaveBeenCalledWith(
      "/api/v1/workspaces/ws-1/documents/doc-123"
    );
    expect(res).toEqual(mockDoc);
  });

  it("fetches document status for lightweight polling", async () => {
    const mockStatus = {
      id: "doc-123",
      workspace_id: "ws-1",
      project_id: "p-1",
      parsing_status: "processing",
      chunk_count: 0,
      updated_at: "2026-11-09T00:01:00Z",
    };

    vi.mocked(clientModule.apiClient).mockResolvedValueOnce(mockStatus);

    const res = await documentsApi.getDocumentStatus("ws-1", "doc-123");

    expect(clientModule.apiClient).toHaveBeenCalledWith(
      "/api/v1/workspaces/ws-1/documents/doc-123/status"
    );
    expect(res).toEqual(mockStatus);
  });

  it("fetches server-authoritative deletion policy and cleanup status", async () => {
    const policy = { permanent_delete_enabled: true };
    const cleanup = {
      document_id: "doc-123", operation_id: "cleanup-1", status: "pending",
      attempt_count: 0, max_attempts: 5, failure_code: null, completed_at: null,
    };
    vi.mocked(clientModule.apiClient).mockResolvedValueOnce(policy).mockResolvedValueOnce(cleanup);
    await expect(documentsApi.getDeletionPolicy("ws-1")).resolves.toEqual(policy);
    await expect(documentsApi.getCleanupStatus("ws-1", "doc-123")).resolves.toEqual(cleanup);
    expect(clientModule.apiClient).toHaveBeenNthCalledWith(
      1, "/api/v1/workspaces/ws-1/documents/deletion-policy"
    );
    expect(clientModule.apiClient).toHaveBeenNthCalledWith(
      2, "/api/v1/workspaces/ws-1/documents/doc-123/cleanup-status"
    );
  });

  it("fetches document chunks", async () => {
    const mockChunks = [
      {
        id: "chunk-1",
        document_id: "doc-123",
        workspace_id: "ws-1",
        chunk_index: 0,
        chunk_text: "First section text",
        token_count: 50,
        embedding_provider: "mock",
        embedding_model: "text-embedding-3-small",
        embedding_dimension: 1536,
        is_normalized: true,
        has_embedding: true,
        created_at: "2026-11-09T00:02:00Z",
      },
    ];

    vi.mocked(clientModule.apiClient).mockResolvedValueOnce(mockChunks);

    const res = await documentsApi.getDocumentChunks("ws-1", "doc-123", { skip: 0, limit: 10 });

    expect(clientModule.apiClient).toHaveBeenCalledWith(
      "/api/v1/workspaces/ws-1/documents/doc-123/chunks",
      { params: { skip: 0, limit: 10 } }
    );
    expect(res).toEqual(mockChunks);
  });

  it("generates structured query keys", () => {
    expect(documentKeys.all("ws-1")).toEqual(["workspace", "ws-1", "documents"]);
    expect(documentKeys.list("ws-1", { project_id: "p-1" })).toEqual([
      "workspace",
      "ws-1",
      "documents",
      "list",
      { project_id: "p-1" },
    ]);
    expect(documentKeys.detail("ws-1", "doc-1")).toEqual([
      "workspace",
      "ws-1",
      "documents",
      "detail",
      "doc-1",
    ]);
    expect(documentKeys.status("ws-1", "doc-1")).toEqual([
      "workspace",
      "ws-1",
      "documents",
      "status",
      "doc-1",
    ]);
    expect(documentKeys.deletionPolicy("ws-1")).toEqual([
      "workspace", "ws-1", "documents", "deletion-policy",
    ]);
    expect(documentKeys.cleanupStatus("ws-1", "doc-1")).toEqual([
      "workspace", "ws-1", "documents", "cleanup-status", "doc-1",
    ]);
  });
});
