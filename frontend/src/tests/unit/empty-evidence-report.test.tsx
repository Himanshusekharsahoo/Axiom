import React from "react";
import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import { ReportReader } from "@/components/research/ReportReader";
import type { ResearchJobResponse } from "@/types/research";

function makeBaseJob(overrides?: Partial<ResearchJobResponse>): ResearchJobResponse {
  return {
    id: "job-1",
    project_id: "proj-1",
    workspace_id: "ws-1",
    topic: "Compare PostgreSQL and MySQL",
    engine_type: "native",
    status: "completed",
    idempotency_key: "idem-1",
    created_at: "2026-11-26T17:17:07Z",
    updated_at: "2026-11-26T17:17:10Z",
    polished_article: "# Report\n\nValid grounded findings [1](https://postgresql.org).",
    draft_article: null,
    error_message: null,
    execution_time_seconds: 2,
    ...overrides,
  };
}

describe("Empty-Evidence Report Presentation (Fix C)", () => {
  it("displays prominent insufficient-evidence warning for zero-evidence job", () => {
    const emptyJob = makeBaseJob({
      polished_article:
        "# Research Report (Insufficient Evidence): Compare PostgreSQL and MySQL\n\n> **Executive Summary**: Research execution completed, but insufficient evidence was available to produce substantiated findings.",
      evidence_status: "insufficient_evidence",
      evidence_diagnostics: {
        is_zero_evidence: true,
        evidence_status: "insufficient_evidence",
        passages_count: 0,
        claims_count: 0,
        project_indexed_document_count: 0,
        mock_mode_enabled: true,
        reasons: [
          "No documents are associated with the selected target project.",
          "External web retrieval was unavailable because Mock Mode (STORM_MOCK_ENGINE) is enabled.",
        ],
      },
    });

    render(
      <ReportReader
        polishedArticle={emptyJob.polished_article}
        draftArticle={emptyJob.draft_article}
        topic={emptyJob.topic}
        engineType={emptyJob.engine_type}
        job={emptyJob}
        projectName="new test"
      />
    );

    expect(screen.getAllByText("Insufficient Evidence").length).toBeGreaterThan(0);
    expect(
      screen.getByText(/Insufficient Evidence — No Substantiated Findings/i)
    ).toBeDefined();
    expect(
      screen.getAllByText(
        /Research execution completed, but insufficient evidence was available to produce substantiated findings\./i
      ).length
    ).toBeGreaterThan(0);
    expect(
      screen.getByText(/No documents are associated with the selected target project\./i)
    ).toBeDefined();
  });

  it("does not show zero-evidence warning for normal evidence-backed reports", () => {
    const groundedJob = makeBaseJob({
      evidence_status: "sufficient",
      evidence_diagnostics: {
        is_zero_evidence: false,
        evidence_status: "sufficient",
        passages_count: 12,
        claims_count: 4,
      },
    });

    render(
      <ReportReader
        polishedArticle={groundedJob.polished_article}
        draftArticle={groundedJob.draft_article}
        topic={groundedJob.topic}
        engineType={groundedJob.engine_type}
        job={groundedJob}
        projectName="Research E2E Verification"
      />
    );

    expect(
      screen.queryByText(/Insufficient Evidence — No Substantiated Findings/i)
    ).toBeNull();
  });

  it("does not falsely classify incomplete coverage reports as zero-evidence when evidence exists", () => {
    const partialCoverageJob = makeBaseJob({
      polished_article:
        "# Research Report: Compare PostgreSQL and MySQL\n\n> **Executive Summary**: Findings compiled with partial coverage limitations.\n\n## Findings\n\nMVCC prevents read locks [1](local://doc-1).",
      evidence_status: "sufficient",
      evidence_diagnostics: {
        is_zero_evidence: false,
        evidence_status: "sufficient",
        passages_count: 2,
        claims_count: 1,
      },
    });

    render(
      <ReportReader
        polishedArticle={partialCoverageJob.polished_article}
        draftArticle={partialCoverageJob.draft_article}
        topic={partialCoverageJob.topic}
        engineType={partialCoverageJob.engine_type}
        job={partialCoverageJob}
      />
    );

    expect(
      screen.queryByText(/Insufficient Evidence — No Substantiated Findings/i)
    ).toBeNull();
  });
});
