import { describe, expect, it } from "vitest";
import type { Project } from "@/types/project";
import type { ResearchJobResponse } from "@/types/research";
import { filterAndSortProjects, summarizeResearchJobs } from "@/lib/projects/project-utils";

const projects: Project[] = [
  { id: "p1", workspace_id: "w1", name: "Zeta", description: "Climate work", created_at: "2025-02-01T00:00:00Z", updated_at: "2025-02-03T00:00:00Z" },
  { id: "p2", workspace_id: "w1", name: "Alpha", description: null, created_at: "2025-01-01T00:00:00Z", updated_at: "2025-02-04T00:00:00Z" },
];

const job = (id: string, status: ResearchJobResponse["status"]): ResearchJobResponse => ({
  id, project_id: "p1", workspace_id: "w1", topic: "Topic", engine_type: "native", status,
  idempotency_key: id, created_at: "2025-02-01T00:00:00Z", updated_at: "2025-02-01T00:00:00Z",
  polished_article: null, draft_article: null, error_message: null, execution_time_seconds: null,
});

describe("project list and complete-history metric helpers", () => {
  it("filters by name or description and sorts without mutating the source", () => {
    const result = filterAndSortProjects(projects, "climate", "name-asc");
    expect(result.map((project) => project.id)).toEqual(["p1"]);
    expect(projects.map((project) => project.id)).toEqual(["p1", "p2"]);
    expect(filterAndSortProjects(projects, "", "updated-desc").map((project) => project.id)).toEqual(["p2", "p1"]);
  });

  it("counts unique inquiries and delegates active classification to the shared status helper", () => {
    const jobs = [job("a", "completed"), job("b", "cancel_requested"), job("c", "cancelled"), job("b", "cancel_requested")];
    expect(summarizeResearchJobs(jobs)).toEqual({ inquiries: 3, completed: 1, active: 1 });
  });
});
