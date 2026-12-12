/**
 * Research Artifact Types matching backend models and router listing schema.
 */

export interface ResearchArtifact {
  id: string;
  research_job_id: string;
  workspace_id: string;
  artifact_type: string;
  file_name: string;
  s3_key?: string;
  content_type: string;
  file_size_bytes: number | null;
  created_at: string | null;
}
