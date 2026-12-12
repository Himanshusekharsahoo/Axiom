import React from "react";
import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import { ReportReader } from "@/components/research/ReportReader";

describe("ReportReader and Markdown Security", () => {
  it("renders structured markdown headings, text, and tables safely", () => {
    const markdown = `
# Executive Summary
This report analyzes **frontier models**.

## Key Architectures
| Architecture | Latency | Memory |
| :--- | :--- | :--- |
| MoE | Low | High |
| Dense | Medium | Medium |

### Implementation Considerations
Details on KV caching and pipeline parallelism.
`;

    render(
      <ReportReader
        polishedArticle={markdown}
        draftArticle={null}
        topic="Frontier Architecture"
        engineType="storm"
      />
    );

    expect(screen.getAllByText("Executive Summary").length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText("Key Architectures").length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText("Implementation Considerations").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("MoE")).toBeDefined();
  });

  it("neutralizes dangerous URL schemes (javascript:, data:) in links", () => {
    const maliciousMarkdown = `
[Safe Link](https://arxiv.org/abs/2301.0001)
[XSS Attack 1](javascript:alert(document.cookie))
[XSS Attack 2](data:text/html,<script>alert(1)</script>)
[XSS Attack 3](vbscript:msgbox(1))
`;

    const { container } = render(
      <ReportReader
        polishedArticle={maliciousMarkdown}
        draftArticle={null}
        topic="Security Audit"
        engineType="storm"
      />
    );

    // Safe link must exist with target="_blank" and rel="noopener noreferrer"
    const safeAnchor = container.querySelector('a[href="https://arxiv.org/abs/2301.0001"]');
    expect(safeAnchor).not.toBeNull();
    expect(safeAnchor?.getAttribute("target")).toBe("_blank");
    expect(safeAnchor?.getAttribute("rel")).toBe("noopener noreferrer");

    // Malicious links must NOT have anchor tags with dangerous href schemes
    const jsAnchor = container.querySelector('a[href^="javascript:"]');
    expect(jsAnchor).toBeNull();

    const dataAnchor = container.querySelector('a[href^="data:"]');
    expect(dataAnchor).toBeNull();

    const vbAnchor = container.querySelector('a[href^="vbscript:"]');
    expect(vbAnchor).toBeNull();
  });

  it("displays honest source references extracted from the article", () => {
    const article = `
# AI Reasoning
Refer to [OpenAI o1 System Card](https://openai.com/index/learning-to-reason-with-llms/) and [DeepSeek R1 Technical Report](https://github.com/deepseek-ai/DeepSeek-R1).
`;

    render(
      <ReportReader
        polishedArticle={article}
        draftArticle={null}
        topic="Reasoning Models"
        engineType="storm"
      />
    );

    // Verified source titles extracted into Discovered Sources sidebar and rendered in article
    expect(screen.getAllByText("OpenAI o1 System Card").length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText("DeepSeek R1 Technical Report").length).toBeGreaterThanOrEqual(2);
  });

  it("renders empty state placeholder when no article content is compiled", () => {
    render(
      <ReportReader
        polishedArticle={null}
        draftArticle={null}
        topic="Pending Inquiry"
        engineType="storm"
      />
    );

    expect(screen.getByText("Report not yet compiled")).toBeDefined();
  });
});
