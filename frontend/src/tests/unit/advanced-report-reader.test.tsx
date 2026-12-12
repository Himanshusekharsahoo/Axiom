import React from "react";
import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { ReportReader } from "@/components/research/ReportReader";
import { researchApi } from "@/lib/api/research";
import type { ResearchJobResponse } from "@/types/research";

const mockJob: ResearchJobResponse = {
  id: "55555555-5555-5555-5555-555555555555",
  project_id: "11111111-1111-1111-1111-111111111111",
  workspace_id: "00000000-0000-0000-0000-000000000000",
  topic: "Autonomous Multi-Agent AI Research Systems",
  engine_type: "costorm",
  status: "completed",
  idempotency_key: "key-555",
  created_at: "2026-11-09T12:00:00Z",
  updated_at: "2026-11-09T12:10:00Z",
  execution_time_seconds: 600,
  polished_article: `# Autonomous Multi-Agent AI Research Systems

## 1. System Architecture
Multi-agent collaborative frameworks synthesize cross-perspective viewpoints.

### 1.1 Perspective Exploration
Each agent explores distinct sub-hypotheses.

Discovered in [STORM Framework Paper](https://arxiv.org/abs/2402.14207).

| Agent Role | Perspective Focus |
| --- | --- |
| Researcher | Primary Sources |
| Critic | Methodology Rigor |
`,
  draft_article: `# Draft Notes
Initial unpolished rough outline.
`,
  error_message: null,
};

