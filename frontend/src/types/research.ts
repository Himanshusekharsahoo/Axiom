/**
 * Research Job and Event Streaming Types matching backend Pydantic schemas.
 * 
 * IMPORTANT: ResearchJobResponse does NOT contain an integer progress field.
 * Progress is derived exclusively from SSE runtime events or stage status.
 */

export type ResearchEngineType = "native" | "storm" | "costorm" | "co_storm";
export type ResearchSourceMode = "knowledge_base" | "internet" | "hybrid";

export type ResearchJobStatus =
  | "queued"
  | "dispatching"
  | "running"
  | "cancel_requested"
  | "cancelled"
  | "completed"
  | "failed";

export const ACTIVE_RESEARCH_JOB_STATUSES: ReadonlySet<ResearchJobStatus> = new Set([
  "queued",
  "dispatching",
  "running",
  "cancel_requested",
]);

export function isActiveResearchJobStatus(status?: ResearchJobStatus | string | null): boolean {
  return !!status && ACTIVE_RESEARCH_JOB_STATUSES.has(status as ResearchJobStatus);
}

export const EDITABLE_TERMINAL_RESEARCH_JOB_STATUSES: ReadonlySet<ResearchJobStatus> = new Set([
  "completed",
  "failed",
  "cancelled",
]);

export function isTerminalEditableResearchJobStatus(status?: ResearchJobStatus | string | null): boolean {
  return !!status && EDITABLE_TERMINAL_RESEARCH_JOB_STATUSES.has(status as ResearchJobStatus);
}

export interface ResearchExecutionParameters {
  max_search_results: number | null;
  max_perspective_count: number | null;
  source_mode?: ResearchSourceMode | null;
}

export interface ResearchParameters {
  max_search_results?: number;
  max_perspective_count?: number;
  max_conv_turns?: number;
  [key: string]: unknown;
}

export interface ResearchJobCreate {
  project_id: string; // Required UUID
  topic: string; // 1-100,000 characters
  source_mode?: ResearchSourceMode;
  engine_type?: ResearchEngineType;
  idempotency_key?: string | null; // max 255 chars
  parameters?: Record<string, unknown>;
}

export interface EvidenceDiagnostics {
  is_zero_evidence?: boolean;
  evidence_status?: string;
  passages_count?: number;
  claims_count?: number;
  project_document_count?: number | null;
  project_indexed_document_count?: number | null;
  mock_mode_enabled?: boolean;
  is_offline?: boolean;
  local_retrieval_mode?: string | null;
  rejected_low_relevance_count?: number;
  min_relevance_threshold?: number | null;
  mock_mode_notice?: string | null;
  reasons?: string[];
  remediation?: string[];
  source_mode?: ResearchSourceMode | string | null;
  source_availability?: {
    knowledge_base?: string | null;
    internet?: string | null;
    local_passages?: number;
    web_passages?: number;
  } | null;
}

export interface ResearchJobResponse {
  id: string;
  project_id: string;
  workspace_id: string;
  topic: string;
  engine_type: ResearchEngineType;
  status: ResearchJobStatus;
  idempotency_key: string;
  created_at: string;
  updated_at: string;
  polished_article: string | null;
  draft_article: string | null;
  error_message: string | null;
  execution_time_seconds: number | null;
  evidence_status?: string | null;
  evidence_diagnostics?: EvidenceDiagnostics | null;
  deprecation_warning?: string | null;
  resume_eligible?: boolean | null;
  resume_unavailable_reason?: string | null;
  resume_checkpoint_stage?: string | null;
  resume_checkpoint_created_at?: string | null;
  execution_parameters?: ResearchExecutionParameters | null;
}

export type ResearchEngineFamily = "native" | "storm" | "costorm";
export type ResearchSortOrder = "newest" | "oldest";

export interface ResearchListingRequest {
  search?: string;
  project_id?: string;
  status?: ResearchJobStatus;
  engine_family?: ResearchEngineFamily;
  sort: ResearchSortOrder;
  skip: number;
  limit: number;
}

export interface ResearchListingItem {
  id: string;
  workspace_id: string;
  project_id: string;
  project_name: string | null;
  project_available: boolean;
  topic_label: string;
  status: ResearchJobStatus | string;
  engine_type: string;
  engine_family: ResearchEngineFamily | "other";
  created_at: string;
  updated_at: string;
  completed_at: string | null;
  execution_time_seconds: number | null;
  report_available: boolean;
  has_polished_report: boolean;
  has_draft_report: boolean;
}

export interface ResearchListingResponse {
  items: ResearchListingItem[];
  total: number;
  skip: number;
  limit: number;
  has_more: boolean;
  summary: {
    inquiries: number;
    completed: number;
    active: number;
    failed_or_cancelled: number;
  };
}

export interface ResearchResumeResponse {
  job_id: string;
  workspace_id: string;
  status: ResearchJobStatus;
  accepted: boolean;
  checkpoint_stage: string;
  checkpoint_created_at: string;
  idempotent_replay: boolean;
}

export interface CitationResponse {
  id: string;
  research_job_id: string;
  workspace_id: string;
  citation_index: number;
  source_type?: "web" | "local_document" | string;
  title: string;
  url: string | null;
  document_id?: string | null;
  chunk_id?: string | null;
  page?: number | null;
  snippet: string;
  verification_status: string;
  match_similarity?: number | null;
  created_at: string;
  updated_at: string;
}

/**
 * Backend Redis Streams Event Types emitted during research lifecycle.
 */
export const EVENT_TYPES = {
  JOB_QUEUED: "job.queued",
  JOB_STARTED: "job.started",
  STAGE_STARTED: "research.stage.started",
  STAGE_PROGRESS: "research.stage.progress",
  STAGE_COMPLETED: "research.stage.completed",
  SOURCE_DISCOVERED: "research.source.discovered",
  ARTICLE_GENERATED: "research.article.generated",
  JOB_COMPLETED: "job.completed",
  JOB_FAILED: "job.failed",
  JOB_CANCELLED: "job.cancelled",
  HISTORY_EXPIRED: "error.history_expired",
} as const;

export type EventTypeString = typeof EVENT_TYPES[keyof typeof EVENT_TYPES] | string;

/**
 * Canonical Event Envelope published by backend EventStreamService.
 */
export interface EventEnvelope {
  event_id: string;
  event_type: EventTypeString;
  schema_version: string;
  job_id: string;
  workspace_id: string;
  sequence: number;
  timestamp: string;
  payload: Record<string, unknown>;
}

/**
 * Client-side normalized timeline event for rendering.
 */
export interface ParsedTimelineEvent {
  streamId: string;
  sequence: number;
  eventType: string;
  timestamp: string;
  title: string;
  details?: string;
  stage?: string;
  sourceUrl?: string;
  sourceTitle?: string;
  rawPayload: Record<string, unknown>;
}

export type ConnectionStatusType =
  | "connecting"
  | "connected"
  | "reconnecting"
  | "disconnected"
  | "auth_required"
  | "forbidden"
  | "unavailable"
  | "expired"
  | "terminal";
