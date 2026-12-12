import { describe, it, expect, vi, beforeEach } from "vitest";
import { apiClient } from "@/lib/api/client";
import { researchApi } from "@/lib/api/research";
import { useAuthStore } from "@/lib/auth-store";
import { ApiError } from "@/types/api";

describe("Base apiClient", () => {
  beforeEach(() => {
    useAuthStore.getState().clearSession();
    vi.restoreAllMocks();
  });

  it("injects Bearer token from in-memory Zustand auth store", async () => {
    useAuthStore.getState().setSession(
      "valid-token-abc",
      900,
      {
        id: "u-1",
        email: "test@example.com",
        full_name: "Test",
        role: "user",
        is_active: true,
        created_at: new Date().toISOString(),
      }
    );

    let capturedHeaders: Headers | undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async (_url, options) => {
        capturedHeaders = options.headers as Headers;
        return {
          ok: true,
          status: 200,
          json: async () => ({ success: true }),
        };
      })
    );

    const res = await apiClient<{ success: boolean }>("/api/v1/workspaces");
    expect(res).toEqual({ success: true });
    expect(capturedHeaders?.get("Authorization")).toBe("Bearer valid-token-abc");

    vi.unstubAllGlobals();
  });

  it("appends query parameters cleanly", async () => {
    let capturedUrl: string | undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async (url) => {
        capturedUrl = url;
        return {
          ok: true,
          status: 200,
          json: async () => [],
        };
      })
    );

    await apiClient("/api/v1/search", {
      skipAuth: true,
      params: { query: "machine learning", limit: 10, nullVal: null },
    });

    expect(capturedUrl).toBe("/api/v1/search?query=machine+learning&limit=10");

    vi.unstubAllGlobals();
  });

  it("retries request once after 401 if token refresh succeeds", async () => {
    let attempt = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async (url) => {
        // BFF session refresh endpoint called by coordinateTokenRefresh
        if (url === "/api/auth/session") {
          return {
            ok: true,
            json: async () => ({
              access_token: "refreshed-token-xyz",
              expires_in: 900,
              user: {
                id: "u-1",
                email: "test@example.com",
                full_name: "Test",
                role: "user",
                is_active: true,
                created_at: new Date().toISOString(),
              },
            }),
          };
        }

        // Target API route
        attempt++;
        if (attempt === 1) {
          return {
            ok: false,
            status: 401,
            json: async () => ({ detail: "Token expired" }),
          };
        }

        return {
          ok: true,
          status: 200,
          json: async () => ({ data: "retried-ok" }),
        };
      })
    );

    useAuthStore.getState().setSession(
      "expired-token",
      900,
      {
        id: "u-1",
        email: "test@example.com",
        full_name: "Test",
        role: "user",
        is_active: true,
        created_at: new Date().toISOString(),
      }
    );

    const result = await apiClient<{ data: string }>("/api/v1/projects");
    expect(result).toEqual({ data: "retried-ok" });
    expect(attempt).toBe(2);

    vi.unstubAllGlobals();
  });

  it("throws structured ApiError on non-2xx status codes", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async () => {
        return {
          ok: false,
          status: 404,
          statusText: "Not Found",
          json: async () => ({ detail: "Workspace not found", code: "NOT_FOUND" }),
        };
      })
    );

    await expect(apiClient("/api/v1/workspaces/missing", { skipAuth: true })).rejects.toThrow(
      ApiError
    );

    try {
      await apiClient("/api/v1/workspaces/missing", { skipAuth: true });
    } catch (err) {
      const apiErr = err as ApiError;
      expect(apiErr.status).toBe(404);
      expect(apiErr.message).toBe("Workspace not found");
      expect(apiErr.code).toBe("NOT_FOUND");
    }

    vi.unstubAllGlobals();
  });

  it("researchApi.listCitations queries the workspace citations endpoint", async () => {
    let capturedUrl: string | undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async (url) => {
        capturedUrl = url;
        return {
          ok: true,
          status: 200,
          json: async () => [
            {
              id: "cite-123",
              research_job_id: "job-abc",
              workspace_id: "ws-xyz",
              citation_index: 1,
              title: "Attention Is All You Need",
              url: "https://arxiv.org/abs/1706.03762",
              snippet: "The dominant sequence transduction models are based on complex recurrent or convolutional neural networks...",
              verification_status: "verified",
              match_similarity: 0.94,
              created_at: new Date().toISOString(),
              updated_at: new Date().toISOString(),
            },
          ],
        };
      })
    );

    const citations = await researchApi.listCitations("ws-xyz", "job-abc", { skip: 0, limit: 10 });
    expect(capturedUrl).toBe("/api/v1/workspaces/ws-xyz/research/job-abc/citations?skip=0&limit=10");
    expect(citations).toHaveLength(1);
    expect(citations[0].title).toBe("Attention Is All You Need");
    expect(citations[0].verification_status).toBe("verified");

    vi.unstubAllGlobals();
  });
});
