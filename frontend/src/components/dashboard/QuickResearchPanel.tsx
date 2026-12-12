"use client";

import React, { useState, useEffect } from "react";
import { useRouter } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { Sparkles, ArrowRight } from "lucide-react";
import { documentKeys, documentsApi } from "@/lib/api/documents";
import { ProjectDocumentContextNotice } from "@/components/research/ProjectDocumentContextNotice";
import { Button } from "@/components/ui/Button";
import { Alert } from "@/components/ui/Alert";
import type { Project } from "@/types/project";
import { MAX_RESEARCH_TOPIC_LENGTH } from "@/lib/research/topic-label";
import { DEFAULT_USER_PREFERENCES, useUserPreferences } from "@/lib/preferences/use-user-preferences";
import { resolveResearchProjectSelection, useResearchSubmission } from "@/lib/research/use-research-submission";

interface QuickResearchPanelProps {
  workspaceId: string;
  projects?: Project[];
  defaultProjectId?: string;
  className?: string;
}

const SUBMISSION_MESSAGES = {
  topicRequired: "Please enter a research topic inquiry.",
  topicTooLong: "Topic inquiry must not exceed 100,000 characters.",
  projectRequired: "Please select a target project.",
  submitFailed: "Failed to launch research inquiry.",
};

export function QuickResearchPanel({
  workspaceId,
  projects = [],
  defaultProjectId,
  className = "",
}: QuickResearchPanelProps) {
  const router = useRouter();

  const [topic, setTopic] = useState("");
  const [projectId, setProjectId] = useState(defaultProjectId || "");
  const { isSubmitting, error, outcomeUnknown, submit } = useResearchSubmission(workspaceId, SUBMISSION_MESSAGES);
  const preferences = useUserPreferences();
  const preferenceStatus = (preferences.error as { status?: number } | null)?.status;
  const preferenceAuthorizationFailed = preferenceStatus === 401 || preferenceStatus === 403;
  const preferenceValuesReady = Boolean(preferences.data) || (preferences.isError && !preferenceAuthorizationFailed);
  const parameters = preferences.data
    ? { max_search_results: preferences.data.max_search_results, max_perspective_count: preferences.data.max_perspective_count }
    : DEFAULT_USER_PREFERENCES;

  const {
    data: documentsData,
    isLoading: isLoadingDocs,
    isError: isDocumentsError,
  } = useQuery({
    queryKey: documentKeys.list(workspaceId, {
      limit: 100,
      project_id: projectId || undefined,
    }),
    queryFn: () =>
      documentsApi.listDocuments(workspaceId, {
        limit: 100,
        project_id: projectId || undefined,
      }),
    enabled: !!workspaceId && !!projectId,
    retry: false,
  });

  useEffect(() => {
    const nextProjectId = resolveResearchProjectSelection(projectId, defaultProjectId, projects);
    if (nextProjectId !== projectId) setProjectId(nextProjectId);
  }, [defaultProjectId, projectId, projects]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    await submit({
      projectId,
      topic,
      engineType: "native",
      parameters: {
        max_search_results: parameters.max_search_results,
        max_perspective_count: parameters.max_perspective_count,
      },
      onSuccess: (job) => {
        // Navigate directly to the newly launched inquiry's live event stream timeline.
        router.push(`/w/${workspaceId}/research/${job.id}`);
      },
    });
  };

  return (
    <div
      className={`rounded-xl border axiom-border axiom-bg-elevated p-4 sm:p-5 shadow-sm space-y-4 ${className}`}
    >
      {/* Panel Header */}
      <div className="flex items-center space-x-2.5 border-b axiom-border-soft pb-3">
        <div className="flex h-6 w-6 items-center justify-center rounded-md axiom-bg-secondary border axiom-border-soft axiom-text-muted">
          <Sparkles className="h-3.5 w-3.5" />
        </div>
        <h3 className="text-sm font-semibold axiom-text-primary">
          Start New Research
        </h3>
      </div>

      <form onSubmit={handleSubmit} className="space-y-4">
        {!preferenceValuesReady && !preferenceAuthorizationFailed && <p role="status" aria-live="polite" className="text-xs axiom-text-muted">Loading your account’s research defaults…</p>}
        {preferences.isError && !preferenceAuthorizationFailed && <Alert variant="warning" title="Saved defaults unavailable">{preferences.data ? "The last loaded account preferences are in use; a refresh could not be confirmed." : "This inquiry will use the application defaults (10 search results and 3 perspectives). Saved preferences were not confirmed."}</Alert>}
        {preferenceAuthorizationFailed && <Alert variant="danger" title="Research preferences unavailable">Your session is no longer authorized. Sign in again before submitting a new inquiry.</Alert>}
        {error && (
          <Alert variant="danger" title={outcomeUnknown ? "Submission outcome unclear" : "Error"} className="axiom-alert-error">
            {error}
            {outcomeUnknown && <p className="mt-2" role="status" aria-live="polite">Your inquiry is still here. You can choose Start Research again to safely retry the same request. No automatic retry was made.</p>}
          </Alert>
        )}

        {/* Topic Input */}
        <div>
          <div className="flex items-center justify-between mb-1.5">
            <label htmlFor="quick-topic" className="block text-xs font-medium axiom-text-primary">
              Research Topic <span className="axiom-text-accent">*</span>
            </label>
            <span
              className={`text-[10px] font-mono ${
                topic.length > MAX_RESEARCH_TOPIC_LENGTH ? "axiom-text-error" : "axiom-text-muted"
              }`}
            >
              {topic.length} / {MAX_RESEARCH_TOPIC_LENGTH}
            </span>
          </div>
          <textarea
            id="quick-topic"
            rows={3}
            placeholder="e.g. KV Cache Compression in Multi-Query Attention..."
            value={topic}
            onChange={(e) => setTopic(e.target.value)}
            disabled={isSubmitting}
            required
            className="w-full rounded-lg axiom-bg-secondary border axiom-border p-2.5 text-xs axiom-text-primary placeholder:axiom-text-muted-50 focus:outline-none focus:ring-1 focus:axiom-ring-focus focus:axiom-border-interactive resize-y transition-colors"
          />
        </div>

        {/* Project Selector */}
        <div>
          <label htmlFor="quick-project" className="block text-xs font-medium axiom-text-primary mb-1.5">
            Assign Project <span className="axiom-text-accent">*</span>
          </label>
          {projects.length === 0 ? (
            <p className="text-[11px] axiom-text-muted axiom-bg-secondary p-2.5 rounded-lg border axiom-border">
              Create a project first to assign research inquiries.
            </p>
          ) : (
            <div className="relative">
              <select
                id="quick-project"
                value={projectId}
                onChange={(e) => setProjectId(e.target.value)}
                disabled={isSubmitting}
                className="w-full appearance-none rounded-lg axiom-bg-secondary border axiom-border pl-3 pr-8 py-2 text-xs axiom-text-primary focus:outline-none focus:ring-1 focus:axiom-ring-focus focus:axiom-border-interactive cursor-pointer transition-colors"
                required
              >
                {projects.length > 1 && (
                  <option value="" className="axiom-bg-elevated axiom-text-muted">
                    -- Select a target project --
                  </option>
                )}
                {projects.map((p) => (
                  <option key={p.id} value={p.id} className="axiom-bg-elevated axiom-text-primary">
                    {p.name}
                  </option>
                ))}
              </select>
              <div className="pointer-events-none absolute inset-y-0 right-0 flex items-center pr-2.5 axiom-text-muted">
                <svg
                  className="h-3.5 w-3.5 axiom-text-muted"
                  xmlns="http://www.w3.org/2000/svg"
                  viewBox="0 0 20 20"
                  fill="currentColor"
                  aria-hidden="true"
                >
                  <path
                    fillRule="evenodd"
                    d="M5.23 7.21a.75.75 0 011.06.02L10 11.168l3.71-3.938a.75.75 0 111.08 1.04l-4.25 4.5a.75.75 0 01-1.08 0l-4.25-4.5a.75.75 0 01.02-1.06z"
                    clipRule="evenodd"
                  />
                </svg>
              </div>
            </div>
          )}
          <ProjectDocumentContextNotice
            projects={projects}
            selectedProjectId={projectId}
            documents={documentsData?.items ?? null}
            total={documentsData?.total}
            isLoadingDocuments={isLoadingDocs}
            isDocumentsError={isDocumentsError}
            compact
          />
        </div>

        <p className="text-[11px] axiom-text-muted" aria-label="Research engine">
          New research runs on AXIOM Native.
        </p>

        {/* Action Button */}
        <div className="pt-1">
          <Button
            type="submit"
            size="sm"
            isLoading={isSubmitting}
            disabled={isSubmitting || projects.length === 0 || !preferenceValuesReady || preferenceAuthorizationFailed || !preferences.userId}
            className="w-full axiom-bg-button axiom-button-foreground hover:axiom-bg-button-hover active:axiom-bg-button-pressed disabled:axiom-bg-disabled disabled:axiom-text-disabled font-semibold text-xs border-0 shadow-none transition-colors flex items-center justify-center space-x-1.5"
          >
            <span>{isSubmitting ? "Launching Inquiry..." : "Start Research"}</span>
            <ArrowRight className="h-3.5 w-3.5" />
          </Button>
        </div>
      </form>
    </div>
  );
}
