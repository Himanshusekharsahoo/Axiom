"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { researchApi } from "@/lib/api/research";
import { workspaceKeys } from "@/lib/query-client";
import { MAX_RESEARCH_TOPIC_LENGTH } from "@/lib/research/topic-label";
import type { ResearchEngineType, ResearchJobResponse, ResearchSourceMode } from "@/types/research";
import { ApiError } from "@/types/api";

export interface ResearchSubmissionMessages {
  topicRequired: string;
  topicTooLong: string;
  projectRequired: string;
  submitFailed: string;
  corpusUnavailable?: string;
}

export interface ResearchSubmissionInput {
  topic: string;
  projectId: string;
  engineType: ResearchEngineType;
  sourceMode?: ResearchSourceMode;
  parameters?: Record<string, unknown>;
  onSuccess?: (job: ResearchJobResponse) => void;
}

interface SubmissionAttempt {
  key: string;
  requestSignature: string | null;
}

interface WorkspaceSubmissionUiState {
  isSubmitting: boolean;
  error: string | null;
  outcomeUnknown: boolean;
}

/** Resolve project defaults consistently while leaving each form's state local. */
export function resolveResearchProjectSelection(
  currentProjectId: string,
  defaultProjectId: string | undefined,
  projects: ReadonlyArray<{ id: string }>
): string {
  if (defaultProjectId && projects.some((project) => project.id === defaultProjectId)) {
    return currentProjectId || defaultProjectId;
  }
  if (projects.length === 1) return projects[0].id;
  if (currentProjectId && !projects.some((project) => project.id === currentProjectId)) return "";
  return currentProjectId;
}

/** Shared workspace-scoped research submission lifecycle for the independent forms. */
export function useResearchSubmission(
  workspaceId: string,
  messages: ResearchSubmissionMessages
) {
  const queryClient = useQueryClient();
  const attemptsByWorkspace = useRef(new Map<string, SubmissionAttempt>());
  const activeWorkspaceId = useRef(workspaceId);
  activeWorkspaceId.current = workspaceId;
  const submittingWorkspaces = useRef(new Set<string>());
  const [uiStateByWorkspace, setUiStateByWorkspace] = useState(
    new Map<string, WorkspaceSubmissionUiState>()
  );
  const [idempotencyKey, setIdempotencyKey] = useState("");
  const uiState = uiStateByWorkspace.get(workspaceId) ?? { isSubmitting: false, error: null, outcomeUnknown: false };

  const updateWorkspaceUi = useCallback(
    (targetWorkspaceId: string, patch: Partial<WorkspaceSubmissionUiState>) => {
      setUiStateByWorkspace((previous) => {
        const next = new Map(previous);
        next.set(targetWorkspaceId, {
          ...(next.get(targetWorkspaceId) ?? { isSubmitting: false, error: null, outcomeUnknown: false }),
          ...patch,
        });
        return next;
      });
    },
    []
  );

  useEffect(() => {
    let attempt = attemptsByWorkspace.current.get(workspaceId);
    if (!attempt) {
      attempt = { key: crypto.randomUUID(), requestSignature: null };
      attemptsByWorkspace.current.set(workspaceId, attempt);
    }
    setIdempotencyKey(attempt.key);
  }, [workspaceId]);

  const submit = useCallback(async (input: ResearchSubmissionInput) => {
    const submissionWorkspaceId = workspaceId;
    if (submittingWorkspaces.current.has(submissionWorkspaceId)) return null;
    updateWorkspaceUi(submissionWorkspaceId, { error: null, outcomeUnknown: false });

    const topic = input.topic.trim();
    if (!topic) {
      updateWorkspaceUi(submissionWorkspaceId, { error: messages.topicRequired });
      return null;
    }
    if (topic.length > MAX_RESEARCH_TOPIC_LENGTH) {
      updateWorkspaceUi(submissionWorkspaceId, { error: messages.topicTooLong });
      return null;
    }
    if (!input.projectId) {
      updateWorkspaceUi(submissionWorkspaceId, { error: messages.projectRequired });
      return null;
    }

    submittingWorkspaces.current.add(submissionWorkspaceId);
    updateWorkspaceUi(submissionWorkspaceId, { isSubmitting: true });
    try {
      const requestSignature = JSON.stringify({
        project_id: input.projectId,
        topic,
        source_mode: input.sourceMode ?? "hybrid",
        engine_type: input.engineType,
        parameters: input.parameters ?? null,
      });
      let attempt = attemptsByWorkspace.current.get(submissionWorkspaceId);
      if (!attempt) {
        attempt = { key: crypto.randomUUID(), requestSignature: null };
        attemptsByWorkspace.current.set(submissionWorkspaceId, attempt);
      }
      if (attempt.requestSignature && attempt.requestSignature !== requestSignature) {
        attempt.key = crypto.randomUUID();
      }
      attempt.requestSignature = requestSignature;
      if (activeWorkspaceId.current === submissionWorkspaceId) setIdempotencyKey(attempt.key);

      const job = await researchApi.submitJob(submissionWorkspaceId, {
        project_id: input.projectId,
        topic,
        source_mode: input.sourceMode ?? "hybrid",
        engine_type: input.engineType,
        idempotency_key: attempt.key,
        ...(input.parameters ? { parameters: input.parameters } : {}),
      });

      queryClient.setQueryData(
        workspaceKeys.researchJob(submissionWorkspaceId, job.id),
        job
      );
      await Promise.all([
        queryClient.invalidateQueries({
          queryKey: workspaceKeys.research(submissionWorkspaceId),
        }),
        queryClient.invalidateQueries({
          queryKey: workspaceKeys.telemetryJobs(submissionWorkspaceId),
        }),
      ]);
      attempt.key = crypto.randomUUID();
      attempt.requestSignature = null;
      if (activeWorkspaceId.current === submissionWorkspaceId) setIdempotencyKey(attempt.key);
      input.onSuccess?.(job);
      return job;
    } catch (err) {
      const outcomeUnknown = !(err instanceof ApiError) || err.status === 0 || err.status >= 500;
      updateWorkspaceUi(submissionWorkspaceId, {
        error: outcomeUnknown
          ? "We could not confirm whether the request was accepted."
          : err instanceof ApiError && err.code === "RESEARCH_SOURCE_CORPUS_UNAVAILABLE"
          ? messages.corpusUnavailable ?? err.message
          : err instanceof Error
          ? err.message
          : messages.submitFailed,
        outcomeUnknown,
      });
      return null;
    } finally {
      submittingWorkspaces.current.delete(submissionWorkspaceId);
      updateWorkspaceUi(submissionWorkspaceId, { isSubmitting: false });
    }
  }, [messages, queryClient, updateWorkspaceUi, workspaceId]);

  return {
    idempotencyKey,
    isSubmitting: uiState.isSubmitting,
    error: uiState.error,
    outcomeUnknown: uiState.outcomeUnknown,
    submit,
  };
}
