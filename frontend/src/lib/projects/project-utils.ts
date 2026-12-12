import type { Project } from "@/types/project";
import type { ResearchJobResponse } from "@/types/research";
import { isActiveResearchJobStatus } from "@/types/research";

export type ProjectSortOrder = "created-desc" | "created-asc" | "updated-desc" | "name-asc" | "name-desc";

export function filterAndSortProjects(projects: readonly Project[], search: string, order: ProjectSortOrder): Project[] {
  const term = search.trim().toLocaleLowerCase();
  return projects.filter((project) => !term || project.name.toLocaleLowerCase().includes(term) || (project.description ?? "").toLocaleLowerCase().includes(term))
    .slice()
    .sort((a, b) => {
      if (order === "created-asc") return Date.parse(a.created_at) - Date.parse(b.created_at);
      if (order === "updated-desc") return Date.parse(b.updated_at) - Date.parse(a.updated_at);
      if (order === "name-asc") return a.name.localeCompare(b.name);
      if (order === "name-desc") return b.name.localeCompare(a.name);
      return Date.parse(b.created_at) - Date.parse(a.created_at);
    });
}

export function summarizeResearchJobs(jobs: readonly ResearchJobResponse[]) {
  const uniqueJobs = [...new Map(jobs.map((job) => [job.id, job])).values()];
  return {
    inquiries: uniqueJobs.length,
    completed: uniqueJobs.filter((job) => job.status === "completed").length,
    active: uniqueJobs.filter((job) => isActiveResearchJobStatus(job.status)).length,
  };
}
