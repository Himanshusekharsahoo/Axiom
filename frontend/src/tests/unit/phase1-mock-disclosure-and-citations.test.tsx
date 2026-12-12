import React from "react";
import { describe, it, expect } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import { ReportReader } from "@/components/research/ReportReader";
import { extractCitations } from "@/lib/research/citation-parser";
import type { ResearchJobResponse } from "@/types/research";

function makeJob(overrides?: Partial<ResearchJobResponse>): ResearchJobResponse {
  return {
    id: "job-phase1-1",
    project_id: "proj-1",
    workspace_id: "ws-1",
    topic: "Compare PostgreSQL and MySQL",
    engine_type: "native",
    status: "completed",
    idempotency_key: "idem-phase1-1",
    created_at: "2026-11-26T18:40:55Z",
    updated_at: "2026-11-26T18:41:04Z",
    polished_article: `# Research Report

## Findings

MySQL InnoDB manages buffer pools [1].

## References

[1] MySQL 8.4 Reference Manual - Including MySQL NDB Cluster 8.4 / refman-8.4-en.a4_compressed_compressed2-3001-6056.pdf — Page 3026 (local_vault)
[2] Notes / notes.txt (local_vault)
`,
    draft_article: null,
    error_message: null,
    execution_time_seconds: 5,
    ...overrides,
  };
}

describe("Phase 1 P0: Mock Mode Disclosure & Local Citation Provenance", () => {
  it("shows honest Mock Mode disclosure when mock_mode_enabled is true and omits it in production", () => {
    const mockJob = makeJob({
      evidence_status: "mock_mode_lexical",
      evidence_diagnostics: {
        is_zero_evidence: false,
        evidence_status: "mock_mode_lexical",
        passages_count: 10,
        claims_count: 5,
        mock_mode_enabled: true,
        local_retrieval_mode: "lexical_bm25",
        mock_mode_notice:
          "This report was generated in Mock Mode. While the real local job queue, event stream, report builder, and artifact storage executed normally, external web search and live LLM generation were bypassed, and Local document retrieval used deterministic lexical matching rather than semantic vector embeddings.",
      },
    });

    const { rerender } = render(
      <ReportReader
        polishedArticle={mockJob.polished_article}
        draftArticle={mockJob.draft_article}
        topic={mockJob.topic}
        engineType={mockJob.engine_type}
        job={mockJob}
        projectName="Research E2E Verification"
      />
    );

    expect(screen.getByText("Mock Mode")).toBeDefined();
    expect(screen.getByText(/Mock Mode Validation Notice/i)).toBeDefined();
    expect(screen.getByText(/lexical matching/i)).toBeDefined();
    expect(screen.queryByText(/Insufficient Evidence — No Substantiated Findings/i)).toBeNull();

    const prodJob = makeJob({
      evidence_status: "sufficient",
      evidence_diagnostics: {
        is_zero_evidence: false,
        evidence_status: "sufficient",
        passages_count: 10,
        claims_count: 5,
        mock_mode_enabled: false,
        local_retrieval_mode: "vector_cosine",
        mock_mode_notice: null,
      },
    });

    rerender(
      <ReportReader
        polishedArticle={prodJob.polished_article}
        draftArticle={prodJob.draft_article}
        topic={prodJob.topic}
        engineType={prodJob.engine_type}
        job={prodJob}
        projectName="Research E2E Verification"
      />
    );

    expect(screen.queryByText("Mock Mode")).toBeNull();
    expect(screen.queryByText(/Mock Mode Validation Notice/i)).toBeNull();
  });

  it("parses and displays local document citations with original filename and page number without inventing missing pages", () => {
    const job = makeJob({
      evidence_status: "mock_mode_lexical",
      evidence_diagnostics: {
        is_zero_evidence: false,
        evidence_status: "mock_mode_lexical",
        mock_mode_enabled: true,
        local_retrieval_mode: "lexical_bm25",
      },
    });

    const parsed = extractCitations(job.polished_article);
    expect(parsed.length).toBe(2);
    expect(parsed[0]).toMatchObject({
      index: 1,
      title: "MySQL 8.4 Reference Manual - Including MySQL NDB Cluster 8.4",
      originalFilename: "refman-8.4-en.a4_compressed_compressed2-3001-6056.pdf",
      pageNumber: 3026,
      isExternal: false,
    });
    expect(parsed[1].index).toBe(2);
    expect(parsed[1].originalFilename).toBe("notes.txt");
    expect(parsed[1].pageNumber).toBeUndefined();

    render(
      <ReportReader
        polishedArticle={job.polished_article}
        draftArticle={job.draft_article}
        topic={job.topic}
        engineType={job.engine_type}
        job={job}
      />
    );

    expect(screen.getByText("2 sources cited")).toBeDefined();
    expect(
      screen.getAllByText(
        /MySQL 8\.4 Reference Manual - Including MySQL NDB Cluster 8\.4 \/ refman-8\.4-en\.a4_compressed_compressed2-3001-6056\.pdf/i
      ).length
    ).toBeGreaterThan(0);
    expect(
      screen.getAllByText(/refman-8\.4-en\.a4_compressed_compressed2-3001-6056\.pdf — Page 3026/i).length
    ).toBeGreaterThan(0);

    const expandBtns = screen.getAllByTitle(/expand details/i);
    fireEvent.click(expandBtns[0]);
    expect(screen.getByText("Original Filename")).toBeDefined();
    expect(screen.getByText("Page 3026")).toBeDefined();
  });
});
