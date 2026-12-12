"use client";

import React, { useState, useEffect } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronUp, SlidersHorizontal, Database, Globe, Layers } from "lucide-react";
import { projectsApi } from "@/lib/api/projects";
import { documentKeys, documentsApi } from "@/lib/api/documents";
import { researchApi } from "@/lib/api/research";
import { workspacesApi } from "@/lib/api/workspaces";
import { useAuthStore } from "@/lib/auth-store";
import { workspaceKeys } from "@/lib/query-client";
import { resolveResearchProjectSelection, useResearchSubmission } from "@/lib/research/use-research-submission";
import { DEFAULT_USER_PREFERENCES, useUserPreferences } from "@/lib/preferences/use-user-preferences";
import { ProjectDocumentContextNotice } from "./ProjectDocumentContextNotice";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Alert } from "@/components/ui/Alert";
import { Spinner } from "@/components/ui/Spinner";
import { isTerminalEditableResearchJobStatus, type ResearchJobResponse, type ResearchSourceMode } from "@/types/research";
import { MAX_RESEARCH_TOPIC_LENGTH } from "@/lib/research/topic-label";

interface ResearchComposerProps {
  workspaceId: string;
  defaultProjectId?: string;
  recoveryJobId?: string;
  prefillJobId?: string;
  onSuccess?: (job: ResearchJobResponse) => void;
}

interface RecoveryResolution {
  key: string;
  status: "ready" | "error";
  message?: string;
  projectUnavailable?: boolean;
  engineReplacementRequired?: boolean;
  engineExplanation?: string;
}

interface EditResolution {
  key: string;
  status: "ready" | "error";
  message?: string;
  lockedProjectId?: string;
  lockedProjectName?: string;
  projectUnavailable?: boolean;
  engineReplacementRequired?: boolean;
  engineExplanation?: string;
  recoveredSearchResults: number | null;
  recoveredPerspectiveCount: number | null;
  recoveredSourceMode: ResearchSourceMode | null;
}

const SOURCE_MODE_OPTIONS: Array<{
  value: ResearchSourceMode;
  label: string;
  description: string;
  Icon: typeof Database;
}> = [
  { value: "knowledge_base", label: "Knowledge Base", description: "Research exclusively using your indexed Knowledge Base documents.", Icon: Database },
  { value: "internet", label: "Internet", description: "Discover and research relevant public internet sources. No documents required.", Icon: Globe },
  { value: "hybrid", label: "Combined", description: "Research using your Knowledge Base and relevant public internet sources.", Icon: Layers },
];

function parseResearchSourceMode(value: unknown): ResearchSourceMode | null {
  return value === "knowledge_base" || value === "internet" || value === "hybrid" ? value : null;
}

function parseRecoveredSearchResults(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) && value >= 3 && value <= 30
    ? value
    : null;
}

function parseRecoveredPerspectiveCount(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) && [2, 3, 5, 6, 7, 8].includes(value)
    ? value
    : null;
}

function isValidSearchPreference(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 3 && value <= 30;
}

function isValidPerspectivePreference(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 1 && value <= 8;
}

function formatAdvancedSettingsDisclosure(
  recoveredSearch: number | null,
  recoveredPerspectives: number | null
): string {
  if (recoveredSearch !== null && recoveredPerspectives !== null) {
    return "Advanced settings are prefilled from the original research.";
  }
  if (recoveredSearch !== null) {
    return "Evidence retrieval budget is prefilled from the original research. Requested research perspectives uses your current default.";
  }
  if (recoveredPerspectives !== null) {
    return "Requested research perspectives is prefilled from the original research. Evidence retrieval budget uses your current default.";
  }
  return "Original advanced settings are unavailable. Your current defaults are being used.";
}

const EXAMPLE_TOPICS = [
  "Compare two approaches and evaluate their evidence, trade-offs, and practical limits.",
  "Review the key literature on a topic, including major findings, disagreements, and open questions.",
  "Investigate a technical system, explain how it works, and assess its performance and failure modes.",
];

const SUBMISSION_MESSAGES = {
  topicRequired: "Please enter a research topic.",
  topicTooLong: "Research topic must not exceed 100,000 characters.",
  projectRequired: "Please select a target research project.",
  submitFailed: "Failed to submit research job.",
  corpusUnavailable: "Knowledge Base research requires at least one eligible indexed document in the selected project. Index a project document or choose Internet or Combined research.",
};

