"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { documentsApi, documentKeys } from "@/lib/api/documents";
import { ApiError } from "@/types/api";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { Spinner } from "@/components/ui/Spinner";
import { DocumentUploadDialog } from "@/components/documents/DocumentUploadDialog";
import { ConfirmationDialog } from "@/components/ui/ConfirmationDialog";
import { workspaceKeys } from "@/lib/query-client";
import { FolderMinus } from "lucide-react";
import type { DocumentResponse } from "@/lib/api/documents";

function safeMutationError(error: unknown, fallback: string): string {
  if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
    return "You do not have permission to change documents in this project.";
  }
  return fallback;
}

interface ProjectDocumentManagerProps {
  workspaceId: string;
  projectId: string;
  projectName: string;
}

export function ProjectDocumentManager({ workspaceId, projectId, projectName }: ProjectDocumentManagerProps) {
  const queryClient = useQueryClient();
  const [search, setSearch] = useState("");
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [addDocumentsOpen, setAddDocumentsOpen] = useState(false);
  const [uploadDialogOpen, setUploadDialogOpen] = useState(false);
  const [addMode, setAddMode] = useState<"choices" | "existing">("choices");
  const [detachTarget, setDetachTarget] = useState<{
    workspaceId: string;
    projectId: string;
    document: DocumentResponse;
  } | null>(null);
  const [detachError, setDetachError] = useState<string | null>(null);
  const documentMutationInFlightRef = useRef(false);
  const addButtonRef = useRef<HTMLButtonElement>(null);
  const addDialogRef = useRef<HTMLDivElement>(null);
  const detachDialogRef = useRef<HTMLDivElement>(null);
  const detachCancelRef = useRef<HTMLButtonElement>(null);
  const detachTriggerRef = useRef<HTMLButtonElement | null>(null);
  const restoreToRemainingControlRef = useRef(false);
  const mutationPendingRef = useRef(false);
  const uploadProject = useMemo(() => ({ id: projectId, name: projectName }), [projectId, projectName]);
  const closeUploadDialog = useCallback(() => {
    setUploadDialogOpen(false);
    window.requestAnimationFrame(() => addButtonRef.current?.focus());
  }, []);

  const projectQuery = useInfiniteQuery({
    queryKey: documentKeys.project(workspaceId, projectId),
    queryFn: ({ pageParam }) => documentsApi.listProjectDocuments(workspaceId, projectId, { limit: 100, skip: pageParam }),
    enabled: Boolean(workspaceId && projectId),
    initialPageParam: 0,
    getNextPageParam: (lastPage, pages) => {
      const loaded = pages.reduce((count, page) => count + page.items.length, 0);
      return loaded < lastPage.total ? loaded : undefined;
    },
  });
  const workspaceQuery = useInfiniteQuery({
    queryKey: [...documentKeys.all(workspaceId), "reuse-candidates"],
    queryFn: ({ pageParam }) => documentsApi.listDocuments(workspaceId, { limit: 100, skip: pageParam }),
    enabled: Boolean(workspaceId),
    initialPageParam: 0,
    getNextPageParam: (lastPage, pages) => {
      const loaded = pages.reduce((count, page) => count + page.items.length, 0);
      return loaded < lastPage.total ? loaded : undefined;
    },
  });

  const attached = useMemo(
    () => projectQuery.data?.pages.flatMap((page) => page.items) ?? [],
    [projectQuery.data]
  );
  const attachedTotal = projectQuery.data?.pages[0]?.total ?? attached.length;
  const workspaceDocuments = useMemo(
    () => workspaceQuery.data?.pages.flatMap((page) => page.items) ?? [],
    [workspaceQuery.data]
  );
  const attachedIds = useMemo(() => new Set([
    ...attached.map((doc) => doc.id),
    ...workspaceDocuments
      .filter((doc) => (doc.associated_project_ids ?? [doc.project_id]).includes(projectId))
      .map((doc) => doc.id),
  ]), [attached, workspaceDocuments, projectId]);
  const candidates = useMemo(() => {
    const term = search.trim().toLowerCase();
    return workspaceDocuments.filter((doc) =>
      !attachedIds.has(doc.id) && (!term || `${doc.title} ${doc.original_filename}`.toLowerCase().includes(term))
    );
  }, [workspaceDocuments, attachedIds, search]);

  const attachMutation = useMutation({
    mutationFn: (variables: { workspaceId: string; projectId: string; documentIds: string[] }) =>
      documentsApi.attachDocuments(variables.workspaceId, variables.projectId, variables.documentIds),
    onSuccess: async (result, variables) => {
      if (variables.workspaceId === workspaceId && variables.projectId === projectId) {
        setSelectedIds([]);
        setError(null);
        setNotice(result.already_attached_document_ids.length
          ? `${result.attached_document_ids.length} document${result.attached_document_ids.length === 1 ? "" : "s"} attached; ${result.already_attached_document_ids.length} already belonged to this project.`
          : `${result.attached_document_ids.length} document${result.attached_document_ids.length === 1 ? "" : "s"} attached to this project.`);
        setAddDocumentsOpen(false);
        setAddMode("choices");
      }
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: documentKeys.all(variables.workspaceId) }),
        queryClient.invalidateQueries({ queryKey: workspaceKeys.telemetryDocs(variables.workspaceId) }),
      ]);
    },
    onError: (cause, variables) => {
      if (variables.workspaceId === workspaceId && variables.projectId === projectId) {
        setError(safeMutationError(cause, "Could not add documents to this project. Refresh the lists before trying again."));
      }
    },
    onSettled: () => { documentMutationInFlightRef.current = false; },
  });
  const detachMutation = useMutation({
    mutationFn: (variables: { workspaceId: string; projectId: string; documentId: string }) =>
      documentsApi.detachDocument(variables.workspaceId, variables.projectId, variables.documentId),
    onSuccess: async (_data, variables) => {
      if (variables.workspaceId === workspaceId && variables.projectId === projectId) {
        setError(null);
        setNotice("Document detached from this project. It remains in the workspace library.");
        setDetachError(null);
        restoreToRemainingControlRef.current = true;
        setDetachTarget(null);
      }
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: documentKeys.all(variables.workspaceId) }),
        queryClient.invalidateQueries({ queryKey: workspaceKeys.telemetryDocs(variables.workspaceId) }),
      ]);
    },
    onError: (cause, variables) => {
      if (variables.workspaceId === workspaceId && variables.projectId === projectId) {
        const message = safeMutationError(cause, "Could not remove the project association. Refresh the lists before trying again.");
        setError(message);
        if (detachTarget?.workspaceId === variables.workspaceId && detachTarget.projectId === variables.projectId && detachTarget.document.id === variables.documentId) {
          setDetachError(message);
        }
      }
    },
    onSettled: () => { documentMutationInFlightRef.current = false; },
  });
  const isDocumentMutationPending = attachMutation.isPending || detachMutation.isPending;
  mutationPendingRef.current = isDocumentMutationPending;

  useEffect(() => {
    if (!detachTarget) return;
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    detachCancelRef.current?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        if (!mutationPendingRef.current) setDetachTarget(null);
        return;
      }
      if (event.key !== "Tab" || !detachDialogRef.current) return;
      const controls = Array.from(detachDialogRef.current.querySelectorAll<HTMLElement>(
        'button:not([disabled]), [tabindex="0"]'
      ));
      if (!controls.length) {
        event.preventDefault();
        detachDialogRef.current.focus();
        return;
      }
      if (event.shiftKey && document.activeElement === controls[0]) {
        event.preventDefault(); controls.at(-1)?.focus();
      } else if (!event.shiftKey && document.activeElement === controls.at(-1)) {
        event.preventDefault(); controls[0].focus();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.body.style.overflow = previousOverflow;
      const preferRemainingControl = restoreToRemainingControlRef.current;
      restoreToRemainingControlRef.current = false;
      window.requestAnimationFrame(() => {
        if (!preferRemainingControl && detachTriggerRef.current?.isConnected) detachTriggerRef.current.focus();
        else if (!preferRemainingControl && previousFocus?.isConnected && previousFocus !== document.body) previousFocus.focus();
        else {
          const remainingRemoveAction = document.querySelector<HTMLElement>("[data-project-document-remove]");
          if (remainingRemoveAction) remainingRemoveAction.focus();
          else addButtonRef.current?.focus();
        }
      });
    };
  }, [detachTarget]);

  useEffect(() => {
    if (!detachTarget) return;
    if (detachTarget.workspaceId !== workspaceId || detachTarget.projectId !== projectId) {
      setDetachTarget(null);
      setDetachError(null);
      return;
    }
    if (isDocumentMutationPending) return;
    if (!projectQuery.isFetching && !projectQuery.isError && !attached.some((document) => document.id === detachTarget.document.id)) {
      setDetachTarget(null);
      setDetachError(null);
      setError("The selected document is no longer associated with this project. Refresh the list before continuing.");
    }
  }, [attached, detachTarget, isDocumentMutationPending, projectId, projectQuery.isError, projectQuery.isFetching, workspaceId]);

  const openDetachConfirmation = (doc: DocumentResponse, trigger: HTMLButtonElement) => {
    if (documentMutationInFlightRef.current) return;
    setError(null);
    setDetachError(null);
    restoreToRemainingControlRef.current = false;
    detachTriggerRef.current = trigger;
    setDetachTarget({ workspaceId, projectId, document: doc });
  };

  const confirmDetach = () => {
    const target = detachTarget;
    if (!target || documentMutationInFlightRef.current || isDocumentMutationPending) return;
    if (
      target.workspaceId !== workspaceId ||
      target.projectId !== projectId ||
      !attached.some((document) => document.id === target.document.id)
    ) {
      setDetachTarget(null);
      setDetachError(null);
      setError("The selected document context changed. Refresh the project documents before trying again.");
      return;
    }
    documentMutationInFlightRef.current = true;
    setError(null);
    setDetachError(null);
    detachMutation.mutate({
      workspaceId: target.workspaceId,
      projectId: target.projectId,
      documentId: target.document.id,
    });
  };

  useEffect(() => {
    if (!addDocumentsOpen) return;
    addDialogRef.current?.querySelector<HTMLElement>("a,button,input")?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !mutationPendingRef.current) { setAddDocumentsOpen(false); setAddMode("choices"); }
      if (event.key !== "Tab" || !addDialogRef.current) return;
      const controls = Array.from(addDialogRef.current.querySelectorAll<HTMLElement>('a[href],button:not([disabled]),input:not([disabled])'));
      if (!controls.length) return;
      if (event.shiftKey && document.activeElement === controls[0]) { event.preventDefault(); controls.at(-1)?.focus(); }
      else if (!event.shiftKey && document.activeElement === controls.at(-1)) { event.preventDefault(); controls[0].focus(); }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => { document.removeEventListener("keydown", onKeyDown); addButtonRef.current?.focus(); };
  }, [addDocumentsOpen]);
  useEffect(() => {
    if (!addDocumentsOpen) return;
    addDialogRef.current?.querySelector<HTMLElement>(addMode === "existing" ? "input" : "a,button")?.focus();
  }, [addDocumentsOpen, addMode]);

  const toggleSelected = (documentId: string) => {
    if (selectedIds.includes(documentId)) {
      setSelectedIds(selectedIds.filter((id) => id !== documentId));
      return;
    }
    if (selectedIds.length >= 100) {
      setError("You can attach up to 100 documents in one request. Confirm this selection before adding more.");
      return;
    }
    setError(null);
    setSelectedIds([...selectedIds, documentId]);
  };

  return (
    <section className="space-y-4" aria-labelledby="project-documents-heading">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div><h2 id="project-documents-heading" className="text-base font-semibold axiom-text-primary">Project Documents</h2>
          <p className="mt-1 text-sm axiom-text-muted">Documents associated with {projectName}. Association does not guarantee research eligibility; backend indexing and corpus rules remain authoritative.</p></div>
        <Button ref={addButtonRef} type="button" variant="neutralPrimary" onClick={() => { setAddMode("choices"); setAddDocumentsOpen(true); }}>Add Documents</Button>
      </div>
      {error && <Alert variant="danger" title="Document update failed">{error}</Alert>}
      {notice && <p role="status" className="text-xs axiom-text-success">{notice}</p>}

      <div className="space-y-2">
        <h3 className="text-sm font-medium axiom-text-primary">Associated with this project ({attachedTotal})</h3>
        {projectQuery.isLoading ? <div className="flex justify-center p-4"><Spinner size="sm" /></div> :
          projectQuery.isError ? <Alert variant="danger" title="Could not load project documents">
            <div className="flex flex-wrap items-center justify-between gap-2"><span>Check your connection and project access, then retry.</span>
              <Button type="button" variant="outline" size="sm" onClick={() => projectQuery.refetch()} disabled={projectQuery.isFetching}>Retry</Button>
            </div>
          </Alert> :
          attached.length === 0 ? <p className="text-xs axiom-text-muted">No documents are associated with this project yet.</p> :
          <ul className="divide-y axiom-divide rounded-lg border axiom-border-soft">
            {attached.map((doc) => <li key={doc.id} className="flex flex-wrap items-center justify-between gap-3 p-3">
              <div className="min-w-0">
                <p className="truncate text-sm axiom-text-primary">{doc.title || doc.original_filename}</p>
                <p className="text-xs axiom-text-muted">{doc.original_filename} · Indexing: {doc.parsing_status}</p>
              </div>
              <Button ref={(element) => { if (detachTarget?.document.id === doc.id) detachTriggerRef.current = element; }}
                data-project-document-remove type="button" variant="outline" size="sm" disabled={isDocumentMutationPending}
                onClick={(event) => openDetachConfirmation(doc, event.currentTarget)} className="text-xs">
                Remove from project
              </Button>
            </li>)}
          </ul>}
        {projectQuery.hasNextPage && <Button type="button" variant="neutralSecondary" size="sm" disabled={projectQuery.isFetchingNextPage}
          isLoading={projectQuery.isFetchingNextPage} onClick={() => projectQuery.fetchNextPage()} className="text-xs">
          Load more project documents
        </Button>}
      </div>

      {addDocumentsOpen && <div className="fixed inset-0 z-[70] flex items-center justify-center axiom-overlay p-4" onMouseDown={(event) => { if (event.target === event.currentTarget && !isDocumentMutationPending) setAddDocumentsOpen(false); }}>
        <div ref={addDialogRef} role="dialog" aria-modal="true" aria-labelledby="add-documents-title" className="max-h-[90vh] w-full max-w-2xl overflow-y-auto rounded-xl border axiom-border axiom-bg-elevated p-5 shadow-2xl sm:p-6">
          <h3 id="add-documents-title" className="text-lg font-semibold axiom-text-primary">Add Documents</h3>
          <p className="mt-1 text-sm axiom-text-muted">Add research sources to this project.</p>
          {addMode === "choices" ? <div className="mt-5 grid gap-3 sm:grid-cols-2">
            <Button type="button" variant="neutralSecondary" className="h-auto min-h-24 whitespace-normal p-4 text-left" onClick={() => { setAddDocumentsOpen(false); setUploadDialogOpen(true); }}><span><span className="block font-medium">Upload new documents</span><span className="mt-1 block text-sm opacity-80">Upload to the workspace and associate the new document with {projectName}.</span></span></Button>
            <Button type="button" variant="neutralSecondary" className="h-auto min-h-24 whitespace-normal p-4 text-left" onClick={() => setAddMode("existing")}><span><span className="block font-medium">Use existing documents</span><span className="mt-1 block text-sm opacity-80">Choose workspace documents without uploading them again.</span></span></Button>
          </div> : <div className="mt-5 space-y-3">
            <div className="flex items-center justify-between gap-2"><h4 className="font-medium axiom-text-primary">Existing workspace documents</h4><Button type="button" variant="ghost" size="sm" onClick={() => setAddMode("choices")}>Back</Button></div>
        <input aria-label="Search workspace documents" value={search} onChange={(event) => setSearch(event.target.value)}
          placeholder="Search by title or filename" className="h-10 w-full rounded-md border axiom-border axiom-bg-secondary px-3 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus" />
        {workspaceQuery.isLoading ? <div className="flex justify-center p-4"><Spinner size="sm" /></div> :
          workspaceQuery.isError ? <Alert variant="danger" title="Could not load workspace documents">
            <div className="flex flex-wrap items-center justify-between gap-2"><span>Check your connection and workspace access, then retry.</span>
              <Button type="button" variant="outline" size="sm" onClick={() => workspaceQuery.refetch()} disabled={workspaceQuery.isFetching}>Retry</Button>
            </div>
          </Alert> :
          candidates.length === 0 ? <p className="text-xs axiom-text-muted">{search
            ? workspaceQuery.hasNextPage ? "No matches in loaded documents. Load more to search the rest of the workspace." : "No matching unattached documents."
            : workspaceQuery.hasNextPage ? "No unattached documents in the loaded pages. Load more to review the rest of the workspace." : "No other workspace documents are available."}</p> :
          <div className="max-h-72 space-y-1 overflow-y-auto rounded-lg border axiom-border-soft p-2">
            {candidates.map((doc) => <label key={doc.id} className="flex cursor-pointer items-start gap-3 rounded-md p-2 hover:axiom-bg-hover">
              <input type="checkbox" checked={selectedIds.includes(doc.id)} onChange={() => toggleSelected(doc.id)} disabled={isDocumentMutationPending || (!selectedIds.includes(doc.id) && selectedIds.length >= 100)}
                className="mt-1 accent-axiom-500" />
              <span className="min-w-0 flex-1">
                <span className="block truncate text-sm axiom-text-primary">{doc.title || doc.original_filename}</span>
                <span className="block truncate text-xs axiom-text-muted">{doc.original_filename} · Indexing: {doc.parsing_status}</span>
              </span>
            </label>)}
          </div>}
        {workspaceQuery.hasNextPage && <Button type="button" variant="neutralSecondary" size="sm" disabled={workspaceQuery.isFetchingNextPage}
          isLoading={workspaceQuery.isFetchingNextPage} onClick={() => workspaceQuery.fetchNextPage()} className="text-xs">
          Load more workspace documents
        </Button>}
        {workspaceDocuments.length > 0 && (
          <p className="text-[11px] axiom-text-muted" aria-live="polite">
            Showing {workspaceDocuments.length} of {workspaceQuery.data?.pages[0]?.total ?? workspaceDocuments.length} workspace documents. {workspaceQuery.hasNextPage ? "Search includes loaded pages; load more to search further." : "Search covers the full workspace library."}
          </p>
        )}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs axiom-text-muted" aria-live="polite">{selectedIds.length} selected</span>
            <Button type="button" variant="neutralSecondary" size="sm" disabled={!selectedIds.length || isDocumentMutationPending}
              onClick={() => setSelectedIds([])}>
              Clear selection
            </Button>
            <Button type="button" variant="neutralPrimary" size="sm" disabled={!selectedIds.length || isDocumentMutationPending || selectedIds.length > 100}
            isLoading={attachMutation.isPending} onClick={() => {
              if (documentMutationInFlightRef.current) return;
              documentMutationInFlightRef.current = true;
              setError(null);
              attachMutation.mutate({ workspaceId, projectId, documentIds: selectedIds });
            }}
            >
              Attach selected
            </Button>
            <Button type="button" variant="neutralSecondary" disabled={isDocumentMutationPending} onClick={() => setAddDocumentsOpen(false)}>Close</Button>
          </div>
        </div>
          </div>}
          {addMode === "choices" && <div className="mt-5 flex justify-end"><Button type="button" variant="neutralSecondary" onClick={() => setAddDocumentsOpen(false)}>Cancel</Button></div>}
        </div>
      </div>}
      <DocumentUploadDialog
        key={`${workspaceId}-${projectId}-upload`}
        workspaceId={workspaceId}
        open={uploadDialogOpen}
        onClose={closeUploadDialog}
        fixedProject={uploadProject}
        onUploadsSettled={(accepted, failedCount) => {
          if (!accepted.length) return;
          setNotice(`${accepted.length} upload${accepted.length === 1 ? " was" : "s were"} accepted for ${projectName}${failedCount ? `; ${failedCount} file${failedCount === 1 ? " was" : "s were"} not accepted` : ""}. Indexing is still in progress where reported.`);
        }}
      />
      {detachTarget && <div
        className="fixed inset-0 z-[80] flex items-center justify-center axiom-overlay p-4"
        onMouseDown={(event) => { if (event.target === event.currentTarget && !isDocumentMutationPending) setDetachTarget(null); }}
      >
        <ConfirmationDialog
          embedded
          embeddedRole="alertdialog"
          title="Remove from project?"
          description="Are you sure you want to remove this document from the current project?"
          confirmLabel="Remove from project"
          pendingLabel="Removing…"
          pending={isDocumentMutationPending}
          error={detachError}
          errorTitle="Could not remove from project"
          icon={<FolderMinus className="h-4 w-4" />}
          resource={<><p className="font-medium axiom-text-primary">Selected document</p>{detachTarget.document.title && <p className="mt-1 break-words axiom-text-primary">Title: {detachTarget.document.title}</p>}{detachTarget.document.original_filename && <p className="mt-1 break-all text-xs axiom-text-muted">Filename: {detachTarget.document.original_filename}</p>}</>}
          warning="This document will remain in your workspace Knowledge Base. Its other project associations will not be affected."
          onCancel={() => setDetachTarget(null)}
          onConfirm={confirmDetach}
          panelRef={detachDialogRef}
          cancelRef={detachCancelRef}
        />
      </div>}
    </section>
  );
}
