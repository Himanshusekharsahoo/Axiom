import type { DocumentResponse } from "@/lib/api/documents";
import type { ResearchJobResponse } from "@/types/research";

export type DocumentSort = "created-desc" | "created-asc" | "name-asc" | "size-asc";

export function deduplicateById<T extends { id: string }>(items: T[]): T[] {
  const seen = new Set<string>();
  return items.filter((item) => {
    if (seen.has(item.id)) return false;
    seen.add(item.id);
    return true;
  });
}

export function isEligibleReport(job: ResearchJobResponse): boolean {
  return job.status === "completed" && Boolean(job.polished_article || job.draft_article);
}

export function filterAndSortDocuments(
  documents: DocumentResponse[],
  options: {
    query: string;
    projectMap: Map<string, string>;
    fileType: string;
    status: string;
    sort: DocumentSort;
  }
): DocumentResponse[] {
  const query = options.query.trim().toLocaleLowerCase();
  const filtered = documents.filter((document) => {
    const projectNames = (document.associated_project_ids ?? [document.project_id])
      .map((projectId) => options.projectMap.get(projectId) ?? "")
      .join(" ");
    const matchesQuery = !query || `${document.title} ${document.original_filename} ${projectNames}`.toLocaleLowerCase().includes(query);
    const rawType = (document.file_type || document.original_filename.split(".").pop() || "").toLocaleLowerCase();
    const extension = rawType.startsWith(".") ? rawType : `.${rawType}`;
    const matchesType = options.fileType === "all" || extension === options.fileType;
    const matchesStatus = options.status === "all" || document.parsing_status === options.status;
    return matchesQuery && matchesType && matchesStatus;
  });

  return filtered.sort((a, b) => {
    if (options.sort === "name-asc") return (a.title || a.original_filename).localeCompare(b.title || b.original_filename);
    if (options.sort === "size-asc") return (a.file_size_bytes ?? -1) - (b.file_size_bytes ?? -1);
    const dateDifference = Date.parse(a.created_at) - Date.parse(b.created_at);
    return options.sort === "created-asc" ? dateDifference : -dateDifference;
  });
}

export function nextResearchOffset(pages: ResearchJobResponse[][], pageSize = 100): number | undefined {
  const lastPage = pages.at(-1);
  if (!lastPage || lastPage.length < pageSize) return undefined;
  return pages.reduce((count, page) => count + page.length, 0);
}
