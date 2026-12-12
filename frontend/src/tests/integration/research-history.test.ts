import { describe, it, expect, vi, beforeEach } from "vitest";
import { researchApi } from "@/lib/api/research";
import { artifactsApi } from "@/lib/api/artifacts";
import { useAuthStore } from "@/lib/auth-store";

describe("Research History & Artifacts API Integration", () => {
  beforeEach(() => {
    useAuthStore.getState().setSession(
      "test-access-token",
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
    vi.restoreAllMocks();
  });

  it("lists research jobs with pagination and project filters", async () => {
    let capturedUrl = "";

    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async (url: string) => {
        capturedUrl = url;
        return {
          ok: true,
          status: 200,
          json: async () => [
            {
              id: "job-1",
              project_id: "proj-1",
              workspace_id: "ws-1",
              topic: "Quantum Error Correction",
              engine_type: "storm",
              status: "completed",
              idempotency_key: "idemp-1",
              created_at: new Date().toISOString(),
              updated_at: new Date().toISOString(),
              polished_article: "# Quantum Computing",
              draft_article: null,
              error_message: null,
              execution_time_seconds: 42,
            },
          ],
        };
      })
    );

    const jobs = await researchApi.listJobs("ws-1", {
      project_id: "proj-1",
      skip: 10,
      limit: 10,
    });

    expect(jobs.length).toBe(1);
    expect(jobs[0].topic).toBe("Quantum Error Correction");
    expect(capturedUrl).toContain("/api/v1/workspaces/ws-1/research?");
    expect(capturedUrl).toContain("skip=10");
    expect(capturedUrl).toContain("limit=10");
    expect(capturedUrl).toContain("project_id=proj-1");

    vi.unstubAllGlobals();
  });

  it("retrieves individual job details with report articles", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async () => {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            id: "job-2",
            project_id: "proj-2",
            workspace_id: "ws-1",
            topic: "Direct Preference Optimization",
            engine_type: "costorm",
            status: "completed",
            idempotency_key: "idemp-2",
            created_at: new Date().toISOString(),
            updated_at: new Date().toISOString(),
            polished_article: "# DPO Analysis",
            draft_article: "# Rough Draft",
            error_message: null,
            execution_time_seconds: 95,
          }),
        };
      })
    );

    const job = await researchApi.getJob("ws-1", "job-2");
    expect(job.topic).toBe("Direct Preference Optimization");
    expect(job.polished_article).toBe("# DPO Analysis");
    expect(job.draft_article).toBe("# Rough Draft");

    vi.unstubAllGlobals();
  });

  it("submits cooperative cancellation request to backend", async () => {
    let cancelCalledUrl = "";
    let cancelMethod = "";

    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
        cancelCalledUrl = url;
        cancelMethod = init?.method || "";
        return {
          ok: true,
          status: 200,
          json: async () => ({
            id: "job-3",
            project_id: "proj-1",
            workspace_id: "ws-1",
            topic: "In-Flight Job",
            engine_type: "storm",
            status: "cancel_requested",
            idempotency_key: "idemp-3",
            created_at: new Date().toISOString(),
            updated_at: new Date().toISOString(),
            polished_article: null,
            draft_article: null,
            error_message: null,
            execution_time_seconds: null,
          }),
        };
      })
    );

    const res = await researchApi.cancelJob("ws-1", "job-3");
    expect(res.status).toBe("cancel_requested");
    expect(cancelCalledUrl).toBe("/api/v1/workspaces/ws-1/research/job-3/cancel");
    expect(cancelMethod).toBe("POST");

    vi.unstubAllGlobals();
  });

  it("downloads compiled artifact through authenticated blob fetch", async () => {
    const mockBlob = new Blob(["# Compiled Report Content"], { type: "text/markdown" });
    const createObjectURLMock = vi.fn().mockReturnValue("blob:http://localhost/mock-blob");
    const revokeObjectURLMock = vi.fn();
    window.URL.createObjectURL = createObjectURLMock;
    window.URL.revokeObjectURL = revokeObjectURLMock;

    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    let downloadAuthHeader = "";
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async (_url: string, init?: RequestInit) => {
        downloadAuthHeader = (init?.headers as Record<string, string>)?.["Authorization"] || "";
        return {
          ok: true,
          status: 200,
          blob: async () => mockBlob,
        };
      })
    );

    await artifactsApi.downloadArtifact(
      "ws-1",
      "job-1",
      "art-1",
      "research_report.md"
    );

    expect(downloadAuthHeader).toBe("Bearer test-access-token");
    expect(createObjectURLMock).toHaveBeenCalledWith(mockBlob);
    expect(revokeObjectURLMock).toHaveBeenCalledWith("blob:http://localhost/mock-blob");
    expect(clickSpy).toHaveBeenCalled();

    clickSpy.mockRestore();
    vi.unstubAllGlobals();
  });
});