describe("Advanced Report Reader (Experience A & B)", () => {
  it("renders 3-column layout with Table of Contents, Article, and Citations", () => {
    render(
      <ReportReader
        polishedArticle={mockJob.polished_article}
        draftArticle={mockJob.draft_article}
        topic={mockJob.topic}
        engineType={mockJob.engine_type}
        job={mockJob}
        projectName="Agentic AI"
      />
    );

    // Topic & Engine Badge
    expect(screen.getAllByText("Autonomous Multi-Agent AI Research Systems").length).toBeGreaterThan(0);
    expect(screen.getAllByText("AXIOM Native (legacy Co-STORM)").length).toBeGreaterThan(0);
    expect(screen.getByText("Agentic AI")).toBeDefined();

    // Table of Contents
    expect(screen.getByText("Table of Contents")).toBeDefined();
    expect(screen.getAllByText("1. System Architecture").length).toBeGreaterThan(0);
    expect(screen.getAllByText("1.1 Perspective Exploration").length).toBeGreaterThan(0);

    // Citations & Sources Explorer
    expect(screen.getByText("Sources & Citations")).toBeDefined();
    expect(screen.getAllByText("STORM Framework Paper").length).toBeGreaterThan(0);
    expect(screen.getByText("arxiv.org")).toBeDefined();

    // Truthful citation honesty label
    expect(
      screen.getByText(/Citations are parsed directly from compiled research references/i)
    ).toBeDefined();
  });

  it("switches seamlessly between Polished Article and Draft Article", () => {
    render(
      <ReportReader
        polishedArticle={mockJob.polished_article}
        draftArticle={mockJob.draft_article}
        topic={mockJob.topic}
        engineType={mockJob.engine_type}
        job={mockJob}
      />
    );

    // Initially displays polished content
    expect(screen.getAllByText("1. System Architecture").length).toBeGreaterThan(0);

    // Click Draft Article button
    const draftButton = screen.getByRole("button", { name: /draft article/i });
    fireEvent.click(draftButton);

    // Should now render draft content
    expect(screen.getByText("Initial unpolished rough outline.")).toBeDefined();

    // Click back to Polished Article
    const polishedButton = screen.getByRole("button", { name: /polished article/i });
    fireEvent.click(polishedButton);

    expect(screen.getAllByText("1. System Architecture").length).toBeGreaterThan(0);
  });

  it("copies markdown text to clipboard with feedback", async () => {
    const writeTextMock = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, {
      clipboard: {
        writeText: writeTextMock,
      },
    });

    render(
      <ReportReader
        polishedArticle={mockJob.polished_article}
        draftArticle={mockJob.draft_article}
        topic={mockJob.topic}
        engineType={mockJob.engine_type}
        job={mockJob}
      />
    );

    const copyBtn = screen.getByRole("button", { name: /copy/i });
    fireEvent.click(copyBtn);

    expect(writeTextMock).toHaveBeenCalledWith(mockJob.polished_article);
    await waitFor(() => {
      expect(screen.getByText("Copied!")).toBeDefined();
    });
  });

  it("toggles Focus Mode hiding sidebars", () => {
    render(
      <ReportReader
        polishedArticle={mockJob.polished_article}
        draftArticle={mockJob.draft_article}
        topic={mockJob.topic}
        engineType={mockJob.engine_type}
        job={mockJob}
      />
    );

    const focusBtn = screen.getByTitle(/focus mode/i);
    fireEvent.click(focusBtn);

    // In focus mode, ToC and Citation sidebar headers should be hidden
    expect(screen.queryByText("Table of Contents")).toBeNull();
    expect(screen.queryByText("Sources & Citations")).toBeNull();

    // Exit focus mode
    const exitFocusBtn = screen.getByTitle(/exit focus mode/i);
    fireEvent.click(exitFocusBtn);

    expect(screen.getByText("Table of Contents")).toBeDefined();
    expect(screen.getByText("Sources & Citations")).toBeDefined();
  });

  it("displays empty state when activeContent is null", () => {
    render(
      <ReportReader
        polishedArticle={null}
        draftArticle={null}
        topic="Pending Job"
        engineType="storm"
      />
    );

    expect(screen.getByText("Report not yet compiled")).toBeDefined();
  });

  it("renders fine-grained citations and provenance snippet when backend citations exist", async () => {
    vi.spyOn(researchApi, "listCitations").mockResolvedValueOnce([
      {
        id: "cite-verified-1",
        research_job_id: mockJob.id,
        workspace_id: mockJob.workspace_id,
        citation_index: 1,
        title: "Verified Empirical Scaling Paper",
        url: "https://arxiv.org/abs/2401.00001",
        snippet: "Empirical scaling observations across multi-perspective architectures demonstrate superlinear gains.",
        verification_status: "verified",
        match_similarity: 0.98,
        created_at: "2026-11-09T12:00:00Z",
        updated_at: "2026-11-09T12:00:00Z",
      },
    ]);

    render(
      <ReportReader
        polishedArticle={mockJob.polished_article}
        draftArticle={mockJob.draft_article}
        topic={mockJob.topic}
        engineType={mockJob.engine_type}
        job={mockJob}
        workspaceId={mockJob.workspace_id}
      />
    );

    await waitFor(() => {
      expect(screen.getByText("Verified Empirical Scaling Paper")).toBeDefined();
    });

    const expandBtn = screen.getByTitle(/expand details/i);
    fireEvent.click(expandBtn);

    expect(
      screen.getByText(/Empirical scaling observations across multi-perspective architectures/i)
    ).toBeDefined();
    expect(screen.getByText("Verified Citation")).toBeDefined();
  });

  it("renders local_document backend citations with null url safely using document title, chunk, and page", async () => {
    const localJob: ResearchJobResponse = {
      ...mockJob,
      id: "66666666-6666-6666-6666-666666666666",
    };
    vi.spyOn(researchApi, "listCitations").mockResolvedValueOnce([
      {
        id: "cite-local-1",
        research_job_id: localJob.id,
        workspace_id: localJob.workspace_id,
        citation_index: 1,
        source_type: "local_document",
        title: "PostgreSQL 19 Reference Manual",
        url: null,
        document_id: "11111111-1111-1111-1111-111111111111",
        chunk_id: "e7a41ae3-3cb7-45c8-b153-004290a0ab8e",
        page: 538,
        snippet: "PostgreSQL implements strict MVCC snapshot isolation.",
        verification_status: "evidence_linked",
        match_similarity: null,
        created_at: "2026-11-27T12:00:00Z",
        updated_at: "2026-11-27T12:00:00Z",
      },
      {
        id: "cite-web-2",
        research_job_id: localJob.id,
        workspace_id: localJob.workspace_id,
        citation_index: 2,
        source_type: "web",
        title: "External Spec",
        url: "https://example.org/spec",
        snippet: "External web verification.",
        verification_status: "verified",
        match_similarity: 0.9,
        created_at: "2026-11-27T12:00:00Z",
        updated_at: "2026-11-27T12:00:00Z",
      },
    ]);

    render(
      <ReportReader
        polishedArticle={localJob.polished_article}
        draftArticle={localJob.draft_article}
        topic={localJob.topic}
        engineType={localJob.engine_type}
        job={localJob}
        workspaceId={localJob.workspace_id}
      />
    );

    await waitFor(() => {
      expect(screen.getByText("PostgreSQL 19 Reference Manual")).toBeDefined();
    });

    expect(screen.getByText(/Local Document \(chunk e7a41ae3\) — Page 538/i)).toBeDefined();
    expect(screen.getByText("example.org")).toBeDefined();
  });

  it("shows reported source availability without treating excluded or unavailable sources as retrieved", () => {
    const diagnosticsJob: ResearchJobResponse = {
      ...mockJob,
      evidence_diagnostics: {
        source_mode: "hybrid",
        source_availability: {
          knowledge_base: "retrieved",
          internet: "unavailable_mock_mode",
          local_passages: 4,
          web_passages: 0,
        },
      },
    };
    render(
      <ReportReader
        polishedArticle={diagnosticsJob.polished_article}
        draftArticle={diagnosticsJob.draft_article}
        topic={diagnosticsJob.topic}
        engineType={diagnosticsJob.engine_type}
        job={diagnosticsJob}
      />
    );
    expect(screen.getByRole("region", { name: "Research evidence availability" })).toBeDefined();
    expect(screen.getByText(/Combined Knowledge Base \+ Internet/)).toBeDefined();
    expect(screen.getByText("Retrieved")).toBeDefined();
    expect(screen.getByText("Unavailable in Mock Mode")).toBeDefined();
    expect(screen.getByText("4")).toBeDefined();
    expect(screen.getByText("0")).toBeDefined();
  });

  it("presents report reference dates with backend citations without adding citation API fields", async () => {
    const article = `# Report\n\nEvidence [1].\n\n## References\n[1] External Source (2025-02-28) - https://example.org/source. Retrieved 2026-12-12T10:11:12+00:00 UTC.`;
    const datedJob = { ...mockJob, polished_article: article };
    vi.spyOn(researchApi, "listCitations").mockResolvedValueOnce([
      {
        id: "cite-metadata", research_job_id: datedJob.id, workspace_id: datedJob.workspace_id, citation_index: 1,
        title: "External Source", url: "https://example.org/source", verification_status: "evidence_linked",
        match_similarity: null, created_at: "2026-11-09T12:00:00Z", updated_at: "2026-11-09T12:00:00Z",
      },
    ]);
    render(
      <ReportReader
        polishedArticle={article}
        draftArticle={null}
        topic={datedJob.topic}
        engineType={datedJob.engine_type}
        job={datedJob}
        workspaceId={datedJob.workspace_id}
      />
    );
    await screen.findByText("External Source");
    fireEvent.click(screen.getByTitle(/expand details/i));
    expect(screen.getByText("Publication date")).toBeDefined();
    expect(screen.getByText("2025-02-28")).toBeDefined();
    expect(screen.getByText("Retrieved")).toBeDefined();
    expect(screen.getByText(new Date("2026-12-12T10:11:12+00:00").toLocaleString())).toBeDefined();
  });

  it("renders interactive citation buttons for matched numeric markers and leaves unmatched markers as plain text", async () => {
    const markerJob: ResearchJobResponse = {
      ...mockJob,
      id: "77777777-7777-7777-7777-777777777777",
      polished_article: "# Findings\n\nObserved gains [1, 2] with unreferenced note [99].",
    };
    vi.spyOn(researchApi, "listCitations").mockResolvedValueOnce([
      {
        id: "cite-m1",
        research_job_id: markerJob.id,
        workspace_id: markerJob.workspace_id,
        citation_index: 1,
        source_type: "web",
        title: "First Paper",
        url: "https://example.org/first",
        snippet: "First paper empirical findings.",
        verification_status: "verified",
        created_at: "2026-11-27T12:00:00Z",
        updated_at: "2026-11-27T12:00:00Z",
      },
      {
        id: "cite-m2",
        research_job_id: markerJob.id,
        workspace_id: markerJob.workspace_id,
        citation_index: 2,
        source_type: "web",
        title: "Second Paper",
        url: "https://example.org/second",
        snippet: "Second paper comparative results.",
        verification_status: "verified",
        created_at: "2026-11-27T12:00:00Z",
        updated_at: "2026-11-27T12:00:00Z",
      },
    ]);

    render(
      <ReportReader
        polishedArticle={markerJob.polished_article}
        draftArticle={null}
        topic={markerJob.topic}
        engineType={markerJob.engine_type}
        job={markerJob}
        workspaceId={markerJob.workspace_id}
      />
    );

    const citeBtn1 = await screen.findByRole("button", { name: /Open citation 1: First Paper/i });
    const citeBtn2 = screen.getByRole("button", { name: /Open citation 2: Second Paper/i });
    expect(citeBtn1).toBeDefined();
    expect(citeBtn2).toBeDefined();
    expect(screen.getByText(/with unreferenced note \[99\]\./i)).toBeDefined();
  });
});