export function ResearchComposer({
  workspaceId,
  defaultProjectId,
  recoveryJobId,
  prefillJobId,
  onSuccess,
}: ResearchComposerProps) {
  const [topic, setTopic] = useState("");
  const [sourceMode, setSourceMode] = useState<ResearchSourceMode>("hybrid");
  const [projectId, setProjectId] = useState(defaultProjectId || "");
  const [maxSearchResults, setMaxSearchResults] = useState(DEFAULT_USER_PREFERENCES.max_search_results);
  const [maxPerspectives, setMaxPerspectives] = useState(DEFAULT_USER_PREFERENCES.max_perspective_count);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [recoveryAcknowledged, setRecoveryAcknowledged] = useState(false);
  const [recoveryResolution, setRecoveryResolution] = useState<RecoveryResolution | null>(null);
  const [editResolution, setEditResolution] = useState<EditResolution | null>(null);
  const initializedPrefillKey = React.useRef<string | null>(null);
  const initializedRecoveryKey = React.useRef<string | null>(null);
  const currentUserId = useAuthStore((state) => state.user?.id);
  const preferences = useUserPreferences();
  const preferenceStateOwner = React.useRef<string | null>(preferences.userId);
  const manuallyEditedPreferences = React.useRef({ search: false, perspectives: false });
  const isEditMode = Boolean(prefillJobId && !recoveryJobId);

  const { isSubmitting, error, outcomeUnknown, submit } =
    useResearchSubmission(workspaceId, SUBMISSION_MESSAGES);

  const {
    data: projects,
    isLoading: isProjectsLoading,
    isError: isProjectsError,
    refetch: refetchProjects,
  } = useQuery({
    queryKey: workspaceKeys.projects(workspaceId),
    queryFn: () => projectsApi.listProjects(workspaceId),
    enabled: !!workspaceId,
  });

  const recoveryKey = recoveryJobId ? `${workspaceId}:${recoveryJobId}` : null;
  const recoveryIdIsUuid = Boolean(
    recoveryJobId && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(recoveryJobId)
  );
  const recoveryJobQuery = useQuery({
    queryKey: workspaceKeys.researchJob(workspaceId, recoveryJobId || ""),
    queryFn: () => researchApi.getJob(workspaceId, recoveryJobId!),
    enabled: Boolean(recoveryJobId && recoveryIdIsUuid && workspaceId),
    retry: false,
  });
  const editMembersQuery = useQuery({
    queryKey: workspaceKeys.members(workspaceId),
    queryFn: () => workspacesApi.listMembers(workspaceId),
    enabled: Boolean(isEditMode && workspaceId && currentUserId),
    retry: false,
  });
  const editMemberRole = editMembersQuery.data?.find((member) => member.user_id === currentUserId)?.role;
  const editMembershipPending = Boolean(
    isEditMode && currentUserId && (editMembersQuery.isLoading || (editMembersQuery.isFetching && !editMembersQuery.data))
  );
  const editAuthorized =
    !isEditMode ||
    Boolean(
      currentUserId &&
        !editMembersQuery.isLoading &&
        !editMembersQuery.isError &&
        editMembersQuery.data &&
        (editMemberRole === "workspace_admin" || editMemberRole === "researcher")
    );
  const editMembershipDenied = Boolean(
    isEditMode &&
      (!currentUserId ||
        editMembersQuery.isError ||
        (!editMembersQuery.isLoading &&
          editMembersQuery.data &&
          editMemberRole !== "workspace_admin" &&
          editMemberRole !== "researcher"))
  );

  const prefillKey = isEditMode && prefillJobId ? `${workspaceId}:${prefillJobId}` : null;
  const prefillIdIsUuid = Boolean(
    prefillJobId && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(prefillJobId)
  );
  const prefillJobQuery = useQuery({
    queryKey: workspaceKeys.researchJob(workspaceId, prefillJobId || ""),
    queryFn: () => researchApi.getJob(workspaceId, prefillJobId!),
    enabled: Boolean(isEditMode && prefillJobId && prefillIdIsUuid && workspaceId && editAuthorized),
    retry: false,
  });
  const currentRecovery = recoveryResolution?.key === recoveryKey ? recoveryResolution : null;
  const currentEdit = editResolution?.key === prefillKey ? editResolution : null;
  const recoveryReady = Boolean(recoveryJobId && currentRecovery?.status === "ready");
  const primarySubmissionLabel = isEditMode
    ? "Start New Research"
    : recoveryReady
      ? "Create new research"
      : "Start Research";
  const recoveryProjectUnavailable = Boolean(currentRecovery?.projectUnavailable);
  const recoveryNeedsEngineAcknowledgement = Boolean(currentRecovery?.engineReplacementRequired);
  const editReady = Boolean(isEditMode && currentEdit?.status === "ready");
  const editProjectUnavailable = Boolean(currentEdit?.projectUnavailable);
  const editNeedsEngineAcknowledgement = Boolean(currentEdit?.engineReplacementRequired);
  const recoveredSearch = editReady ? (currentEdit?.recoveredSearchResults ?? null) : null;
  const recoveredPerspectives = editReady ? (currentEdit?.recoveredPerspectiveCount ?? null) : null;
  const cachedSearchPreference = isValidSearchPreference(preferences.data?.max_search_results)
    ? preferences.data.max_search_results
    : undefined;
  const cachedPerspectivePreference = isValidPerspectivePreference(preferences.data?.max_perspective_count)
    ? preferences.data.max_perspective_count
    : undefined;

  useEffect(() => {
    if (!isEditMode || !prefillJobId || !prefillKey || initializedPrefillKey.current === prefillKey) return;
    if (editMembershipPending) return;
    if (!editAuthorized || editMembershipDenied) {
      initializedPrefillKey.current = prefillKey;
      setEditResolution({
        key: prefillKey,
        status: "error",
        message: editMembersQuery.isError
          ? "Workspace permissions could not be confirmed. Return to research history and try again."
          : "You do not have permission to edit research in this workspace.",
        recoveredSearchResults: null,
        recoveredPerspectiveCount: null,
        recoveredSourceMode: null,
      });
      return;
    }
    if (!prefillIdIsUuid) {
      initializedPrefillKey.current = prefillKey;
      setEditResolution({
        key: prefillKey,
        status: "error",
        message: "This edit research link is invalid. Return to research history and try again.",
        recoveredSearchResults: null,
        recoveredPerspectiveCount: null,
        recoveredSourceMode: null,
      });
      return;
    }
    if (prefillJobQuery.isLoading || isProjectsLoading) return;
    const original = prefillJobQuery.data;
    if (prefillJobQuery.isError || !original || original.id !== prefillJobId || original.workspace_id !== workspaceId) {
      initializedPrefillKey.current = prefillKey;
      setEditResolution({
        key: prefillKey,
        status: "error",
        message: "The original research job could not be accessed in this workspace.",
        recoveredSearchResults: null,
        recoveredPerspectiveCount: null,
        recoveredSourceMode: null,
      });
      return;
    }
    if (!isTerminalEditableResearchJobStatus(original.status)) {
      initializedPrefillKey.current = prefillKey;
      setEditResolution({
        key: prefillKey,
        status: "error",
        message: "Active or unsupported research cannot be edited. Wait for completion or complete cancellation first.",
        recoveredSearchResults: null,
        recoveredPerspectiveCount: null,
        recoveredSourceMode: null,
      });
      return;
    }
    if (typeof original.topic !== "string" || !original.topic.trim()) {
      initializedPrefillKey.current = prefillKey;
      setEditResolution({
        key: prefillKey,
        status: "error",
        message: "The original request does not contain a usable research topic.",
        recoveredSearchResults: null,
        recoveredPerspectiveCount: null,
        recoveredSourceMode: null,
      });
      return;
    }
    if (isProjectsError || !projects) {
      initializedPrefillKey.current = prefillKey;
      setEditResolution({
        key: prefillKey,
        status: "error",
        message: "Available projects could not be confirmed. Refresh projects before creating edited research.",
        recoveredSearchResults: null,
        recoveredPerspectiveCount: null,
        recoveredSourceMode: null,
      });
      return;
    }

    const originalProject = projects.find((project) => project.id === original.project_id);
    const originalEngine = String(original.engine_type || "").trim();
    const normalizedEngine = originalEngine.toLowerCase().replace(/-/g, "_");
    const isNative = ["native", "axiom", "axiom_native"].includes(normalizedEngine);
    const isRetired = ["storm", "storm_wiki", "stormwiki", "costorm", "co_storm", "collaborative_storm"].includes(normalizedEngine);
    const engineExplanation = isNative
      ? undefined
      : isRetired
      ? `The original ${originalEngine || "legacy"} engine is retired. This new request can use AXIOM Native only.`
      : `The original engine identifier${originalEngine ? ` “${originalEngine}”` : ""} is not recognized. This new request can use AXIOM Native only.`;
    const parsedSearch = parseRecoveredSearchResults(original.execution_parameters?.max_search_results);
    const parsedPerspectives = parseRecoveredPerspectiveCount(original.execution_parameters?.max_perspective_count);
    const recoveredSourceMode = parseResearchSourceMode(original.execution_parameters?.source_mode);

    setTopic(original.topic);
    setSourceMode(recoveredSourceMode ?? "hybrid");
    setProjectId(originalProject ? originalProject.id : "");
    setRecoveryAcknowledged(isNative);
    setEditResolution({
      key: prefillKey,
      status: "ready",
      lockedProjectId: originalProject ? originalProject.id : "",
      lockedProjectName: originalProject ? originalProject.name : undefined,
      projectUnavailable: !originalProject,
      engineReplacementRequired: !isNative,
      engineExplanation,
      recoveredSearchResults: parsedSearch,
      recoveredPerspectiveCount: parsedPerspectives,
      recoveredSourceMode,
    });
    initializedPrefillKey.current = prefillKey;
  }, [
    editAuthorized,
    editMembersQuery.isError,
    editMembershipDenied,
    editMembershipPending,
    isEditMode,
    isProjectsError,
    isProjectsLoading,
    prefillIdIsUuid,
    prefillJobId,
    prefillJobQuery.data,
    prefillJobQuery.isError,
    prefillJobQuery.isLoading,
    prefillKey,
    projects,
    workspaceId,
  ]);

  useEffect(() => {
    if (preferenceStateOwner.current === preferences.userId) return;
    preferenceStateOwner.current = preferences.userId;
    manuallyEditedPreferences.current = { search: false, perspectives: false };
    setMaxSearchResults(DEFAULT_USER_PREFERENCES.max_search_results);
    setMaxPerspectives(DEFAULT_USER_PREFERENCES.max_perspective_count);
  }, [preferences.userId]);

  useEffect(() => {
    if (!preferences.userId || preferenceStateOwner.current !== preferences.userId) return;
    if (!manuallyEditedPreferences.current.search && recoveredSearch === null) {
      setMaxSearchResults(cachedSearchPreference ?? DEFAULT_USER_PREFERENCES.max_search_results);
    }
    if (!manuallyEditedPreferences.current.perspectives && recoveredPerspectives === null) {
      setMaxPerspectives(cachedPerspectivePreference ?? DEFAULT_USER_PREFERENCES.max_perspective_count);
    }
  }, [preferences.userId, cachedSearchPreference, cachedPerspectivePreference, recoveredSearch, recoveredPerspectives]);

  const preferenceErrorStatus = (preferences.error as { status?: number } | null)?.status;
  const preferenceAuthorizationFailed = preferenceErrorStatus === 401 || preferenceErrorStatus === 403;
  const preferenceValuesReady = Boolean(preferences.data) || (preferences.isError && !preferenceAuthorizationFailed);
  const searchBaseline =
    recoveredSearch ??
    (preferenceStateOwner.current === preferences.userId && preferences.data
      ? cachedSearchPreference
      : undefined) ?? DEFAULT_USER_PREFERENCES.max_search_results;
  const perspectivesBaseline =
    recoveredPerspectives ??
    (preferenceStateOwner.current === preferences.userId && preferences.data
      ? cachedPerspectivePreference
      : undefined) ?? DEFAULT_USER_PREFERENCES.max_perspective_count;
  const displayedMaxSearchResults = manuallyEditedPreferences.current.search
    ? maxSearchResults
    : searchBaseline;
  const displayedMaxPerspectives = manuallyEditedPreferences.current.perspectives
    ? maxPerspectives
    : perspectivesBaseline;

  useEffect(() => {
    if (!recoveryJobId || !recoveryKey) return;
    if (initializedRecoveryKey.current === recoveryKey) return;
    if (!recoveryIdIsUuid) {
      initializedRecoveryKey.current = recoveryKey;
      setRecoveryResolution({
        key: recoveryKey,
        status: "error",
        message: "This recovery link is invalid. Return to research history or start a new request.",
      });
      return;
    }
    if (recoveryJobQuery.isLoading || isProjectsLoading) return;
    if (recoveryJobQuery.isError || !recoveryJobQuery.data) {
      initializedRecoveryKey.current = recoveryKey;
      setRecoveryResolution({
        key: recoveryKey,
        status: "error",
        message: "The original research job could not be accessed in this workspace.",
      });
      return;
    }
    const original = recoveryJobQuery.data;
    if (original.id !== recoveryJobId || original.workspace_id !== workspaceId) {
      initializedRecoveryKey.current = recoveryKey;
      setRecoveryResolution({
        key: recoveryKey,
        status: "error",
        message: "The original research job is not available in this workspace.",
      });
      return;
    }
    if (original.status !== "failed") {
      initializedRecoveryKey.current = recoveryKey;
      setRecoveryResolution({
        key: recoveryKey,
        status: "error",
        message: "Only failed research jobs can be used to prepare a new request.",
      });
      return;
    }
    if (typeof original.topic !== "string" || !original.topic.trim()) {
      initializedRecoveryKey.current = recoveryKey;
      setRecoveryResolution({
        key: recoveryKey,
        status: "error",
        message: "The original job does not contain a recoverable research topic.",
      });
      return;
    }
    if (isProjectsError || !projects) {
      initializedRecoveryKey.current = recoveryKey;
      setRecoveryResolution({
        key: recoveryKey,
        status: "error",
        message: "Available projects could not be confirmed. Return to research history and try again later.",
      });
      return;
    }

    const originalEngine = String(original.engine_type || "").trim();
    const normalizedEngine = originalEngine.toLowerCase().replace(/-/g, "_");
    const isNative = ["native", "axiom", "axiom_native"].includes(normalizedEngine);
    const isRetired = ["storm", "storm_wiki", "stormwiki", "costorm", "co_storm", "collaborative_storm"].includes(normalizedEngine);
    const engineExplanation = isNative
      ? undefined
      : isRetired
      ? `The original ${originalEngine || "legacy"} engine is retired. This new request can use AXIOM Native only.`
      : `The original engine identifier${originalEngine ? ` “${originalEngine}”` : ""} is not recognized. This recovery request can use AXIOM Native only.`;

    setTopic(original.topic);
    setProjectId(projects.some((project) => project.id === original.project_id) ? original.project_id : "");
    setRecoveryAcknowledged(isNative);
    setRecoveryResolution({
      key: recoveryKey,
      status: "ready",
      projectUnavailable: !projects.some((project) => project.id === original.project_id),
      engineReplacementRequired: !isNative,
      engineExplanation,
    });
    initializedRecoveryKey.current = recoveryKey;
  }, [
    isProjectsError,
    isProjectsLoading,
    projects,
    recoveryIdIsUuid,
    recoveryJobId,
    recoveryJobQuery.data,
    recoveryJobQuery.isError,
    recoveryJobQuery.isLoading,
    recoveryKey,
    workspaceId,
  ]);

  const effectiveProjectId = isEditMode ? (currentEdit?.lockedProjectId ?? "") : projectId;

  const {
    data: documentsData,
    isLoading: isDocumentsLoading,
    isError: isDocumentsError,
  } = useQuery({
    queryKey: documentKeys.list(workspaceId, {
      limit: 100,
      project_id: effectiveProjectId || undefined,
    }),
    queryFn: () => documentsApi.listDocuments(workspaceId, {
      limit: 100,
      project_id: effectiveProjectId || undefined,
    }),
    enabled: !!workspaceId && !!effectiveProjectId,
    retry: false,
  });
  const loadedIndexedDocument = documentsData?.items.some((document) => document.parsing_status === "completed") ?? false;
  const documentListComplete = Boolean(documentsData && documentsData.items.length >= documentsData.total);
  const knowledgeBaseCorpusUnavailable = Boolean(
    sourceMode === "knowledge_base" &&
    !isDocumentsError &&
    documentListComplete &&
    !loadedIndexedDocument
  );

  // Explicit project selection: only auto-select when valid defaultProjectId is supplied
  // or when the workspace has exactly one project. Edit mode locks to original project.
  useEffect(() => {
    if (!projects) return;
    if (isEditMode) return;
    if (recoveryJobId && !recoveryReady) return;
    if (recoveryProjectUnavailable) {
      if (projectId && !projects.some((project) => project.id === projectId)) setProjectId("");
      return;
    }
    const sourceProjectId = recoveryReady ? recoveryJobQuery.data?.project_id : defaultProjectId;
    const nextProjectId = resolveResearchProjectSelection(projectId, sourceProjectId, projects);
    if (nextProjectId !== projectId) setProjectId(nextProjectId);
  }, [defaultProjectId, isEditMode, projectId, projects, recoveryJobId, recoveryJobQuery.data?.project_id, recoveryProjectUnavailable, recoveryReady]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!preferenceValuesReady || preferenceAuthorizationFailed || !preferences.userId) return;
    if (!isValidSearchPreference(displayedMaxSearchResults) || !isValidPerspectivePreference(displayedMaxPerspectives)) return;
    if (knowledgeBaseCorpusUnavailable) return;
    if (recoveryJobId && !recoveryReady) return;
    if (isEditMode) {
      if (!editReady || !editAuthorized || editProjectUnavailable || !effectiveProjectId) return;
      if (editNeedsEngineAcknowledgement && !recoveryAcknowledged) return;
    }
    if (recoveryProjectUnavailable && !projectId) return;
    if (recoveryNeedsEngineAcknowledgement && !recoveryAcknowledged) return;
    await submit({
      projectId: effectiveProjectId,
      topic,
      engineType: "native",
      sourceMode,
      parameters: {
        max_search_results: displayedMaxSearchResults,
        max_perspective_count: displayedMaxPerspectives,
      },
      onSuccess,
    });
  };

  if (isEditMode && (!currentEdit || currentEdit.status === "error")) {
    if (!currentEdit) {
      return (
        <Card className="axiom-border axiom-bg-elevated p-8">
          <div className="flex items-center justify-center gap-3 text-sm axiom-text-secondary">
            <Spinner size="sm" />
            <span>Loading the source research request...</span>
          </div>
        </Card>
      );
    }
    return (
      <Card className="axiom-border axiom-bg-elevated p-6">
        <div className="space-y-4">
          <Alert variant="danger" title="Unable to edit research">
            {currentEdit.message}
          </Alert>
          <div className="flex flex-wrap gap-2">
            <Link href={`/w/${workspaceId}/research`}>
              <Button variant="outline" size="sm">Back to research history</Button>
            </Link>
            {editAuthorized && (
              <Link href={`/w/${workspaceId}/research/new`}>
                <Button variant="secondary" size="sm">Start a new request</Button>
              </Link>
            )}
          </div>
        </div>
      </Card>
    );
  }

  if (recoveryJobId && (!currentRecovery || currentRecovery.status === "error")) {
    if (!currentRecovery) {
      return (
        <Card className="axiom-border axiom-bg-elevated p-8">
          <div className="flex items-center justify-center gap-3 text-sm axiom-text-secondary">
            <Spinner size="sm" />
            <span>Loading the failed research request...</span>
          </div>
        </Card>
      );
    }
    return (
      <Card className="axiom-border axiom-bg-elevated p-6">
        <div className="space-y-4">
          <Alert variant="danger" title="Unable to prepare research again">
            {currentRecovery.message}
          </Alert>
          <div className="flex flex-wrap gap-2">
            <Link href={`/w/${workspaceId}/research`}>
              <Button variant="outline" size="sm">Back to research history</Button>
            </Link>
            <Link href={`/w/${workspaceId}/research/new`}>
              <Button variant="secondary" size="sm">Start a new request</Button>
            </Link>
          </div>
        </div>
      </Card>
    );
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-7" aria-busy={isSubmitting}>
      {!preferenceValuesReady && !preferenceAuthorizationFailed && <p role="status" aria-live="polite" className="text-sm axiom-text-muted">Loading your account’s research defaults…</p>}
      {preferences.isError && !preferenceAuthorizationFailed && <Alert variant="warning" title="Saved research defaults unavailable">{preferences.data ? "The last loaded account preferences are in use; a refresh could not be confirmed." : "New inquiry defaults are being used for this request; your saved preferences were not confirmed."}</Alert>}
      {preferenceAuthorizationFailed && <Alert variant="danger" title="Research preferences unavailable">Your session is no longer authorized. Sign in again before submitting a new inquiry.</Alert>}
      {recoveryReady && (
        <Alert variant="info" title="Research again">
          <p>This prepares a new research job. The original job and its history remain unchanged; review the request before submitting.</p>
          <p className="mt-2">The original advanced settings and document set are not returned. This request uses the current advanced defaults and eligible documents associated with the selected project.</p>
        </Alert>
      )}
      {editReady && currentEdit && (
        <Alert variant="info" title="Create a new research from an existing one">
          <p>Your original research, reports and citations will remain unchanged.</p>
          {editResolution.recoveredSourceMode === null && (
            <p className="mt-1 text-xs axiom-text-muted">No explicit source mode is available for this older request; Combined is selected for this new research.</p>
          )}
          <p className="mt-2">{formatAdvancedSettingsDisclosure(recoveredSearch, recoveredPerspectives)}</p>
        </Alert>
      )}
      {editReady && editProjectUnavailable && (
        <Alert variant="danger" title="Original project unavailable">
          The original project is deleted, inactive, or inaccessible in this workspace. Edited research remains locked to its original project, so this request cannot be submitted.
        </Alert>
      )}
      {editReady && editNeedsEngineAcknowledgement && currentEdit?.engineExplanation && (
        <div className="space-y-2">
          <Alert variant="warning" title="Original engine cannot be reused">
            {currentEdit.engineExplanation}
          </Alert>
          <label className="flex items-start gap-2 text-sm axiom-text-secondary">
            <input
              type="checkbox"
              checked={recoveryAcknowledged}
              onChange={(event) => setRecoveryAcknowledged(event.target.checked)}
              disabled={isSubmitting}
              className="mt-1 accent-zinc-500"
            />
            <span>I understand this will create a new AXIOM Native research request.</span>
          </label>
        </div>
      )}
      {error && (
        <Alert variant="danger" title={outcomeUnknown ? "Submission outcome unclear" : "Research could not be submitted"}>
          <p>{error}</p>
          {outcomeUnknown && <p className="mt-2" role="status" aria-live="polite">Your inquiry is still here. Choose {primarySubmissionLabel} again to safely retry the same request; it will not be retried automatically.</p>}
        </Alert>
      )}

      <section aria-labelledby="project-select-label" className="space-y-2">
        <label id="project-select-label" htmlFor="project-select" className="block text-sm font-medium axiom-text-primary">
          Research project <span className="axiom-text-error" aria-hidden="true">*</span>
        </label>
        {isEditMode && currentEdit ? (
          <>
            <input
              id="project-select"
              type="text"
              readOnly
              aria-readonly="true"
              value={currentEdit.projectUnavailable ? "Original project unavailable" : (currentEdit.lockedProjectName || "")}
              aria-describedby="project-select-help"
              className="w-full cursor-not-allowed rounded-lg border axiom-border axiom-bg-secondary px-3 py-3 text-sm axiom-text-secondary opacity-90 focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
            />
            <p id="project-select-help" className="text-xs axiom-text-muted">
              Original project is read-only when editing research. Documents remain scoped to this project.
            </p>
            {projects && !currentEdit.projectUnavailable && effectiveProjectId && (
              <ProjectDocumentContextNotice
                projects={projects}
                selectedProjectId={effectiveProjectId}
                documents={documentsData?.items ?? null}
                total={documentsData?.total}
                isLoadingDocuments={isDocumentsLoading}
                isDocumentsError={isDocumentsError}
                contextDisclosure={sourceMode === "internet"
                  ? "Project documents remain associated with this project but will not be used as evidence for Internet-only research."
                  : sourceMode === "knowledge_base"
                  ? "The new research will use eligible indexed documents from this project only."
                  : "The new research can combine eligible indexed project documents with authorized public internet evidence."}
                emptyProjectMessage={sourceMode === "knowledge_base"
                  ? "Knowledge Base-only research requires at least one eligible indexed document."
                  : "You can submit without documents; local evidence will be unavailable for this project."}
              />
            )}
          </>
        ) : isProjectsLoading ? (
          <p className="flex items-center gap-2 py-2 text-sm axiom-text-muted" role="status" aria-live="polite"><Spinner size="sm" />Loading projects…</p>
        ) : isProjectsError ? (
          <div className="space-y-2" role="alert">
            <p className="text-sm axiom-text-error">Projects could not be loaded. Your inquiry will remain on this page.</p>
            <Button type="button" variant="neutralSecondary" size="sm" onClick={() => void refetchProjects()}>Try again</Button>
          </div>
        ) : projects && projects.length === 0 ? (
          <div className="space-y-2 rounded-lg border axiom-border axiom-bg-secondary p-3 text-sm">
            <p className="axiom-text-primary">Create a project before starting research.</p>
            <Link href={`/w/${workspaceId}/projects`} className="font-medium underline underline-offset-4 axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus">Go to Research Projects</Link>
          </div>
        ) : (
          <>
            <select
              id="project-select"
              value={projectId}
              onChange={(event) => setProjectId(event.target.value)}
              disabled={isSubmitting}
              className="w-full rounded-lg border axiom-border axiom-bg-secondary px-3 py-3 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
              required
              aria-describedby="project-select-help"
            >
              {projects && (projects.length > 1 || recoveryProjectUnavailable) && <option value="">Select a project</option>}
              {projects?.map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}
            </select>
            <p id="project-select-help" className="text-xs axiom-text-muted">Research and document context will be scoped to this project.</p>
            {projects && (
              <ProjectDocumentContextNotice
                projects={projects}
                selectedProjectId={projectId}
                documents={documentsData?.items ?? null}
                total={documentsData?.total}
                isLoadingDocuments={isDocumentsLoading}
                isDocumentsError={isDocumentsError}
                contextDisclosure={sourceMode === "internet"
                  ? "Project documents remain associated with this project but will not be used as evidence for Internet-only research."
                  : sourceMode === "knowledge_base"
                  ? "Only eligible indexed documents from this project will be used as research evidence."
                  : "Available eligible indexed documents can be combined with authorized public internet evidence."}
                emptyProjectMessage={sourceMode === "knowledge_base"
                  ? "Knowledge Base-only research requires at least one eligible indexed document."
                  : "You can submit without documents; local evidence will be unavailable for this project."}
              />
            )}
            {recoveryProjectUnavailable && (
              <Alert variant="warning" title="Original project unavailable">
                Select an available project explicitly before creating this new request.
              </Alert>
            )}
          </>
        )}
      </section>

      <section aria-labelledby="research-source-heading" className="space-y-2">
        <h2 id="research-source-heading" className="text-sm font-medium axiom-text-primary">Research sources</h2>
        <div
          role="radiogroup"
          aria-label="Research source mode"
          aria-describedby="research-source-description research-source-corpus"
          className="grid grid-cols-3 gap-2 rounded-lg border axiom-border axiom-bg-secondary p-1.5"
        >
          {SOURCE_MODE_OPTIONS.map(({ value, label, Icon }, index) => {
            const selected = sourceMode === value;
            return (
              <button
                key={value}
                type="button"
                role="radio"
                aria-checked={selected}
                tabIndex={selected ? 0 : -1}
                disabled={isSubmitting}
                onClick={() => setSourceMode(value)}
                onKeyDown={(event) => {
                  const keyDirection = event.key === "ArrowRight" || event.key === "ArrowDown"
                    ? 1
                    : event.key === "ArrowLeft" || event.key === "ArrowUp"
                    ? -1
                    : 0;
                  if (keyDirection) {
                    event.preventDefault();
                    const nextIndex = (index + keyDirection + SOURCE_MODE_OPTIONS.length) % SOURCE_MODE_OPTIONS.length;
                    setSourceMode(SOURCE_MODE_OPTIONS[nextIndex].value);
                    event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>('[role="radio"]')[nextIndex]?.focus();
                  } else if (event.key === "Home" || event.key === "End") {
                    event.preventDefault();
                    const nextIndex = event.key === "Home" ? 0 : SOURCE_MODE_OPTIONS.length - 1;
                    setSourceMode(SOURCE_MODE_OPTIONS[nextIndex].value);
                    event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>('[role="radio"]')[nextIndex]?.focus();
                  }
                }}
                className={`flex min-w-0 flex-col items-center justify-center gap-1 rounded-md border px-1.5 py-2 text-center text-xs font-medium transition-colors motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[color:var(--axiom-focus-ring,#0c87eb)] disabled:cursor-not-allowed disabled:opacity-60 sm:flex-row sm:gap-2 sm:px-2 ${selected
                  ? "border-[color:var(--axiom-execution-active-border,#2563eb)] bg-[color:var(--axiom-execution-active-background,#172554)] text-[color:var(--axiom-execution-active-text,#bfdbfe)]"
                  : "axiom-border axiom-bg-secondary axiom-text-secondary hover:axiom-bg-hover"}`}
              >
                <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                <span className="min-w-0 break-words">{label}</span>
              </button>
            );
          })}
        </div>
        <p id="research-source-description" className="text-xs axiom-text-muted">
          {SOURCE_MODE_OPTIONS.find((option) => option.value === sourceMode)?.description}
          {sourceMode === "internet" && " Local documents will not be used as research evidence."}
        </p>
        {sourceMode === "knowledge_base" ? (
          <p id="research-source-corpus" className="text-xs axiom-text-muted">
            At least one eligible indexed document is required.
          </p>
        ) : (
          <p id="research-source-corpus" className="text-xs axiom-text-muted">
            Private document-derived content is excluded from external web-search queries.
          </p>
        )}
        {knowledgeBaseCorpusUnavailable && (
          <Alert variant="warning" title="No eligible indexed Knowledge Base documents">
            Index at least one document in this project, or choose Internet or Combined research. The backend will verify corpus eligibility when you submit.
          </Alert>
        )}
      </section>

      <section aria-labelledby="topic-label" className="space-y-2">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <label id="topic-label" htmlFor="topic-input" className="text-base font-semibold axiom-text-primary">
            What would you like to research? <span className="axiom-text-error" aria-hidden="true">*</span>
          </label>
          <span id="topic-count" className={`text-xs tabular-nums ${topic.length > MAX_RESEARCH_TOPIC_LENGTH ? "axiom-text-error" : "axiom-text-muted"}`}>
            {topic.length.toLocaleString()} / {MAX_RESEARCH_TOPIC_LENGTH.toLocaleString()}
          </span>
        </div>
        <textarea
          id="topic-input"
          rows={10}
          value={topic}
          onChange={(event) => setTopic(event.target.value)}
          disabled={isSubmitting}
          placeholder="Describe the question, context, scope, and evidence you want the research to examine. Include as much detail as you need."
          className="min-h-[16rem] w-full resize-y rounded-lg border axiom-border axiom-bg-secondary p-4 text-base leading-relaxed axiom-text-primary placeholder:axiom-text-muted-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
          required
          aria-describedby="topic-help topic-count"
        />
        <p id="topic-help" className="text-xs axiom-text-muted">Your full inquiry is submitted. Line breaks and internal spacing are preserved; leading and trailing whitespace is trimmed.</p>
        {!topic.trim() && (
          <div className="space-y-2 pt-1">
            <p className="text-xs font-medium axiom-text-muted">Examples</p>
            <div className="flex flex-wrap gap-2">
              {EXAMPLE_TOPICS.map((prompt, index) => (
                <button
                  key={prompt}
                  type="button"
                  disabled={isSubmitting}
                  onClick={() => { if (!topic.trim()) setTopic(prompt); }}
                  className="rounded-md border axiom-border axiom-bg-secondary px-3 py-2 text-left text-xs axiom-text-primary transition-colors hover:axiom-bg-elevated focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus disabled:opacity-50"
                  aria-label={`Use research example ${index + 1}: ${prompt}`}
                >
                  {prompt}
                </button>
              ))}
            </div>
          </div>
        )}
      </section>

      {recoveryReady && currentRecovery && (
        <section className="rounded-lg border axiom-border axiom-bg-secondary p-3 text-sm">
          <p className="font-medium axiom-text-primary">New request engine: AXIOM Native</p>
          {recoveryNeedsEngineAcknowledgement && (
            <div className="mt-2 space-y-2">
              <Alert variant="warning" title="Original engine cannot be reused">{currentRecovery.engineExplanation}</Alert>
              <label className="flex items-start gap-2 text-sm axiom-text-primary">
                <input type="checkbox" checked={recoveryAcknowledged} onChange={(event) => setRecoveryAcknowledged(event.target.checked)} disabled={isSubmitting} className="mt-1 accent-zinc-500" />
                <span>I reviewed this engine change and want the new request to use AXIOM Native.</span>
              </label>
            </div>
          )}
        </section>
      )}

      <section className="border-t axiom-border-soft pt-4">
        <button
          type="button"
          onClick={() => setShowAdvanced((previous) => !previous)}
          className="flex w-full items-center justify-between gap-3 rounded-md px-2 py-2 text-sm font-medium axiom-text-primary transition-colors hover:axiom-bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus motion-reduce:transition-none"
          aria-expanded={showAdvanced}
          aria-controls="advanced-research-settings"
        >
          <span className="flex items-center gap-2">
            <SlidersHorizontal className="h-4 w-4 axiom-text-muted" aria-hidden="true" />
            <span>Advanced settings</span>
          </span>
          {showAdvanced
            ? <ChevronUp className="h-4 w-4 axiom-text-muted" aria-hidden="true" />
            : <ChevronDown className="h-4 w-4 axiom-text-muted" aria-hidden="true" />}
        </button>
        <div id="advanced-research-settings" hidden={!showAdvanced} className={showAdvanced ? "mt-4 grid grid-cols-1 gap-5 rounded-lg border axiom-border axiom-bg-secondary p-4 text-sm sm:grid-cols-2" : "hidden"}>
            <div>
              <label htmlFor="max-search-results" className="block font-medium axiom-text-primary">Evidence retrieval budget ({displayedMaxSearchResults})</label>
              <input id="max-search-results" type="range" min="3" max="30" step="1" value={displayedMaxSearchResults} onChange={(event) => { if (preferenceStateOwner.current !== preferences.userId) { preferenceStateOwner.current = preferences.userId; manuallyEditedPreferences.current = { search: false, perspectives: false }; setMaxSearchResults(DEFAULT_USER_PREFERENCES.max_search_results); setMaxPerspectives(DEFAULT_USER_PREFERENCES.max_perspective_count); } manuallyEditedPreferences.current.search = true; setMaxSearchResults(Number(event.target.value)); }} disabled={isSubmitting} className="mt-3 w-full accent-zinc-500 focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus" />
              <p className="mt-1 text-xs axiom-text-muted">Influences local passage and web retrieval budgets, subject to backend limits and execution mode. It is not a guaranteed citation count.</p>
            </div>
            <div>
              <label htmlFor="max-perspectives" className="block font-medium axiom-text-primary">Requested research perspectives ({displayedMaxPerspectives})</label>
              <input id="max-perspectives" type="range" min="1" max="8" step="1" value={displayedMaxPerspectives} onChange={(event) => { if (preferenceStateOwner.current !== preferences.userId) { preferenceStateOwner.current = preferences.userId; manuallyEditedPreferences.current = { search: false, perspectives: false }; setMaxSearchResults(DEFAULT_USER_PREFERENCES.max_search_results); setMaxPerspectives(DEFAULT_USER_PREFERENCES.max_perspective_count); } manuallyEditedPreferences.current.perspectives = true; setMaxPerspectives(Number(event.target.value)); }} disabled={isSubmitting} className="mt-3 w-full accent-zinc-500 focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus" />
              <p className="mt-1 text-xs axiom-text-muted">Sets the requested perspective count; it does not guarantee an exact number of independent agents or generated perspectives.</p>
            </div>
            <div className="sm:col-span-2">
              <Button type="button" variant="neutralSecondary" size="sm" disabled={isSubmitting || (displayedMaxSearchResults === searchBaseline && displayedMaxPerspectives === perspectivesBaseline)} onClick={() => { manuallyEditedPreferences.current = { search: false, perspectives: false }; setMaxSearchResults(searchBaseline); setMaxPerspectives(perspectivesBaseline); }}>Reset advanced settings</Button>
            </div>
        </div>
      </section>

      <footer className="flex flex-col gap-4 border-t axiom-border-soft pt-5 sm:flex-row sm:items-center sm:justify-between">
        <div className="space-y-1">
          <p className="text-sm font-semibold axiom-text-primary">AXIOM Native</p>
          <p className="text-xs axiom-text-muted">A multi-stage research pipeline. Document eligibility is determined for this project when you submit.</p>
        </div>
        <Button
          type="submit"
          variant="neutralPrimary"
          size="md"
          isLoading={isSubmitting}
          disabled={!projects || projects.length === 0 || isProjectsLoading || isProjectsError || (sourceMode === "knowledge_base" && isDocumentsLoading) || knowledgeBaseCorpusUnavailable || isSubmitting || !preferenceValuesReady || preferenceAuthorizationFailed || (recoveryJobId && !recoveryReady) || (isEditMode && (!editReady || !editAuthorized || editProjectUnavailable || !effectiveProjectId || (editNeedsEngineAcknowledgement && !recoveryAcknowledged))) || (recoveryProjectUnavailable && !projectId) || (recoveryNeedsEngineAcknowledgement && !recoveryAcknowledged)}
          className="w-full px-6 font-semibold sm:w-auto"
        >
          {isSubmitting ? "Submitting research…" : primarySubmissionLabel}
        </Button>
      </footer>
    </form>
  );
}
