import { describe, it, expect, vi } from "vitest";
import {
  sanitizeFilename,
  parseMarkdownToBlocks,
  generateResearchPdf,
  downloadReportPdf,
} from "@/lib/pdf/report-pdf-generator";
import type { ResearchJobResponse } from "@/types/research";

const mockJob: ResearchJobResponse = {
  id: "44444444-4444-4444-4444-444444444444",
  project_id: "11111111-1111-1111-1111-111111111111",
  workspace_id: "00000000-0000-0000-0000-000000000000",
  topic: "Neural Scaling Laws & Emergence",
  engine_type: "storm",
  status: "completed",
  idempotency_key: "idem-444",
  created_at: "2026-11-09T10:00:00Z",
  updated_at: "2026-11-09T10:05:00Z",
  execution_time_seconds: 300,
  polished_article: `# Neural Scaling Laws & Emergence

## 1. Introduction
Empirical scaling laws show that cross-entropy loss follows a power law relationship with compute, parameters, and dataset size.

### 1.1 Compute vs Parameters
Parameters increase performance predictably:
- Compute optimal training tokens (Chinchilla)
- Over-parameterization benefits

> "Scale is all you need, provided inductive biases do not counteract gradient dynamics."

| Architecture | Parameters | Optimal Tokens |
| --- | --- | --- |
| LLaMA-7B | 7B | 1.0T |
| LLaMA-70B | 70B | 1.4T |

Here is an example code snippet:
\`\`\`python
def compute_loss(params, tokens):
    return (params ** -0.34) + (tokens ** -0.28)
\`\`\`

## 2. Discovered References
Further details can be found at [Kaplan et al. (2020)](https://arxiv.org/abs/2001.08361) and [Hoffmann et al. (2022)](https://arxiv.org/abs/2203.15556).
`,
  draft_article: `# Draft: Neural Scaling Laws
Rough draft notes on scaling.
`,
  error_message: null,
};

describe("PDF Report Generator", () => {
  it("sanitizes filenames correctly across platforms and versions", () => {
    const filenamePolished = sanitizeFilename("Neural Scaling Laws & Emergence?!", "polished");
    expect(filenamePolished).toBe("axiom-neural-scaling-laws-emergence-polished.pdf");

    const filenameDraft = sanitizeFilename("Complex / Path : Name", "draft");
    expect(filenameDraft).toBe("axiom-complex-path-name-draft.pdf");

    const filenameEmpty = sanitizeFilename("", "polished");
    expect(filenameEmpty).toBe("axiom-research-report-polished.pdf");
  });

  it("parses markdown into structural blocks and extracts genuine citations", () => {
    const { blocks, citations } = parseMarkdownToBlocks(mockJob.polished_article!);

    expect(blocks.some((b) => b.type === "h1" && b.text.includes("Neural Scaling"))).toBe(true);
    expect(blocks.some((b) => b.type === "h2" && b.text.includes("1. Introduction"))).toBe(true);
    expect(blocks.some((b) => b.type === "h3" && b.text.includes("1.1 Compute"))).toBe(true);
    expect(blocks.some((b) => b.type === "blockquote")).toBe(true);
    expect(blocks.some((b) => b.type === "table")).toBe(true);
    expect(blocks.some((b) => b.type === "code")).toBe(true);
    expect(blocks.some((b) => b.type === "list-item")).toBe(true);

    expect(citations.length).toBe(2);
    expect(citations[0].url).toBe("https://arxiv.org/abs/2001.08361");
    expect(citations[0].title).toBe("Kaplan et al. (2020)");
    expect(citations[1].url).toBe("https://arxiv.org/abs/2203.15556");
  });

  it("generates a valid PDF with correct binary header and page structure for polished article", () => {
    const doc = generateResearchPdf(mockJob, {
      version: "polished",
      projectName: "Deep Learning Research",
    });

    expect(doc).toBeDefined();
    expect(doc.getNumberOfPages()).toBeGreaterThanOrEqual(1);

    // Verify binary output format
    const outputString = doc.output("datauristring");
    expect(outputString).toContain("data:application/pdf");

    const rawPdf = doc.output();
    expect(rawPdf.startsWith("%PDF-")).toBe(true);
  });

  it("generates a valid PDF for draft article", () => {
    const doc = generateResearchPdf(mockJob, {
      version: "draft",
      projectName: "Draft Project",
    });

    expect(doc).toBeDefined();
    expect(doc.getNumberOfPages()).toBe(1);
    const rawPdf = doc.output();
    expect(rawPdf.startsWith("%PDF-")).toBe(true);
  });

  it("throws error when requested article content is missing", () => {
    const emptyJob: ResearchJobResponse = {
      ...mockJob,
      polished_article: null,
      draft_article: null,
    };

    expect(() =>
      generateResearchPdf(emptyJob, { version: "polished" })
    ).toThrow("Cannot export PDF: No content available");
  });

  it("handles long reports with multi-page pagination gracefully", () => {
    // Generate a long article with 50 paragraphs
    const longArticle = Array.from({ length: 60 })
      .map((_, i) => `## Section ${i + 1}\n\nThis is paragraph content for section ${i + 1} with deep exploration of autonomous research intelligence and scaling dynamics. Each paragraph contains enough text to evaluate layout flow and multi-page pagination.\n`)
      .join("\n");

    const longJob: ResearchJobResponse = {
      ...mockJob,
      polished_article: longArticle,
    };

    const doc = generateResearchPdf(longJob, { version: "polished" });
    expect(doc.getNumberOfPages()).toBeGreaterThan(1);

    const rawPdf = doc.output();
    expect(rawPdf.startsWith("%PDF-")).toBe(true);
  });

  it("handles unicode text without crashing", () => {
    const unicodeJob: ResearchJobResponse = {
      ...mockJob,
      polished_article: `# Unicode Test: 日本語 • Éléments • ⚡ Energy • α + β = γ\n\nTesting multilingual content and mathematical symbols.`,
    };

    const doc = generateResearchPdf(unicodeJob, { version: "polished" });
    expect(doc).toBeDefined();
    expect(doc.output().startsWith("%PDF-")).toBe(true);
  });

  it("downloads PDF and revokes temporary object URL", async () => {
    const createObjectURLMock = vi.fn().mockReturnValue("blob:http://localhost/mock-uuid");
    const revokeObjectURLMock = vi.fn();

    window.URL.createObjectURL = createObjectURLMock;
    window.URL.revokeObjectURL = revokeObjectURLMock;

    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    await downloadReportPdf(mockJob, {
      version: "polished",
      projectName: "AI Foundations",
    });

    expect(createObjectURLMock).toHaveBeenCalledTimes(1);
    expect(clickSpy).toHaveBeenCalledTimes(1);
    expect(revokeObjectURLMock).toHaveBeenCalledWith("blob:http://localhost/mock-uuid");

    clickSpy.mockRestore();
  });

  it("preserves cited footnote references while excluding unreferenced footnotes", () => {
    const markdownWithFootnotes = `# Evidence Check
Verified claim [1] with inline evidence.

[^1]: https://arxiv.org/abs/2001.08361 "Used Source"
[^2]: https://example.org/unused "Uncited Source"
`;

    const { citations } = parseMarkdownToBlocks(markdownWithFootnotes);
    expect(citations.length).toBe(1);
    expect(citations[0].index).toBe(1);
    expect(citations[0].url).toBe("https://arxiv.org/abs/2001.08361");
  });
});
