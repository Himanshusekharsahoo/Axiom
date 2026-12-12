import { describe, it, expect, vi, beforeEach } from "vitest";
import { renderHook, waitFor } from "@testing-library/react";
import React from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  fetchActualReportCount,
  useWorkspaceTelemetry,
} from "@/components/workspaces/useWorkspaceTelemetry";
import { researchApi } from "@/lib/api/research";
import { documentsApi } from "@/lib/api/documents";

describe("Workspace Telemetry & Pagination Strategy", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  describe("fetchActualReportCount", () => {
    it("returns 0 when researchApi.listJobs returns an empty list", async () => {
      vi.spyOn(researchApi, "listJobs").mockResolvedValueOnce([]);

      const count = await fetchActualReportCount("ws-100");
      expect(count).toBe(0);
      expect(researchApi.listJobs).toHaveBeenCalledTimes(1);
      expect(researchApi.listJobs).toHaveBeenCalledWith("ws-100", {
        skip: 0,
        limit: 100,
      });
    });

    it("returns the exact count on a single page when fewer than 100 jobs exist", async () => {
      // Workspace with 7 jobs
      const mockJobs = Array.from({ length: 7 }, (_, i) => ({
        id: `job-${i}`,
        workspace_id: "ws-100",
        topic: `Topic ${i}`,
        status: "completed" as const,
        created_at: "2026-11-20T00:00:00Z",
      }));
      vi.spyOn(researchApi, "listJobs").mockResolvedValueOnce(mockJobs as any);

      const count = await fetchActualReportCount("ws-100");
      expect(count).toBe(7);
      expect(researchApi.listJobs).toHaveBeenCalledTimes(1);
      expect(researchApi.listJobs).toHaveBeenCalledWith("ws-100", {
        skip: 0,
        limit: 100,
      });
    });

    it("paginates and aggregates multiple pages when jobs exceed 100", async () => {
      // Page 1: 100 jobs
      const page1 = Array.from({ length: 100 }, (_, i) => ({
        id: `job-p1-${i}`,
        workspace_id: "ws-100",
        topic: `Topic P1 ${i}`,
        status: "completed" as const,
        created_at: "2026-11-20T00:00:00Z",
      }));
      // Page 2: 42 jobs
      const page2 = Array.from({ length: 42 }, (_, i) => ({
        id: `job-p2-${i}`,
        workspace_id: "ws-100",
        topic: `Topic P2 ${i}`,
        status: "completed" as const,
        created_at: "2026-11-20T00:00:00Z",
      }));

      vi.spyOn(researchApi, "listJobs")
        .mockResolvedValueOnce(page1 as any)
        .mockResolvedValueOnce(page2 as any);

      const count = await fetchActualReportCount("ws-100");
      expect(count).toBe(142);
      expect(researchApi.listJobs).toHaveBeenCalledTimes(2);
      expect(researchApi.listJobs).toHaveBeenNthCalledWith(1, "ws-100", {
        skip: 0,
        limit: 100,
      });
      expect(researchApi.listJobs).toHaveBeenNthCalledWith(2, "ws-100", {
        skip: 100,
        limit: 100,
      });
    });

    it("respects MAX_PAGES ceiling to prevent runaway infinite loops", async () => {
      const fullPage = Array.from({ length: 100 }, (_, i) => ({
        id: `job-${i}`,
        workspace_id: "ws-100",
        topic: `Topic ${i}`,
        status: "completed" as const,
        created_at: "2026-11-20T00:00:00Z",
      }));

      // Always return 100 items
      vi.spyOn(researchApi, "listJobs").mockResolvedValue(fullPage as any);

      const count = await fetchActualReportCount("ws-100");
      // 10 pages * 100 = 1000
      expect(count).toBe(1000);
      expect(researchApi.listJobs).toHaveBeenCalledTimes(10);
    });
  });

  describe("useWorkspaceTelemetry hook", () => {
    it("returns correct sourceCount from docs total and reportCount from paginated jobs", async () => {
      vi.spyOn(documentsApi, "listDocuments").mockResolvedValueOnce({
        items: [],
        total: 18,
        skip: 0,
        limit: 1,
      });

      const mockJobs = Array.from({ length: 4 }, (_, i) => ({
        id: `job-${i}`,
        workspace_id: "ws-test",
        topic: `Topic ${i}`,
        status: "completed" as const,
        created_at: "2026-11-20T00:00:00Z",
      }));
      vi.spyOn(researchApi, "listJobs").mockResolvedValueOnce(mockJobs as any);

      const queryClient = new QueryClient({
        defaultOptions: {
          queries: { retry: false },
        },
      });

      const wrapper = ({ children }: { children: React.ReactNode }) => (
        <QueryClientProvider client={queryClient}>
          {children}
        </QueryClientProvider>
      );

      const { result } = renderHook(() => useWorkspaceTelemetry("ws-test"), {
        wrapper,
      });

      await waitFor(() => {
        expect(result.current.isLoading).toBe(false);
      });

      expect(result.current.sourceCount).toBe(18);
      expect(result.current.reportCount).toBe(4);
    });
  });
});
