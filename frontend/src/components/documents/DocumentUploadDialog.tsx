"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { FileUp, Loader2, X } from "lucide-react";
import { documentsApi, documentKeys, type DocumentResponse } from "@/lib/api/documents";
import { projectsApi } from "@/lib/api/projects";
import { workspaceKeys } from "@/lib/query-client";
import { useAuthStore } from "@/lib/auth-store";
import { ApiError } from "@/types/api";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { Spinner } from "@/components/ui/Spinner";

const ACCEPTED_EXTENSIONS = [".pdf", ".docx", ".txt", ".md"];
const MAX_FILE_SIZE_BYTES = 20 * 1024 * 1024;

type UploadState = "selected" | "invalid" | "waiting" | "uploading" | "accepted" | "failed" | "not-submitted";
interface UploadItem {
  key: string;
  file: File;
  title: string;
  state: UploadState;
  message?: string;
  document?: DocumentResponse;
  uncertain?: boolean;
}

interface DocumentUploadDialogProps {
  workspaceId: string;
  open: boolean;
  onClose: () => void;
  fixedProject?: { id: string; name: string };
  initialProjectId?: string;
  onUploadsSettled?: (accepted: DocumentResponse[], failedCount: number) => void;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function validateFile(file: File): string | undefined {
  const extension = `.${file.name.split(".").pop()?.toLowerCase() ?? ""}`;
  if (!ACCEPTED_EXTENSIONS.includes(extension)) {
    return `Unsupported format. Use ${ACCEPTED_EXTENSIONS.join(", ")}.`;
  }
  if (file.size === 0) return "This file is empty.";
  if (file.size > MAX_FILE_SIZE_BYTES) return "This file exceeds the 20 MiB client-side limit. The server remains authoritative.";
  return undefined;
}

function safeUploadError(error: unknown): { message: string; uncertain: boolean; stopQueue: boolean } {
  if (error instanceof ApiError) {
    if (error.status === 401 || error.status === 403) {
      return { message: "Workspace access was not accepted. Remaining files were not submitted.", uncertain: false, stopQueue: true };
    }
    if (error.status === 0 || error.status === 408 || error.status >= 500) {
      return { message: "The server did not confirm acceptance. Refresh the document list before attempting this file again.", uncertain: true, stopQueue: false };
    }
    if (error.status === 413) return { message: "The server rejected this file because it exceeds the upload limit.", uncertain: false, stopQueue: false };
  }
  return { message: "The server rejected this file. Check its format and size, then refresh the library before retrying.", uncertain: false, stopQueue: false };
}

export function DocumentUploadDialog({
  workspaceId,
  open,
  onClose,
  fixedProject,
  initialProjectId,
  onUploadsSettled,
}: DocumentUploadDialogProps) {
  const queryClient = useQueryClient();
  const authenticatedUserId = useAuthStore((state) => state.user?.id ?? null);
  const projectsQuery = useQuery({
    queryKey: workspaceKeys.projects(workspaceId),
    queryFn: () => projectsApi.listProjects(workspaceId),
    enabled: open && Boolean(workspaceId) && !fixedProject,
  });
  const projects = projectsQuery.data ?? [];
  const availableProject = useMemo(
    () => projects.find((project) => project.id === initialProjectId)?.id ?? "",
    [projects, initialProjectId]
  );
  const [projectId, setProjectId] = useState(fixedProject?.id ?? availableProject);
  const [items, setItems] = useState<UploadItem[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [batchMessage, setBatchMessage] = useState<string | null>(null);
  const [batchError, setBatchError] = useState<string | null>(null);
  const [dragActive, setDragActive] = useState(false);
  const dialogRef = useRef<HTMLDivElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const submitInFlightRef = useRef(false);
  const mountedRef = useRef(false);
  const contextRef = useRef({ workspaceId, projectId: fixedProject?.id ?? projectId, userId: authenticatedUserId });
  const previousScopeRef = useRef(`${workspaceId}:${authenticatedUserId ?? ""}:${fixedProject?.id ?? ""}`);
  contextRef.current = { workspaceId, projectId: fixedProject?.id ?? projectId, userId: authenticatedUserId };

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  useEffect(() => {
    if (fixedProject) setProjectId(fixedProject.id);
    else if (availableProject && !projectId) setProjectId(availableProject);
  }, [fixedProject, availableProject, projectId]);

  useEffect(() => {
    const nextScope = `${workspaceId}:${authenticatedUserId ?? ""}:${fixedProject?.id ?? ""}`;
    if (previousScopeRef.current !== nextScope) {
      previousScopeRef.current = nextScope;
      setItems([]);
      setBatchMessage(null);
      setBatchError(null);
      setProjectId(fixedProject?.id ?? "");
    }
  }, [workspaceId, authenticatedUserId, fixedProject?.id]);

  useEffect(() => {
    if (!open) return;
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    dialogRef.current?.querySelector<HTMLElement>("button, input, select")?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        if (!submitInFlightRef.current) onClose();
        return;
      }
      if (event.key !== "Tab" || !dialogRef.current) return;
      const controls = Array.from(dialogRef.current.querySelectorAll<HTMLElement>(
        'button:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex="0"]'
      ));
      if (!controls.length) return;
      if (event.shiftKey && document.activeElement === controls[0]) {
        event.preventDefault(); controls.at(-1)?.focus();
      } else if (!event.shiftKey && document.activeElement === controls.at(-1)) {
        event.preventDefault(); controls[0].focus();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      previousFocus?.focus();
    };
  }, [open, onClose]);

  if (!open) return null;

  const selectedProjectId = fixedProject?.id ?? projectId;
  const projectIsValid = fixedProject
    ? fixedProject.id === selectedProjectId
    : projects.some((project) => project.id === selectedProjectId);
  const addFiles = (fileList: FileList | File[]) => {
    setBatchError(null);
    setBatchMessage(null);
    const incoming = Array.from(fileList);
    setItems((current) => {
      const seen = new Set(current.map((item) => `${item.file.name}:${item.file.size}:${item.file.lastModified}`));
      const additions = incoming.filter((file) => {
        const key = `${file.name}:${file.size}:${file.lastModified}`;
        if (seen.has(key)) return false;
        seen.add(key);
        return true;
      }).map((file) => {
        const message = validateFile(file);
        const identity = `${file.name}:${file.size}:${file.lastModified}`;
        return {
          key: identity,
          file,
          title: file.name.substring(0, file.name.lastIndexOf(".")) || file.name,
          state: message ? "invalid" as const : "selected" as const,
          message,
        };
      });
      return [...current, ...additions];
    });
  };

  const submit = async () => {
    if (submitInFlightRef.current) return;
    setBatchError(null);
    setBatchMessage(null);
    if (!selectedProjectId || !projectIsValid) {
      setBatchError("Choose a valid active project in this workspace before uploading.");
      return;
    }
    const valid = items.filter((item) => item.state === "selected" || (item.state === "failed" && !item.uncertain));
    if (!valid.length) {
      setBatchError(items.length ? "There are no valid files ready to upload." : "Select at least one document.");
      return;
    }

    submitInFlightRef.current = true;
    setSubmitting(true);
    const target = { workspaceId, projectId: selectedProjectId, userId: authenticatedUserId };
    const accepted: DocumentResponse[] = [];
    let failedCount = 0;
    let stopQueue = false;
    const processedKeys = new Set<string>();
    const pendingKeys = new Set(valid.map((item) => item.key));
    setItems((current) => current.map((item) => pendingKeys.has(item.key) ? { ...item, state: "waiting", message: undefined } : item));

    for (const queued of valid) {
      if (!mountedRef.current) break;
      if (contextRef.current.workspaceId !== target.workspaceId || contextRef.current.projectId !== target.projectId || contextRef.current.userId !== target.userId) {
        stopQueue = true;
        break;
      }
      if (stopQueue) break;
      setItems((current) => current.map((item) => item.key === queued.key ? { ...item, state: "uploading", message: undefined } : item));
      try {
        const response = await documentsApi.uploadDocument(target.workspaceId, {
          projectId: target.projectId,
          file: queued.file,
          title: queued.title.trim() || undefined,
        });
        processedKeys.add(queued.key);
        accepted.push(response);
        const sameContext = contextRef.current.workspaceId === target.workspaceId && contextRef.current.projectId === target.projectId && contextRef.current.userId === target.userId;
        if (mountedRef.current && sameContext) setItems((current) => current.map((item) => item.key === queued.key
          ? { ...item, state: "accepted", document: response, message: `Upload accepted · indexing: ${response.parsing_status}` }
          : item));
      } catch (error) {
        processedKeys.add(queued.key);
        failedCount += 1;
        const failure = safeUploadError(error);
        const sameContext = contextRef.current.workspaceId === target.workspaceId && contextRef.current.projectId === target.projectId && contextRef.current.userId === target.userId;
        if (mountedRef.current && sameContext) setItems((current) => current.map((item) => item.key === queued.key
          ? { ...item, state: "failed", message: failure.message, uncertain: failure.uncertain }
          : item));
        if (failure.stopQueue) {
          stopQueue = true;
          break;
        }
      }
    }

    const sameContext = contextRef.current.workspaceId === target.workspaceId && contextRef.current.projectId === target.projectId && contextRef.current.userId === target.userId;
    if (stopQueue && mountedRef.current && sameContext) {
      setItems((current) => current.map((item) => item.state === "waiting"
        ? { ...item, state: "not-submitted", message: "Not submitted because workspace authorization or context changed." }
        : item));
    }
    if (accepted.length && sameContext) {
      await Promise.allSettled([
        queryClient.invalidateQueries({ queryKey: documentKeys.all(target.workspaceId) }),
        queryClient.invalidateQueries({ queryKey: workspaceKeys.telemetryDocs(target.workspaceId) }),
        queryClient.invalidateQueries({ queryKey: documentKeys.project(target.workspaceId, target.projectId) }),
      ]);
    }
    const notSubmittedCount = valid.filter((item) => !processedKeys.has(item.key)).length;
    const failed = failedCount + items.filter((item) => item.state === "invalid").length + notSubmittedCount;
    if (mountedRef.current && sameContext) {
      setBatchMessage(`${accepted.length} upload${accepted.length === 1 ? "" : "s"} accepted; ${failed} file${failed === 1 ? "" : "s"} not accepted. Accepted files may still be indexing.`);
      onUploadsSettled?.(accepted, failed);
    }
    if (mountedRef.current) setSubmitting(false);
    submitInFlightRef.current = false;
  };

  return (
    <div className="fixed inset-0 z-[80] flex items-center justify-center axiom-overlay p-3 sm:p-5" onMouseDown={(event) => {
      if (event.target === event.currentTarget && !submitInFlightRef.current) onClose();
    }}>
      <div ref={dialogRef} role="dialog" aria-modal="true" aria-labelledby="document-upload-title" aria-describedby="document-upload-description" className="max-h-[92vh] w-full max-w-2xl overflow-y-auto rounded-xl border axiom-border axiom-bg-elevated p-4 shadow-xl sm:p-6">
        <div className="flex items-start justify-between gap-3">
          <div>
            <h2 id="document-upload-title" className="text-lg font-semibold axiom-text-primary">Upload Documents</h2>
            <p id="document-upload-description" className="mt-1 text-sm axiom-text-muted">
              Upload PDF, DOCX, TXT or MD files. The existing client-side limit is 20 MiB per file; server validation remains authoritative.
            </p>
          </div>
          <Button type="button" variant="ghost" size="sm" aria-label="Close upload dialog" disabled={submitting} onClick={onClose}><X className="h-4 w-4" /></Button>
        </div>

        <div className="mt-5 space-y-4">
          <div>
            {fixedProject ? <div><p className="mb-1 text-sm font-medium axiom-text-primary">Target project</p><p className="rounded-md border axiom-border-soft axiom-bg-secondary px-3 py-2 text-sm axiom-text-primary">{fixedProject.name}</p></div> : <>
              <label htmlFor="document-upload-project" className="mb-1 block text-sm font-medium axiom-text-primary">Target project</label>
              {projectsQuery.isLoading ? <div className="flex items-center gap-2 text-sm axiom-text-muted"><Spinner size="sm" />Loading active projects…</div> :
              projectsQuery.isError ? <Alert variant="danger" title="Projects could not be loaded"><Button type="button" variant="outline" size="sm" onClick={() => projectsQuery.refetch()}>Retry</Button></Alert> :
              projects.length === 0 ? <p className="rounded-md border axiom-border-soft p-3 text-sm axiom-text-muted">Create an active project before uploading a document.</p> :
              <select id="document-upload-project" value={selectedProjectId} disabled={submitting} onChange={(event) => setProjectId(event.target.value)} className="h-10 w-full rounded-md border axiom-border axiom-bg-secondary px-3 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus">
                <option value="">Select a project</option>
                {projects.map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}
              </select>}
            </>}
          </div>

          <div className={`rounded-lg border border-dashed axiom-border-soft axiom-bg-secondary p-4 sm:p-5 ${dragActive ? "axiom-border-interactive" : ""}`} onDragOver={(event) => { event.preventDefault(); if (!submitting) setDragActive(true); }} onDragLeave={(event) => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragActive(false); }} onDrop={(event) => { event.preventDefault(); setDragActive(false); if (!submitting) addFiles(event.dataTransfer.files); }}>
            <div className="flex flex-col items-start justify-between gap-3 sm:flex-row sm:items-center">
              <div className="flex items-start gap-3"><FileUp className="mt-0.5 h-5 w-5 shrink-0 axiom-text-muted" /><div><p className="text-sm font-medium axiom-text-primary">Choose or drop one or more documents</p><p className="mt-1 text-xs axiom-text-muted">Files are sent sequentially as separate upload requests.</p></div></div>
              <Button type="button" variant="neutralSecondary" disabled={submitting} onClick={() => fileInputRef.current?.click()}>Browse files</Button>
              <input ref={fileInputRef} className="sr-only" type="file" multiple accept=".pdf,.docx,.txt,.md" aria-label="Choose documents to upload" disabled={submitting} onChange={(event) => { if (event.currentTarget.files) addFiles(event.currentTarget.files); event.currentTarget.value = ""; }} />
            </div>
          </div>

          {batchError && <Alert variant="danger" title="Upload not started">{batchError}</Alert>}
          {batchMessage && <p role="status" aria-live="polite" className="rounded-md border axiom-border-soft axiom-bg-secondary p-3 text-sm axiom-text-primary">{batchMessage}</p>}
          {items.length > 0 && <ul aria-label="Selected document uploads" className="max-h-64 space-y-2 overflow-y-auto">
            {items.map((item) => <li key={item.key} className="flex flex-wrap items-center justify-between gap-3 rounded-md border axiom-border-soft p-3">
              <div className="min-w-0 flex-1"><p className="break-all text-sm font-medium axiom-text-primary">{item.file.name}</p><p className="text-xs axiom-text-muted">{formatBytes(item.file.size)} · {item.file.type || `.${item.file.name.split(".").pop()?.toLowerCase()}`}</p>
                <label className="mt-2 block text-xs axiom-text-muted">Document title<input type="text" aria-label={`Title for ${item.file.name}`} value={item.title} disabled={submitting || item.state === "accepted"} onChange={(event) => setItems((current) => current.map((candidate) => candidate.key === item.key ? { ...candidate, title: event.target.value } : candidate))} className="mt-1 h-9 w-full rounded-md border axiom-border axiom-bg-secondary px-2 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus" /></label>
                {item.message && <p className={`mt-1 text-xs ${item.state === "failed" || item.state === "invalid" ? "axiom-text-error" : "axiom-text-muted"}`} role={item.state === "failed" || item.state === "invalid" ? "alert" : undefined}>{item.message}</p>}
              </div>
              <div className="flex items-center gap-2 text-xs axiom-text-muted" aria-label={`Upload state: ${item.state}`}>
                {item.state === "uploading" && <><Loader2 className="h-4 w-4 animate-spin motion-reduce:animate-none" /><span>Uploading</span></>}
                {item.state === "selected" && "Selected"}{item.state === "invalid" && "Invalid"}{item.state === "waiting" && "Waiting"}
                {item.state === "accepted" && "Accepted · indexing"}{item.state === "failed" && "Failed"}{item.state === "not-submitted" && "Not submitted"}
              </div>
              {(item.state === "selected" || item.state === "invalid" || item.state === "failed" || item.state === "not-submitted") && <Button type="button" variant="ghost" size="sm" aria-label={`Remove ${item.file.name}`} disabled={submitting} onClick={() => setItems((current) => current.filter((candidate) => candidate.key !== item.key))}><X className="h-4 w-4" /></Button>}
            </li>)}
          </ul>}

          <div className="flex flex-wrap justify-end gap-2 border-t axiom-border-soft pt-4">
            <Button type="button" variant="neutralSecondary" disabled={submitting} onClick={onClose}>{submitting ? "Uploads in progress" : "Cancel"}</Button>
            <Button type="button" variant="neutralPrimary" disabled={submitting || !items.some((item) => item.state === "selected" || (item.state === "failed" && !item.uncertain)) || !projectIsValid || projectsQuery.isLoading || projectsQuery.isError} isLoading={submitting} onClick={submit}>
              {submitting ? "Uploading files…" : "Upload selected"}
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
}
