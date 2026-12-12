import { apiClient } from "./client";

export type ParsingStatus = "pending" | "processing" | "completed" | "failed" | string;

export interface DocumentResponse {
  id: string;
  project_id: string;
  workspace_id: string;
  title: string;
  original_filename: string;
  file_type: string;
  sha256_checksum?: string | null;
  file_size_bytes?: number | null;
  parsing_status: ParsingStatus;
  chunk_count?: number | null;
  created_at: string;
  updated_at: string;
  associated_project_ids?: string[];
  association_count?: number;
  is_attached?: boolean | null;
  deletion_association_count?: number | null;
  deletion_project_ids?: string[] | null;
}

export interface DocumentListResponse {
  items: DocumentResponse[];
  total: number;
  skip: number;
  limit: number;
}

export interface DocumentDeletionPolicyResponse {
  permanent_delete_enabled: boolean;
}

export interface DocumentDeleteResponse {
  message: string;
  id: string;
  cleanup_operation_id?: string;
  cleanup_status?: "pending" | "processing" | "retryable" | "completed" | "exhausted";
  associated_project_ids?: string[];
}

export interface DocumentCleanupStatusResponse {
  document_id: string;
  operation_id: string;
  status: "pending" | "processing" | "retryable" | "completed" | "exhausted";
  attempt_count: number;
  max_attempts: number;
  failure_code?: string | null;
  completed_at?: string | null;
}

export interface DocumentStatusResponse {
  id: string;
  workspace_id: string;
  project_id: string;
  parsing_status: ParsingStatus;
  chunk_count: number;
  updated_at: string;
}

export interface DocumentChunkResponse {
  id: string;
  document_id: string;
  workspace_id: string;
  chunk_index: number;
  chunk_text: string;
  token_count: number;
  embedding_provider: string;
  embedding_model: string;
  embedding_dimension: number;
  is_normalized: boolean;
  has_embedding: boolean;
  chunk_metadata?: Record<string, unknown> | null;
  created_at: string;
}

export interface ListDocumentsParams {
  project_id?: string;
  skip?: number;
  limit?: number;
}

export interface UploadDocumentParams {
  projectId: string;
  file: File;
  title?: string;
}

export const documentKeys = {
  all: (workspaceId: string) => ["workspace", workspaceId, "documents"] as const,
  list: (workspaceId: string, params?: ListDocumentsParams) =>
    [...documentKeys.all(workspaceId), "list", params || {}] as const,
  project: (workspaceId: string, projectId: string) =>
    [...documentKeys.all(workspaceId), "project", projectId] as const,
  detail: (workspaceId: string, documentId: string) =>
    [...documentKeys.all(workspaceId), "detail", documentId] as const,
  status: (workspaceId: string, documentId: string) =>
    [...documentKeys.all(workspaceId), "status", documentId] as const,
  deletionPolicy: (workspaceId: string) => [...documentKeys.all(workspaceId), "deletion-policy"] as const,
  cleanupStatus: (workspaceId: string, documentId: string) =>
    [...documentKeys.all(workspaceId), "cleanup-status", documentId] as const,
};

export const documentsApi = {
  listProjectDocuments: async (
    workspaceId: string,
    projectId: string,
    params?: { skip?: number; limit?: number }
  ): Promise<DocumentListResponse> => apiClient<DocumentListResponse>(
    `/api/v1/workspaces/${workspaceId}/projects/${projectId}/documents`, { params }
  ),

  attachDocuments: async (
    workspaceId: string,
    projectId: string,
    documentIds: string[]
  ): Promise<{ attached_document_ids: string[]; already_attached_document_ids: string[] }> =>
    apiClient(`/api/v1/workspaces/${workspaceId}/projects/${projectId}/documents/attach`, {
      method: "POST",
      body: JSON.stringify({ document_ids: documentIds }),
    }),

  detachDocument: async (
    workspaceId: string,
    projectId: string,
    documentId: string
  ): Promise<{ message: string; document_id: string; project_id: string; detached: boolean }> =>
    apiClient(`/api/v1/workspaces/${workspaceId}/projects/${projectId}/documents/${documentId}`, {
      method: "DELETE",
    }),

  deleteDocument: async (
    workspaceId: string,
    documentId: string
  ): Promise<DocumentDeleteResponse> =>
    apiClient(`/api/v1/workspaces/${workspaceId}/documents/${documentId}`, {
      method: "DELETE",
    }),

  getDeletionPolicy: async (workspaceId: string): Promise<DocumentDeletionPolicyResponse> =>
    apiClient(`/api/v1/workspaces/${workspaceId}/documents/deletion-policy`),

  getCleanupStatus: async (workspaceId: string, documentId: string): Promise<DocumentCleanupStatusResponse> =>
    apiClient(`/api/v1/workspaces/${workspaceId}/documents/${documentId}/cleanup-status`),

  /**
   * Lists documents belonging to a workspace with optional project filtering and pagination.
   * Path: GET /api/v1/workspaces/{workspace_id}/documents
   */
  listDocuments: async (
    workspaceId: string,
    params?: ListDocumentsParams
  ): Promise<DocumentListResponse> => {
    return apiClient<DocumentListResponse>(
      `/api/v1/workspaces/${workspaceId}/documents`,
      { params: params as Record<string, string | number | boolean | undefined | null> }
    );
  },

  /**
   * Uploads and initiates asynchronous ingestion for a document.
   * Path: POST /api/v1/workspaces/{workspace_id}/documents
   */
  uploadDocument: async (
    workspaceId: string,
    params: UploadDocumentParams
  ): Promise<DocumentResponse> => {
    const formData = new FormData();
    formData.append("project_id", params.projectId);
    formData.append("file", params.file);
    if (params.title && params.title.trim()) {
      formData.append("title", params.title.trim());
    }

    return apiClient<DocumentResponse>(
      `/api/v1/workspaces/${workspaceId}/documents`,
      {
        method: "POST",
        body: formData,
      }
    );
  },

  /**
   * Retrieves document metadata, parsing status, and chunk count.
   * Path: GET /api/v1/workspaces/{workspace_id}/documents/{document_id}
   */
  getDocument: async (
    workspaceId: string,
    documentId: string
  ): Promise<DocumentResponse> => {
    return apiClient<DocumentResponse>(
      `/api/v1/workspaces/${workspaceId}/documents/${documentId}`
    );
  },

  /**
   * Lightweight endpoint for polling document ingestion status and chunk count.
   * Path: GET /api/v1/workspaces/{workspace_id}/documents/{document_id}/status
   */
  getDocumentStatus: async (
    workspaceId: string,
    documentId: string
  ): Promise<DocumentStatusResponse> => {
    return apiClient<DocumentStatusResponse>(
      `/api/v1/workspaces/${workspaceId}/documents/${documentId}/status`
    );
  },

  /**
   * Retrieves ordered text chunks and vector embedding metadata for an ingested document.
   * Path: GET /api/v1/workspaces/{workspace_id}/documents/{document_id}/chunks
   */
  getDocumentChunks: async (
    workspaceId: string,
    documentId: string,
    params?: { skip?: number; limit?: number }
  ): Promise<DocumentChunkResponse[]> => {
    return apiClient<DocumentChunkResponse[]>(
      `/api/v1/workspaces/${workspaceId}/documents/${documentId}/chunks`,
      { params }
    );
  },
};
