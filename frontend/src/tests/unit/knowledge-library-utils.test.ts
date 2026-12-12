import { describe, expect, it } from "vitest";
import { deduplicateById, filterAndSortDocuments, isEligibleReport, nextResearchOffset } from "@/lib/documents/knowledge-library";
import type { DocumentResponse } from "@/lib/api/documents";
import type { ResearchJobResponse, ResearchJobStatus } from "@/types/research";

const job = (id: string, status: ResearchJobStatus, polished: string | null, draft: string | null): ResearchJobResponse => ({
  id, workspace_id: "workspace", project_id: "project", topic: id, engine_type: "native",
  status, idempotency_key: id, created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
  polished_article: polished, draft_article: draft, error_message: null, execution_time_seconds: null,
});

const document = (id: string, fileType: string, createdAt: string): DocumentResponse => ({
  id, workspace_id: "workspace", project_id: "project", associated_project_ids: ["project"],
  title: id, original_filename: `${id}${fileType}`, file_type: fileType, parsing_status: "completed",
  created_at: createdAt, updated_at: createdAt,
});

describe("Knowledge Base source contracts", () => {
  it("deduplicates overlapping pages by stable identity", () => {
    expect(deduplicateById([{ id: "a" }, { id: "a" }, { id: "b" }])).toEqual([{ id: "a" }, { id: "b" }]);
  });

  it("includes completed polished or draft reports only", () => {
    expect(isEligibleReport(job("polished", "completed", "article", null))).toBe(true);
    expect(isEligibleReport(job("draft", "completed", null, "draft"))).toBe(true);
    expect(isEligibleReport(job("failed", "failed", "stale article", null))).toBe(false);
    expect(isEligibleReport(job("empty", "completed", null, null))).toBe(false);
  });

  it("advances by raw research-job page size even when a page has no eligible reports", () => {
    const rawPageWithoutReports = Array.from({ length: 100 }, (_, index) => job(`job-${index}`, "running", null, null));
    expect(nextResearchOffset([rawPageWithoutReports])).toBe(100);
    expect(nextResearchOffset([rawPageWithoutReports, []])).toBeUndefined();
    expect(nextResearchOffset([[job("short", "completed", "article", null)]])).toBeUndefined();
  });

  it("filters and sorts only the supplied loaded document set", () => {
    const documents = [document("b", ".pdf", "2026-01-02T00:00:00Z"), document("a", ".txt", "2026-01-01T00:00:00Z")];
    expect(filterAndSortDocuments(documents, {
      query: "", projectMap: new Map([["project", "Research"]]), fileType: ".pdf", status: "all", sort: "created-desc",
    }).map((item) => item.id)).toEqual(["b"]);
    expect(filterAndSortDocuments(documents, {
      query: "research", projectMap: new Map([["project", "Research"]]), fileType: "all", status: "all", sort: "name-asc",
    })).toHaveLength(2);
  });
});
