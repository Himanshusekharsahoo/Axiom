import { describe, it, expect } from "vitest";
import {
  extractHeadings,
  extractCitations,
  sanitizeSafeUrl,
  extractDomain,
  generateHeadingSlug,
} from "@/lib/research/citation-parser";

describe("Citation & Reference Parser", () => {
  it("sanitizes safe URLs and blocks malicious protocols", () => {
    expect(sanitizeSafeUrl("https://arxiv.org/abs/1234")).toBe("https://arxiv.org/abs/1234");
    expect(sanitizeSafeUrl("http://nature.com/articles/s41586")).toBe("http://nature.com/articles/s41586");
    expect(sanitizeSafeUrl("#section-1")).toBe("#section-1");

    // Malicious protocols
    expect(sanitizeSafeUrl("javascript:alert(1)")).toBeUndefined();
    expect(sanitizeSafeUrl("data:text/html;base64,PHNjcmlwdD4=")).toBeUndefined();
    expect(sanitizeSafeUrl("vbscript:msgbox")).toBeUndefined();
    expect(sanitizeSafeUrl(undefined)).toBeUndefined();
  });

  it("extracts domain hostnames correctly", () => {
    expect(extractDomain("https://www.nature.com/articles/123")).toBe("nature.com");
    expect(extractDomain("https://arxiv.org/abs/2203.15556")).toBe("arxiv.org");
    expect(extractDomain("invalid-url")).toBe("source-link");
  });

  it("generates heading slugs consistently", () => {
    expect(generateHeadingSlug("1. Introduction & Background")).toBe("1-introduction-background");
    expect(generateHeadingSlug("Key Findings & Results (2026)")).toBe("key-findings-results-2026");
  });

  it("extracts hierarchical headings from markdown", () => {
    const md = `
# Executive Summary
Overview of findings.

## Methodology
Details on setup.

### Dataset Sampling
Specifics on data.
`;
    const headings = extractHeadings(md);
    expect(headings.length).toBe(3);
    expect(headings[0]).toEqual({
      id: "executive-summary",
      text: "Executive Summary",
      level: 1,
    });
    expect(headings[1]).toEqual({
      id: "methodology",
      text: "Methodology",
      level: 2,
    });
    expect(headings[2]).toEqual({
      id: "dataset-sampling",
      text: "Dataset Sampling",
      level: 3,
    });
  });

  it("extracts markdown links and enforces honest verification labeling", () => {
    const md = `
Research was grounded in [Attention Is All You Need](https://arxiv.org/abs/1706.03762) and [Chinchilla](https://arxiv.org/abs/2203.15556).

### References
[1] https://deepmind.google/technologies/chinchilla/ "DeepMind Chinchilla Research"
`;

    const citations = extractCitations(md);
    expect(citations.length).toBeGreaterThanOrEqual(2);

    // Verify truthfulness invariant: NEVER claim verified/fact-checked
    for (const c of citations) {
      expect(c.verificationStatus).toBe("extracted_reference");
      expect(c.verificationNote).toContain("Not independently fact-checked");
      expect(c.url.startsWith("https://")).toBe(true);
    }
  });

  it("deduplicates identical URLs cleanly", () => {
    const md = `
First mention [Paper](https://arxiv.org/abs/1706.03762).
Second mention [Paper again](https://arxiv.org/abs/1706.03762).
`;
    const citations = extractCitations(md);
    expect(citations.length).toBe(1);
    expect(citations[0].index).toBe(1);
  });

  it("extracts only valid publication and retrieval metadata from compiled external references", () => {
    const citations = extractCitations(`# Report\n\n## References\n[3] Public Evidence (2025-02-28) - https://example.org/research. Retrieved 2026-12-12T10:11:12+00:00 UTC.\n[4] No date - https://example.org/other. Retrieved unknown UTC.`);
    expect(citations).toHaveLength(2);
    expect(citations[0]).toMatchObject({ index: 3, publicationDate: "2025-02-28", retrievedAt: "2026-12-12T10:11:12+00:00", url: "https://example.org/research" });
    expect(citations[1].publicationDate).toBeUndefined();
    expect(citations[1].retrievedAt).toBeUndefined();
  });
});
