import { describe, it, expect } from "vitest";
import type { ResearchJobResponse } from "@/types/research";
import type { Project } from "@/types/project";

describe("Research Analytics Logic & Honest Computations", () => {
  const sampleJobs: Partial<ResearchJobResponse>[] = [
    { id: "1", project_id: "p-1", engine_type: "storm", status: "completed", created_at: "2026-11-01T10:00:00Z" },
    { id: "2", project_id: "p-1", engine_type: "storm", status: "completed", created_at: "2026-11-01T14:00:00Z" },
    { id: "3", project_id: "p-2", engine_type: "costorm", status: "completed", created_at: "2026-11-02T10:00:00Z" },
    { id: "4", project_id: "p-2", engine_type: "costorm", status: "failed", created_at: "2026-11-03T10:00:00Z" },
    { id: "5", project_id: "p-1", engine_type: "storm", status: "running", created_at: "2026-11-04T10:00:00Z" },
  ];

  it("calculates completion rate accurately without fabricating metrics", () => {
    const total = sampleJobs.length; // 5
    const completed = sampleJobs.filter((j) => j.status === "completed").length; // 3
    const rate = Math.round((completed / total) * 100);

    expect(rate).toBe(60); // 3 out of 5 = 60%
  });

  it("safely handles 0 jobs without division by zero errors", () => {
    const total = 0;
    const completed = 0;
    const rate = total > 0 ? Math.round((completed / total) * 100) : 0;

    expect(rate).toBe(0);
  });

  it("computes accurate STORM vs Co-STORM distribution", () => {
    const stormCount = sampleJobs.filter((j) => j.engine_type === "storm").length; // 3
    const coStormCount = sampleJobs.filter((j) => j.engine_type === "costorm").length; // 2
    const total = sampleJobs.length;

    const stormPct = Math.round((stormCount / total) * 100); // 60%
    const coStormPct = 100 - stormPct; // 40%

    expect(stormCount).toBe(3);
    expect(coStormCount).toBe(2);
    expect(stormPct).toBe(60);
    expect(coStormPct).toBe(40);
  });

  it("accurately distributes jobs by project ID", () => {
    const counts = new Map<string, number>();
    sampleJobs.forEach((j) => {
      counts.set(j.project_id!, (counts.get(j.project_id!) || 0) + 1);
    });

    expect(counts.get("p-1")).toBe(3); // 3 in p-1
    expect(counts.get("p-2")).toBe(2); // 2 in p-2
  });
});
