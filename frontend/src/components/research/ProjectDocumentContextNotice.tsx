"use client";

import React from "react";
import Link from "next/link";
import { Alert } from "@/components/ui/Alert";
import type { Project } from "@/types/project";
import type { DocumentResponse } from "@/lib/api/documents";

interface ProjectDocumentContextNoticeProps {
  projects: Project[];
  selectedProjectId: string;
  documents: DocumentResponse[] | null;
  total?: number;
  isLoadingDocuments?: boolean;
  isDocumentsError?: boolean;
  compact?: boolean;
  contextDisclosure?: string;
  emptyProjectMessage?: string;
}

function getParsingLabel(status: string): string {
  switch (status) {
    case "completed": return "Indexed";
    case "processing": return "Processing";
    case "pending": return "Pending";
    case "failed": return "Failed";
    default: return "Other status";
  }
}

export function ProjectDocumentContextNotice({
  projects,
  selectedProjectId,
  documents,
  total,
  isLoadingDocuments = false,
  isDocumentsError = false,
  compact = false,
  contextDisclosure,
  emptyProjectMessage,
}: ProjectDocumentContextNoticeProps) {
  const selectedProject = projects.find((project) => project.id === selectedProjectId);
  if (!selectedProject) return null;

  const managementLink = `/w/${selectedProject.workspace_id}/projects/${selectedProject.id}`;
  const commonLinkClass = "font-medium underline underline-offset-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus";

  if (isLoadingDocuments) {
    return <p className="mt-3 text-sm axiom-text-muted" role="status" aria-live="polite">Loading document context for {selectedProject.name}…</p>;
  }

  if (isDocumentsError || documents === null || total === undefined) {
    return (
      <div className="mt-3 space-y-2 rounded-lg border axiom-border axiom-bg-secondary p-3 text-sm">
        <p className="axiom-text-primary">Document context for {selectedProject.name} could not be confirmed. Counts are unavailable.</p>
        <Link href={managementLink} className={`${commonLinkClass} axiom-text-primary`}>Manage project documents</Link>
      </div>
    );
  }

  const uniqueProjectDocs = Array.from(
    new Map(
      documents
        .filter((document) => document.workspace_id === selectedProject.workspace_id)
        .filter((document) =>
          document.project_id === selectedProject.id ||
          (document.associated_project_ids ?? []).includes(selectedProject.id)
        )
        .map((document) => [document.id, document] as const)
    ).values()
  );
  const indexedCount = uniqueProjectDocs.filter((document) => document.parsing_status === "completed").length;
  const statusCounts = {
    pending: uniqueProjectDocs.filter((document) => document.parsing_status === "pending").length,
    processing: uniqueProjectDocs.filter((document) => document.parsing_status === "processing").length,
    failed: uniqueProjectDocs.filter((document) => document.parsing_status === "failed").length,
    other: uniqueProjectDocs.filter((document) => !["completed", "pending", "processing", "failed"].includes(document.parsing_status)).length,
  };
  const statusIsComplete = uniqueProjectDocs.length === total;
  const notIndexedCount = statusIsComplete ? Math.max(0, total - indexedCount) : null;
  const visibleDocs = uniqueProjectDocs.slice(0, compact ? 3 : 5);

  return (
    <section className={`mt-3 space-y-3 rounded-lg border axiom-border axiom-bg-secondary ${compact ? "p-3" : "p-4"}`} aria-labelledby="project-knowledge-heading">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h2 id="project-knowledge-heading" className="text-sm font-semibold axiom-text-primary">Research knowledge context</h2>
        <Link href={managementLink} className={`${commonLinkClass} text-sm axiom-text-primary`}>Manage project documents</Link>
      </div>
      <p className="text-xs axiom-text-muted">
        {contextDisclosure || "Project documents are considered automatically when research is submitted. The backend decides which associated documents are eligible for that execution."}
      </p>

      <div className="space-y-2" aria-live="polite">
          <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3">
            <div><dt className="text-xs axiom-text-muted">Associated</dt><dd className="text-sm font-semibold axiom-text-primary">{total}</dd></div>
            <div><dt className="text-xs axiom-text-muted">Indexed</dt><dd className="text-sm font-semibold axiom-text-primary">{statusIsComplete ? indexedCount : `${indexedCount} of ${uniqueProjectDocs.length} loaded`}</dd></div>
            <div><dt className="text-xs axiom-text-muted">Not indexed</dt><dd className="text-sm font-semibold axiom-text-primary">{notIndexedCount === null ? "Unavailable for full set" : notIndexedCount}</dd></div>
          </dl>

          {statusIsComplete ? (
            <p className="text-xs axiom-text-muted">
              Status: {statusCounts.pending} pending, {statusCounts.processing} processing, {statusCounts.failed} failed{statusCounts.other ? `, ${statusCounts.other} other` : ""}.
            </p>
          ) : (
            <p className="text-xs axiom-text-muted">
              Loaded-scope status only ({uniqueProjectDocs.length} of {total} documents): {statusCounts.pending} pending, {statusCounts.processing} processing, {statusCounts.failed} failed{statusCounts.other ? `, ${statusCounts.other} other` : ""}. Counts are not complete project-wide.
            </p>
          )}

          {total === 0 ? (
            <Alert variant="warning" title="No documents are associated with this project" className="axiom-alert-warning">
              {emptyProjectMessage ?? "Local research evidence may be unavailable. You can still submit research without documents."}
            </Alert>
          ) : visibleDocs.length > 0 && (
            <ul className="space-y-1 border-t axiom-border-soft pt-2" aria-label="Loaded associated documents">
              {visibleDocs.map((document) => (
                <li key={document.id} className="flex min-w-0 items-center justify-between gap-3 text-xs">
                  <span className="truncate axiom-text-primary">{document.title || document.original_filename}</span>
                  <span className="shrink-0 axiom-text-muted">{getParsingLabel(document.parsing_status)}</span>
                </li>
              ))}
            </ul>
          )}
          {!statusIsComplete && <p className="text-xs axiom-text-muted">Showing a bounded document sample; manage the project to view the complete library.</p>}
      </div>
    </section>
  );
}
