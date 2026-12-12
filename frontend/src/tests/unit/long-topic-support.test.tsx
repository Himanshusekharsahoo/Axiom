import React from "react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { QuickResearchPanel } from "@/components/dashboard/QuickResearchPanel";
import { ReportReader } from "@/components/research/ReportReader";
import { documentsApi } from "@/lib/api/documents";
import { researchApi } from "@/lib/api/research";
import { formatTopicLabel } from "@/lib/research/topic-label";
import { generateResearchPdf } from "@/lib/pdf/report-pdf-generator";
import { authApi } from "@/lib/api/auth";
import { useAuthStore } from "@/lib/auth-store";
import type { ResearchJobResponse } from "@/types/research";

const pushMock = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: pushMock }),
}));

const mockProjects = [
  {
    id: "proj-101",
    workspace_id: "ws-1",
    name: "Database Benchmarks",
    description: "SQL",
    created_at: new Date().toISOString(),
    updated_at: new Date().toISOString(),
  },
];

describe("100,000-Character Research Topic Frontend Support", () => {
  let queryClient: QueryClient;

  beforeEach(() => {
    queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    vi.restoreAllMocks();
    useAuthStore.getState().setSession("test-token", 900, { id: "long-topic-user", email: "topic@example.test", full_name: "Topic Test", is_active: true, is_verified: true, created_at: new Date().toISOString() });
    vi.spyOn(authApi, "getPreferences").mockResolvedValue({ theme_preference: "system", max_search_results: 10, max_perspective_count: 3, is_persisted: false, created_at: null, updated_at: null });
    pushMock.mockReset();
    vi.spyOn(documentsApi, "listDocuments").mockResolvedValue({
      items: [],
      total: 0,
      skip: 0,
      limit: 100,
    });
  });

  it("QuickResearchPanel displays / 100000 counter, accepts 100000 chars, and blocks 100001", async () => {
    const submitSpy = vi.spyOn(researchApi, "submitJob").mockResolvedValue({
      id: "job-long-1",
      project_id: "proj-101",
      workspace_id: "ws-1",
      topic: "x".repeat(100_000),
      engine_type: "native",
      status: "queued",
      idempotency_key: "idem-1",
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      polished_article: null,
      draft_article: null,
      error_message: null,
      execution_time_seconds: null,
    });

    const { container } = render(
      <QueryClientProvider client={queryClient}>
        <QuickResearchPanel
          workspaceId="ws-1"
          projects={mockProjects}
          defaultProjectId="proj-101"
        />
      </QueryClientProvider>
    );

    expect(screen.getByText("0 / 100000")).toBeDefined();

    const textarea = screen.getByPlaceholderText(/KV Cache Compression/i);
    fireEvent.change(textarea, { target: { value: "a".repeat(100_001) } });
    expect(screen.getByText("100001 / 100000")).toBeDefined();

    const form = container.querySelector("form")!;
    fireEvent.submit(form);

    expect(
      await screen.findByText(/Topic inquiry must not exceed 100,000 characters/i)
    ).toBeDefined();
    expect(submitSpy).not.toHaveBeenCalled();

    const multilineValid = `Line 1 brief\n\n${"b".repeat(99_986)}`;
    expect(multilineValid.length).toBe(100_000);
    fireEvent.change(textarea, { target: { value: multilineValid } });
    expect(screen.getByText("100000 / 100000")).toBeDefined();

    fireEvent.submit(form);
    await waitFor(() => {
      expect(submitSpy).toHaveBeenCalledTimes(1);
    });
    expect(submitSpy).toHaveBeenCalledWith(
      "ws-1",
      expect.objectContaining({
        topic: multilineValid,
      })
    );
  });

  it("formatTopicLabel bounds long topics cleanly and preserves short ones", () => {
    expect(formatTopicLabel("Short Topic")).toBe("Short Topic");
    const longTopic = "PostgreSQL vs MySQL ".repeat(5000);
    const label = formatTopicLabel(longTopic, 160);
    expect(label.length).toBeLessThanOrEqual(160);
    expect(label.endsWith("...")).toBe(true);
  });

  it("ReportReader renders bounded heading and collapsible full brief for 100k topic", () => {
    const longTopic = `Compare PostgreSQL and MySQL\n\n${"Detail ".repeat(14281)}`;
    render(
      <ReportReader
        polishedArticle={"# Summary\n\nFindings [1](https://postgresql.org)."}
        draftArticle={null}
        topic={longTopic}
        engineType="native"
      />
    );

    const heading = screen.getAllByRole("heading", { level: 1 })[0];
    expect(heading.textContent!.length).toBeLessThanOrEqual(160);
    expect(screen.getByText(/View full research brief/i)).toBeDefined();
  });

  it("generateResearchPdf bounds cover title and produces valid PDF for 100k topic", () => {
    const longTopic = `PostgreSQL vs MySQL Analysis\n${"Section ".repeat(12500)}`;
    const job: ResearchJobResponse = {
      id: "job-pdf-100k",
      project_id: "proj-101",
      workspace_id: "ws-1",
      topic: longTopic,
      engine_type: "native",
      status: "completed",
      idempotency_key: "idem-pdf",
      created_at: "2026-11-26T10:00:00Z",
      updated_at: "2026-11-26T10:01:00Z",
      polished_article: "# Report\n\nValid findings.",
      draft_article: null,
      error_message: null,
      execution_time_seconds: 12,
    };

    const doc = generateResearchPdf(job, {
      version: "polished",
      projectName: "Benchmarks",
    });
    expect(doc.getNumberOfPages()).toBe(1);
    expect(doc.output().startsWith("%PDF-")).toBe(true);
  });
});
