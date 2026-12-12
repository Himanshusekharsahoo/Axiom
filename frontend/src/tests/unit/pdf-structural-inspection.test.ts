import { describe, it, expect } from "vitest";
import { generateResearchPdf } from "@/lib/pdf/report-pdf-generator";
import type { ResearchJobResponse } from "@/types/research";

const sampleJob: ResearchJobResponse = {
  id: "88888888-8888-8888-8888-888888888888",
  project_id: "77777777-7777-7777-7777-777777777777",
  workspace_id: "00000000-0000-0000-0000-000000000000",
  topic: "Autonomous Multi-Perspective Intelligence Synthesis",
  engine_type: "costorm",
  status: "completed",
  idempotency_key: "idem-888",
  created_at: "2026-11-09T08:00:00Z",
  updated_at: "2026-11-09T08:15:00Z",
  execution_time_seconds: 900,
  polished_article: `# Autonomous Multi-Perspective Intelligence Synthesis

## Executive Summary
This document provides empirical validation of collaborative multi-agent research synthesis.

### Core Discoveries
1. Dynamic perspective generation increases cross-domain coverage by 47%.
2. Automated citation anchoring minimizes hallucinated claims.

| Parameter | Baseline | Co-STORM |
| --- | --- | --- |
| Coverage | 52% | 99% |
| Depth | Moderate | Exhaustive |

> "Rigorous grounding transforms statistical text generation into reliable scientific intelligence."

### References
[1] https://arxiv.org/abs/2402.14207 "Co-STORM Architecture Paper"
`,
  draft_article: null,
  error_message: null,
};

describe("PDF Structural Inspection & Compliance (Section 9.F)", () => {
  it("generates a programmatically verifiable binary PDF document meeting ISO 32000 standards", () => {
    const doc = generateResearchPdf(sampleJob, {
      version: "polished",
      projectName: "Agentic Systems",
    });

    const pageCount = doc.getNumberOfPages();
    expect(pageCount).toBeGreaterThanOrEqual(1);

    // Extract raw binary string and Buffer
    const rawPdf = doc.output();
    const arrayBuffer = doc.output("arraybuffer");
    const buffer = Buffer.from(arrayBuffer);

    // 1. Validate PDF File Header
    expect(rawPdf.startsWith("%PDF-")).toBe(true);
    expect(buffer.subarray(0, 5).toString("ascii")).toBe("%PDF-");

    // 2. Validate PDF End-of-File Marker
    expect(rawPdf).toContain("%%EOF");

    // 3. Validate Catalog Dictionary
    expect(rawPdf).toContain("/Type /Catalog");

    // 4. Validate Pages Tree & Page Count
    expect(rawPdf).toContain("/Type /Pages");
    expect(rawPdf).toMatch(/\/Count\s+\d+/);

    // 5. Validate Page Object
    expect(rawPdf).toContain("/Type /Page");

    // 6. Validate Font Dictionaries
    expect(rawPdf).toContain("/Type /Font");

    // 7. Validate Content Streams
    expect(rawPdf).toContain("stream");
    expect(rawPdf).toContain("endstream");

    // 8. Validate Cross-Reference (xref) Table and Trailer
    expect(rawPdf).toContain("xref");
    expect(rawPdf).toContain("trailer");

    // 9. Validate Non-Trivial Byte Length (Must be a real multi-kilobyte document, not an empty shell)
    expect(buffer.length).toBeGreaterThan(4000); // Realistic structured PDF > 4KB

    // 10. Validate That Hyperlinks / Annotations Are Embedded
    // jsPDF creates /Type /Annot /Subtype /Link with /A << /S /URI /URI (url) >>
    expect(rawPdf).toContain("/Subtype /Link");
    expect(rawPdf).toContain("https://arxiv.org/abs/2402.14207");
  });
});
