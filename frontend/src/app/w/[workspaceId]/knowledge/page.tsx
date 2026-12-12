"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { BookOpen, Database, Search, Upload, RefreshCw, AlertCircle, CheckCircle2, Clock, ChevronDown, ChevronRight, Info, X } from "lucide-react";
import { researchApi } from "@/lib/api/research";
import { formatTopicLabel } from "@/lib/research/topic-label";
import { projectsApi } from "@/lib/api/projects";
import { artifactsApi } from "@/lib/api/artifacts";
import { documentsApi, documentKeys, type DocumentResponse, type ParsingStatus } from "@/lib/api/documents";
import { workspaceKeys } from "@/lib/query-client";
import { deduplicateById, filterAndSortDocuments, isEligibleReport, nextResearchOffset, type DocumentSort } from "@/lib/documents/knowledge-library";
import { DocumentUploadDialog } from "@/components/documents/DocumentUploadDialog";
import { PdfExportButton } from "@/components/research/PdfExportButton";
import { ArtifactDownloadButton } from "@/components/research/ArtifactDownloadButton";
import { Button } from "@/components/ui/Button";
import { Card, CardContent } from "@/components/ui/Card";
import { Badge } from "@/components/ui/Badge";
import { Alert } from "@/components/ui/Alert";
import { Spinner } from "@/components/ui/Spinner";
import { ApiError } from "@/types/api";
import type { ResearchJobResponse } from "@/types/research";
import { Breadcrumbs } from "@/components/navigation/Breadcrumbs";
import { ConfirmationDialog } from "@/components/ui/ConfirmationDialog";

type LibraryTab = "documents" | "reports";
const REPORT_PAGE_SIZE = 100;

function formatBytes(bytes?: number | null): string {
  if (bytes === undefined || bytes === null || !Number.isFinite(bytes) || bytes < 0) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function formatDate(value?: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : new Intl.DateTimeFormat(undefined, { dateStyle: "medium" }).format(date);
}

function statusLabel(status: ParsingStatus): { label: string; variant: "success" | "warning" | "danger" | "default"; icon: React.ReactNode } {
  switch (status?.toLowerCase()) {
    case "completed": return { label: "Indexed", variant: "success", icon: <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" /> };
    case "processing": return { label: "Processing", variant: "warning", icon: <Spinner size="sm" className="h-3 w-3" /> };
    case "pending": return { label: "Pending", variant: "warning", icon: <Clock className="h-3.5 w-3.5" aria-hidden="true" /> };
    case "failed": return { label: "Failed", variant: "danger", icon: <AlertCircle className="h-3.5 w-3.5" aria-hidden="true" /> };
    default: return { label: status || "Unknown", variant: "default", icon: <Info className="h-3.5 w-3.5" aria-hidden="true" /> };
  }
}

function safeDeleteError(error: unknown, permanentDeleteEnabled: boolean): string {
  if (error instanceof ApiError) {
    if (error.status === 401 || error.status === 403) return "You do not have permission to delete documents in this workspace.";
    if (error.code === "PERMANENT_DELETION_DISABLED" || error.code === "PERMANENT_DELETION_UNAVAILABLE") return "Permanent document deletion is currently unavailable. The document was not deleted.";
    if (error.status === 409) return permanentDeleteEnabled
      ? "This document is processing or protected by retained research. It was not deleted."
      : "This document is processing, associated with a project, or protected by retained research. It was not deleted.";
    if (error.status === 0 || error.status >= 500) return "Deletion could not be confirmed. Refresh the library before trying again.";
  }
  return "The server rejected the deletion. The document remains in the library.";
}

export default function KnowledgeLibraryPage() {
  const params = useParams();
  const workspaceId = params.workspaceId as string;
  const queryClient = useQueryClient();
  const [activeTab, setActiveTab] = useState<LibraryTab>("documents");
  const [reportSearch, setReportSearch] = useState("");
  const [reportProjectFilter, setReportProjectFilter] = useState("all");
  const [reportSort, setReportSort] = useState<"created-desc" | "updated-desc" | "topic-asc">("created-desc");
  const [docSearch, setDocSearch] = useState("");
  const [projectFilter, setProjectFilter] = useState("all");
  const [fileTypeFilter, setFileTypeFilter] = useState("all");
  const [statusFilter, setStatusFilter] = useState("all");
  const [documentSort, setDocumentSort] = useState<DocumentSort>("created-desc");
  const [uploadOpen, setUploadOpen] = useState(false);
  const [initialUploadProjectId, setInitialUploadProjectId] = useState("");
  const [selectedDocumentId, setSelectedDocumentId] = useState<string | null>(null);
  const [selectedDocumentWorkspaceId, setSelectedDocumentWorkspaceId] = useState<string | null>(null);
  const [deleteConfirmOpen, setDeleteConfirmOpen] = useState(false);
  const [deletePending, setDeletePending] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [deleteUncertainDocumentKey, setDeleteUncertainDocumentKey] = useState<string | null>(null);
  const [deleteOutcomeNotice, setDeleteOutcomeNotice] = useState<string | null>(null);
  const [cleanupTrack, setCleanupTrack] = useState<{ workspaceId: string; documentId: string } | null>(null);
  const [uploadNotice, setUploadNotice] = useState<string | null>(null);
  const [artifactJobId, setArtifactJobId] = useState<string | null>(null);
  const tabRefs = useRef<Record<LibraryTab, HTMLButtonElement | null>>({ documents: null, reports: null });
  const deleteInFlightRef = useRef(false);
  const detailDialogRef = useRef<HTMLDivElement>(null);
  const deleteConfirmOpenRef = useRef(false);
  const deletePendingRef = useRef(false);
  const deleteCancelRef = useRef<HTMLButtonElement>(null);
  const deleteActionRef = useRef<HTMLButtonElement>(null);
  const selectedDocumentListTriggerRef = useRef<HTMLButtonElement>(null);
  const activeDocumentContextRef = useRef({ workspaceId, documentId: selectedDocumentId });
  activeDocumentContextRef.current = { workspaceId, documentId: selectedDocumentId };
  deleteConfirmOpenRef.current = deleteConfirmOpen;
  deletePendingRef.current = deletePending;

  useEffect(() => {
    const searchParams = new URLSearchParams(window.location.search);
    const requestedTab = searchParams.get("tab");
    if (requestedTab === "reports" || requestedTab === "artifacts" || requestedTab === "compiled-reports") setActiveTab("reports");
    else setActiveTab("documents");
    const requestedProject = searchParams.get("projectId");
    if (requestedProject) {
      setProjectFilter(requestedProject);
      setInitialUploadProjectId(requestedProject);
    }
    if (searchParams.get("openUpload") === "1") {
      setActiveTab("documents");
      setUploadOpen(true);
    }
  }, []);

  const projectsQuery = useQuery({
    queryKey: workspaceKeys.projects(workspaceId),
    queryFn: () => projectsApi.listProjects(workspaceId),
    enabled: Boolean(workspaceId),
  });
  const deletionPolicyQuery = useQuery({
    queryKey: documentKeys.deletionPolicy(workspaceId),
    queryFn: () => documentsApi.getDeletionPolicy(workspaceId),
    enabled: Boolean(workspaceId),
  });
  const deletionPolicyKnown = deletionPolicyQuery.isSuccess && !deletionPolicyQuery.isFetching && !deletionPolicyQuery.isError;
  const permanentDeleteEnabled = deletionPolicyKnown && deletionPolicyQuery.data?.permanent_delete_enabled === true;
  const projects = projectsQuery.data ?? [];
  const projectMap = useMemo(() => {
    const names = new Map<string, string>();
    projects.forEach((project) => names.set(project.id, project.name));
    return names;
  }, [projects]);

  const documentsQuery = useInfiniteQuery({
    queryKey: documentKeys.list(workspaceId, { project_id: projectFilter !== "all" ? projectFilter : undefined, limit: 100 }),
    queryFn: ({ pageParam }) => documentsApi.listDocuments(workspaceId, {
      project_id: projectFilter !== "all" ? projectFilter : undefined,
      limit: 100,
      skip: pageParam,
    }),
    initialPageParam: 0,
    getNextPageParam: (lastPage, pages) => {
      const loaded = pages.reduce((count, page) => count + page.items.length, 0);
      return loaded < lastPage.total ? loaded : undefined;
    },
    enabled: Boolean(workspaceId) && activeTab === "documents",
    refetchInterval: (query) => {
      if (activeTab !== "documents") return false;
      const pages = query.state.data?.pages;
      const pending = pages?.some((page) => page.items.some((document) => document.parsing_status === "pending" || document.parsing_status === "processing"));
      return pending ? 3000 : false;
    },
  });
  const loadedDocuments = useMemo(
    () => deduplicateById(documentsQuery.data?.pages.flatMap((page) => page.items) ?? []),
    [documentsQuery.data?.pages]
  );
  const documentTotal = documentsQuery.data?.pages[0]?.total;
  const filteredDocuments = useMemo(() => filterAndSortDocuments(loadedDocuments, {
    query: docSearch,
    projectMap,
    fileType: fileTypeFilter,
    status: statusFilter,
    sort: documentSort,
  }), [loadedDocuments, docSearch, projectMap, fileTypeFilter, statusFilter, documentSort]);
  const fileTypes = useMemo(() => Array.from(new Set(loadedDocuments.map((doc) => {
    const value = (doc.file_type || doc.original_filename.split(".").pop() || "").toLowerCase();
    return value.startsWith(".") ? value : `.${value}`;
  }).filter((value) => value !== "."))).sort(), [loadedDocuments]);
  const documentStatuses = useMemo(() => Array.from(new Set([
    "pending", "processing", "completed", "failed",
    ...loadedDocuments.map((document) => document.parsing_status),
  ].filter(Boolean))), [loadedDocuments]);

  const reportsQuery = useInfiniteQuery({
    queryKey: [...workspaceKeys.research(workspaceId), "knowledge-reports"],
    queryFn: ({ pageParam }) => researchApi.listJobs(workspaceId, { skip: pageParam, limit: REPORT_PAGE_SIZE }),
    initialPageParam: 0,
    getNextPageParam: (_lastPage, pages) => nextResearchOffset(pages, REPORT_PAGE_SIZE),
    enabled: Boolean(workspaceId) && activeTab === "reports",
  });
  const loadedJobs = useMemo(() => deduplicateById(reportsQuery.data?.pages.flatMap((page) => page) ?? []), [reportsQuery.data?.pages]);
  const eligibleReports = useMemo(() => loadedJobs.filter(isEligibleReport), [loadedJobs]);
  const filteredReports = useMemo(() => {
    const needle = reportSearch.trim().toLocaleLowerCase();
    const filtered = eligibleReports.filter((job) => {
      const projectName = projectMap.get(job.project_id) ?? "";
      return (reportProjectFilter === "all" || job.project_id === reportProjectFilter) &&
        (!needle || `${job.topic} ${projectName}`.toLocaleLowerCase().includes(needle));
    });
    return filtered.sort((a, b) => {
      if (reportSort === "topic-asc") return a.topic.localeCompare(b.topic);
      const key = reportSort === "created-desc" ? "created_at" : "updated_at";
      return Date.parse(b[key]) - Date.parse(a[key]);
    });
  }, [eligibleReports, reportSearch, reportProjectFilter, reportSort, projectMap]);

  const artifactQuery = useQuery({
    queryKey: workspaceKeys.artifacts(workspaceId, artifactJobId ?? ""),
    queryFn: () => artifactsApi.listArtifacts(workspaceId, artifactJobId!),
    enabled: Boolean(workspaceId && artifactJobId && activeTab === "reports"),
  });
  const selectedDocumentQuery = useQuery({
    queryKey: documentKeys.detail(selectedDocumentWorkspaceId ?? workspaceId, selectedDocumentId ?? ""),
    queryFn: () => documentsApi.getDocument(selectedDocumentWorkspaceId!, selectedDocumentId!),
    enabled: Boolean(workspaceId && selectedDocumentId && selectedDocumentWorkspaceId === workspaceId),
  });
  const cleanupStatusQuery = useQuery({
    queryKey: documentKeys.cleanupStatus(cleanupTrack?.workspaceId ?? workspaceId, cleanupTrack?.documentId ?? ""),
    queryFn: () => documentsApi.getCleanupStatus(cleanupTrack!.workspaceId, cleanupTrack!.documentId),
    enabled: Boolean(cleanupTrack && cleanupTrack.workspaceId === workspaceId && permanentDeleteEnabled),
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      if (!status || status === "completed" || status === "exhausted" || query.state.status === "error") return false;
      return 5000;
    },
  });
  const selectedDocument = selectedDocumentQuery.data;
  const deletionProjectIds = selectedDocument?.deletion_project_ids ?? selectedDocument?.associated_project_ids ?? [];
  const deletionAssociationCount = selectedDocument?.deletion_association_count ?? selectedDocument?.association_count;
  useEffect(() => {
    if (cleanupTrack?.workspaceId !== workspaceId) {
      if (cleanupTrack) setCleanupTrack(null);
      return;
    }
    const status = cleanupStatusQuery.data?.status;
    if (status === "completed") setDeleteOutcomeNotice("Document and its stored source file have been permanently deleted.");
    else if (status === "exhausted") setDeleteOutcomeNotice(
      cleanupStatusQuery.data?.failure_code === "unsafe_target" || cleanupStatusQuery.data?.failure_code === "identity_mismatch"
        ? "Document removed from your Knowledge Base. The source file could not be verified and needs operator review."
        : "Document removed from your Knowledge Base. Source-file cleanup requires recovery."
    );
  }, [cleanupTrack, workspaceId, cleanupStatusQuery.data?.status, cleanupStatusQuery.data?.failure_code]);
  const selectedDocumentDeletionUncertain = Boolean(
    selectedDocumentId && selectedDocumentWorkspaceId &&
    deleteUncertainDocumentKey === `${selectedDocumentWorkspaceId}:${selectedDocumentId}`
  );

  useEffect(() => {
    if (selectedDocumentWorkspaceId && selectedDocumentWorkspaceId !== workspaceId) {
      setSelectedDocumentId(null);
      setSelectedDocumentWorkspaceId(null);
      setDeleteConfirmOpen(false);
      setDeleteError(null);
      return;
    }
    if (!selectedDocumentId) return;
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    detailDialogRef.current?.querySelector<HTMLElement>("button")?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        if (deletePendingRef.current) return;
        if (deleteConfirmOpenRef.current) setDeleteConfirmOpen(false);
        else { setSelectedDocumentId(null); setSelectedDocumentWorkspaceId(null); }
      }
      if (event.key === "Tab" && detailDialogRef.current) {
        const controls = Array.from(detailDialogRef.current.querySelectorAll<HTMLElement>("button:not([disabled])"));
        if (controls.length && event.shiftKey && document.activeElement === controls[0]) {
          event.preventDefault(); controls.at(-1)?.focus();
        } else if (controls.length && !event.shiftKey && document.activeElement === controls.at(-1)) {
          event.preventDefault(); controls[0].focus();
        }
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.body.style.overflow = previousOverflow;
      if (previousFocus?.isConnected) previousFocus.focus();
      else selectedDocumentListTriggerRef.current?.focus();
    };
  }, [selectedDocumentId, selectedDocumentWorkspaceId, workspaceId]);

  useEffect(() => {
    if (deleteConfirmOpen) deleteCancelRef.current?.focus();
    else if (selectedDocumentId) deleteActionRef.current?.focus();
  }, [deleteConfirmOpen, selectedDocumentId]);

  const closeUpload = useCallback(() => setUploadOpen(false), []);
  const onUploadSettled = useCallback((accepted: DocumentResponse[]) => {
    if (accepted.length) setUploadNotice(`${accepted.length} upload${accepted.length === 1 ? " was" : "s were"} accepted. Indexing status will update from the document service.`);
  }, []);

  const deleteDocument = async () => {
    const targetWorkspaceId = selectedDocumentWorkspaceId;
    if (!selectedDocument || !selectedDocumentId || selectedDocument.id !== selectedDocumentId || selectedDocument.workspace_id !== workspaceId || !targetWorkspaceId || targetWorkspaceId !== workspaceId || deleteInFlightRef.current || selectedDocumentDeletionUncertain) return;
    if (!permanentDeleteEnabled) {
      setDeleteError(deletionPolicyQuery.isError
        ? "The server deletion policy could not be verified. Refresh the page before deleting this document."
        : "Permanent document deletion is currently unavailable.");
      if (deletionPolicyQuery.isError) void deletionPolicyQuery.refetch();
      return;
    }
    deleteInFlightRef.current = true;
    setDeletePending(true);
    deletePendingRef.current = true;
    setDeleteError(null);
    const documentId = selectedDocument.id;
    const affectedProjectIds = [...new Set(selectedDocument.associated_project_ids ?? [])];
    const isCurrentContext = () => activeDocumentContextRef.current.workspaceId === targetWorkspaceId && activeDocumentContextRef.current.documentId === documentId;
    try {
      const deletion = await documentsApi.deleteDocument(targetWorkspaceId, documentId);
      if (isCurrentContext()) {
        setDeleteConfirmOpen(false);
        setSelectedDocumentId(null);
        setSelectedDocumentWorkspaceId(null);
        if (deletion.cleanup_operation_id) {
          setCleanupTrack({ workspaceId: targetWorkspaceId, documentId });
          setDeleteOutcomeNotice("Document removed from your Knowledge Base and associated projects. Source-file cleanup is pending.");
        } else {
          setDeleteOutcomeNotice("The document was removed from the Knowledge Base. The existing API does not report whether its stored source file was also removed.");
        }
      }
      queryClient.removeQueries({ queryKey: documentKeys.detail(targetWorkspaceId, documentId) });
      queryClient.removeQueries({ queryKey: documentKeys.status(targetWorkspaceId, documentId) });
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: documentKeys.all(targetWorkspaceId) }),
        queryClient.invalidateQueries({ queryKey: workspaceKeys.telemetryDocs(targetWorkspaceId) }),
        queryClient.invalidateQueries({ queryKey: workspaceKeys.projects(targetWorkspaceId) }),
        ...[...new Set([...(deletion.associated_project_ids ?? []), ...affectedProjectIds])].map((projectId) => queryClient.invalidateQueries({
          queryKey: workspaceKeys.projectDetail(targetWorkspaceId, projectId),
        })),
      ]);
    } catch (error) {
      if (isCurrentContext()) setDeleteError(safeDeleteError(error, permanentDeleteEnabled));
      if (error instanceof ApiError && (error.code === "PERMANENT_DELETION_DISABLED" || error.code === "PERMANENT_DELETION_UNAVAILABLE")) {
        void deletionPolicyQuery.refetch();
      }
      if (error instanceof ApiError && (error.status === 0 || error.status >= 500)) {
        try {
          await documentsApi.getDocument(targetWorkspaceId, documentId);
          setDeleteUncertainDocumentKey(`${targetWorkspaceId}:${documentId}`);
          if (isCurrentContext()) setDeleteError("The document is still available, but the delete request outcome is uncertain. Do not submit it again until you refresh the library and verify its state.");
        } catch (reconcileError) {
          if (reconcileError instanceof ApiError && reconcileError.status === 404) {
            let cleanupStatus: Awaited<ReturnType<typeof documentsApi.getCleanupStatus>> | null = null;
            if (permanentDeleteEnabled) {
              try { cleanupStatus = await documentsApi.getCleanupStatus(targetWorkspaceId, documentId); }
              catch { /* document absence is not proof of source-file cleanup */ }
            }
            if (isCurrentContext()) {
              setDeleteConfirmOpen(false);
              setSelectedDocumentId(null);
              setSelectedDocumentWorkspaceId(null);
              if (cleanupStatus) {
                setCleanupTrack({ workspaceId: targetWorkspaceId, documentId });
                setDeleteOutcomeNotice(cleanupStatus.status === "completed"
                  ? "Document and its stored source file have been permanently deleted."
                  : cleanupStatus.status === "exhausted"
                    ? cleanupStatus.failure_code === "unsafe_target" || cleanupStatus.failure_code === "identity_mismatch"
                      ? "Document removed from your Knowledge Base. The source file could not be verified and needs operator review."
                      : "Document removed from your Knowledge Base. Source-file cleanup requires recovery."
                    : "Document removed from your Knowledge Base and associated projects. Source-file cleanup is pending.");
              } else {
                setDeleteOutcomeNotice("The document is no longer available. Physical source-file cleanup is not confirmed.");
              }
            }
            queryClient.removeQueries({ queryKey: documentKeys.detail(targetWorkspaceId, documentId) });
            queryClient.removeQueries({ queryKey: documentKeys.status(targetWorkspaceId, documentId) });
            await Promise.all([
              queryClient.invalidateQueries({ queryKey: documentKeys.all(targetWorkspaceId) }),
              queryClient.invalidateQueries({ queryKey: workspaceKeys.telemetryDocs(targetWorkspaceId) }),
              queryClient.invalidateQueries({ queryKey: workspaceKeys.projects(targetWorkspaceId) }),
              ...affectedProjectIds.map((projectId) => queryClient.invalidateQueries({
                queryKey: workspaceKeys.projectDetail(targetWorkspaceId, projectId),
              })),
            ]);
          } else {
            setDeleteUncertainDocumentKey(`${targetWorkspaceId}:${documentId}`);
            if (isCurrentContext()) setDeleteError("The delete outcome could not be confirmed. Do not submit it again until the library can be refreshed.");
          }
        }
      }
    } finally {
      deleteInFlightRef.current = false;
      setDeletePending(false);
      deletePendingRef.current = false;
    }
  };

  const selectTabByIndex = (current: LibraryTab, _direction: -1 | 1) => {
    const next: LibraryTab = current === "documents" ? "reports" : "documents";
    setActiveTab(next);
    tabRefs.current[next]?.focus();
  };

  return (
    <div className="space-y-6 pb-16">
      <Breadcrumbs items={[{ label: "Workspace", href: `/w/${workspaceId}` }, { label: "Knowledge Base" }]} />
      <header className="flex flex-col justify-between gap-4 border-b axiom-border-soft pb-5 sm:flex-row sm:items-end">
        <div className="min-w-0"><h1 className="text-2xl font-semibold tracking-tight axiom-text-primary">Knowledge Base</h1><p className="mt-1 text-sm axiom-text-muted">Manage workspace documents and access completed research reports and artifacts.</p></div>
        <Link href={`/w/${workspaceId}/research/new`} className="shrink-0"><Button type="button" size="sm" variant="neutralSecondary" className="whitespace-nowrap">New Research</Button></Link>
      </header>
      {deleteOutcomeNotice && <Alert variant="warning" title="Deletion status"><p>{deleteOutcomeNotice}</p></Alert>}

      <div role="tablist" aria-label="Knowledge Base sections" className="flex gap-2 border-b axiom-border-soft">
        {(["documents", "reports"] as const).map((tab) => {
          const selected = activeTab === tab;
          return <button key={tab} ref={(node) => { tabRefs.current[tab] = node; }} id={`knowledge-tab-${tab}`} type="button" role="tab" aria-selected={selected} aria-controls={`knowledge-panel-${tab}`} tabIndex={selected ? 0 : -1}
            onClick={() => setActiveTab(tab)} onKeyDown={(event) => {
              if (event.key === "ArrowRight" || event.key === "ArrowLeft") { event.preventDefault(); selectTabByIndex(tab, event.key === "ArrowRight" ? 1 : -1); }
              if (event.key === "Home" || event.key === "End") { event.preventDefault(); const target = event.key === "Home" ? "documents" : "reports"; setActiveTab(target); tabRefs.current[target]?.focus(); }
            }}
            className={`-mb-px inline-flex min-h-11 items-center gap-2 border-b-2 px-3 text-sm font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus ${selected ? "axiom-border-accent axiom-text-primary" : "border-transparent axiom-text-muted hover:axiom-text-primary"}`}>
            {tab === "documents" ? <Database className="h-4 w-4" aria-hidden="true" /> : <BookOpen className="h-4 w-4" aria-hidden="true" />}
            {tab === "documents" ? "Documents" : "Reports"}
          </button>;
        })}
      </div>

      {activeTab !== "documents" && <div role="tabpanel" id="knowledge-panel-documents" aria-labelledby="knowledge-tab-documents" hidden />}
      {activeTab !== "reports" && <div role="tabpanel" id="knowledge-panel-reports" aria-labelledby="knowledge-tab-reports" hidden />}

      {activeTab === "documents" && <section role="tabpanel" id="knowledge-panel-documents" aria-labelledby="knowledge-tab-documents" tabIndex={0} className="space-y-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus">
        <div className="flex flex-col gap-3 xl:flex-row xl:items-center xl:justify-between">
          <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
            <label className="relative min-w-[220px] flex-1">
              <span className="sr-only">Search loaded documents</span><Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 axiom-text-muted" aria-hidden="true" />
              <input aria-label="Search loaded documents" type="search" value={docSearch} onChange={(event) => setDocSearch(event.target.value)} placeholder="Search documents" className="h-10 w-full rounded-md border axiom-border axiom-bg-secondary pl-9 pr-3 text-sm axiom-text-primary placeholder:axiom-text-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus" />
            </label>
            <label className="sr-only" htmlFor="knowledge-project-filter">Filter documents by project</label>
            <select id="knowledge-project-filter" value={projectFilter} onChange={(event) => setProjectFilter(event.target.value)} className="h-10 min-w-36 max-w-full rounded-md border axiom-border axiom-bg-secondary px-3 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus">
              <option value="all">All projects</option>{projects.map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}
            </select>
            <label className="sr-only" htmlFor="knowledge-type-filter">Filter documents by file type</label>
            <select id="knowledge-type-filter" value={fileTypeFilter} onChange={(event) => setFileTypeFilter(event.target.value)} className="h-10 min-w-28 rounded-md border axiom-border axiom-bg-secondary px-3 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus">
              <option value="all">All types</option>{fileTypes.map((type) => <option key={type} value={type}>{type.slice(1).toUpperCase()}</option>)}
            </select>
            <label className="sr-only" htmlFor="knowledge-status-filter">Filter documents by processing status</label>
            <select id="knowledge-status-filter" value={statusFilter} onChange={(event) => setStatusFilter(event.target.value)} className="h-10 min-w-32 rounded-md border axiom-border axiom-bg-secondary px-3 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus">
              <option value="all">All statuses</option>{documentStatuses.map((status) => <option key={status} value={status}>{status}</option>)}
            </select>
            <label className="sr-only" htmlFor="knowledge-document-sort">Sort loaded documents</label>
            <select id="knowledge-document-sort" value={documentSort} onChange={(event) => setDocumentSort(event.target.value as DocumentSort)} className="h-10 min-w-36 rounded-md border axiom-border axiom-bg-secondary px-3 text-sm axiom-text-primary focus-visible:outline-none focus-visible:axiom-ring-focus">
              <option value="created-desc">Newest uploaded</option><option value="created-asc">Oldest uploaded</option><option value="name-asc">Name</option><option value="size-asc">File size</option>
            </select>
          </div>
          <div className="flex shrink-0 flex-wrap items-center gap-2">
            <Button type="button" variant="neutralSecondary" size="sm" onClick={() => documentsQuery.refetch()} disabled={documentsQuery.isFetching} aria-label="Refresh document library"><RefreshCw className="mr-1.5 h-4 w-4" />Refresh</Button>
            <Button type="button" variant="neutralPrimary" size="sm" className="whitespace-nowrap" onClick={() => setUploadOpen(true)}><Upload className="mr-1.5 h-4 w-4" />Upload Documents</Button>
          </div>
        </div>

        {uploadNotice && <p role="status" aria-live="polite" className="rounded-md border axiom-border-soft axiom-bg-secondary px-3 py-2 text-sm axiom-text-primary">{uploadNotice}</p>}
        <p className="text-xs axiom-text-muted" aria-live="polite">
          {typeof documentTotal === "number" ? `${documentTotal} document${documentTotal === 1 ? "" : "s"} in this server scope · ${loadedDocuments.length} loaded · ${filteredDocuments.length} matching loaded` : "Document total will appear when the library loads."}
          {documentsQuery.hasNextPage ? " Search, filters and sorting cover loaded documents only; load more to include additional records." : loadedDocuments.length ? " All returned pages in this server scope have been loaded." : ""}
        </p>
        {projectsQuery.isError && <Alert variant="danger" title="Project names are unavailable"><Button type="button" variant="outline" size="sm" onClick={() => projectsQuery.refetch()}>Retry</Button></Alert>}
        {documentsQuery.isLoading ? <div className="flex justify-center py-14"><Spinner size="lg" /></div> : documentsQuery.isError && loadedDocuments.length === 0 ?
          <Alert variant="danger" title="Could not load documents"><div className="flex flex-wrap items-center justify-between gap-2"><span>Check your connection and workspace access.</span><Button type="button" variant="outline" size="sm" onClick={() => documentsQuery.refetch()}>Retry</Button></div></Alert> :
          filteredDocuments.length === 0 ? <Card className="border axiom-border-soft axiom-bg-secondary"><CardContent className="py-10 text-center"><h2 className="font-medium axiom-text-primary">{loadedDocuments.length ? "No matching loaded documents" : documentTotal === 0 ? projectFilter === "all" ? "No documents in this library" : "No documents in this project scope" : "No document records loaded"}</h2><p className="mx-auto mt-2 max-w-lg text-sm axiom-text-muted">{loadedDocuments.length ? documentsQuery.hasNextPage ? "Additional workspace documents may match. Load more records to continue the search." : "No documents match the current search and filters." : documentTotal === 0 ? "Upload a supported document to associate it with an active project. Indexing happens after the upload is accepted." : "The server reports documents in this scope but the current page returned none. Refresh the library before concluding that it is empty."}</p><div className="mt-4"><Button type="button" variant="neutralSecondary" size="sm" onClick={() => documentsQuery.refetch()} disabled={documentsQuery.isFetching}>Refresh</Button></div></CardContent></Card> :
          <div className="overflow-hidden rounded-lg border axiom-border-soft">
            <div className="overflow-x-auto"><table className="w-full min-w-[760px] text-left text-sm">
              <thead className="axiom-bg-secondary text-xs axiom-text-muted"><tr><th scope="col" className="px-4 py-3 font-medium">Document</th><th scope="col" className="px-4 py-3 font-medium">Type / size</th><th scope="col" className="px-4 py-3 font-medium">Projects</th><th scope="col" className="px-4 py-3 font-medium">Processing</th><th scope="col" className="px-4 py-3 font-medium">Uploaded</th><th scope="col" className="px-4 py-3 text-right font-medium">Actions</th></tr></thead>
              <tbody className="divide-y axiom-divide axiom-bg-elevated">
                {filteredDocuments.map((doc) => {
                  const status = statusLabel(doc.parsing_status);
                  const associatedNames = (doc.associated_project_ids ?? [doc.project_id]).map((id) => projectMap.get(id)).filter(Boolean) as string[];
                  return <tr key={doc.id} className="align-top">
                    <td className="max-w-[300px] px-4 py-3"><p className="break-words font-medium axiom-text-primary">{doc.title || doc.original_filename}</p>{doc.title && <p className="mt-0.5 break-all text-xs axiom-text-muted">{doc.original_filename}</p>}</td>
                    <td className="whitespace-nowrap px-4 py-3 text-xs axiom-text-muted">{(doc.file_type || `.${doc.original_filename.split(".").pop()}` || "Unknown").replace(/^\./, "").toUpperCase()}<br />{formatBytes(doc.file_size_bytes)}</td>
                    <td className="max-w-48 px-4 py-3 text-xs axiom-text-muted">{associatedNames.length ? associatedNames.join(", ") : "No active project association"}</td>
                    <td className="px-4 py-3"><Badge variant={status.variant} className="inline-flex items-center gap-1.5"><span>{status.icon}</span><span>{status.label}</span></Badge></td>
                    <td className="whitespace-nowrap px-4 py-3 text-xs axiom-text-muted">{formatDate(doc.created_at)}</td>
                    <td className="px-4 py-3 text-right"><Button ref={selectedDocumentListTriggerRef} type="button" variant="neutralSecondary" size="sm" onClick={() => { setDeleteError(null); setDeleteOutcomeNotice(null); setSelectedDocumentWorkspaceId(workspaceId); setSelectedDocumentId(doc.id); }}>Details</Button></td>
                  </tr>;
                })}
              </tbody>
            </table></div>
          </div>}
        {documentsQuery.isFetchNextPageError && <Alert variant="danger" title="More documents could not be loaded"><Button type="button" variant="outline" size="sm" onClick={() => documentsQuery.fetchNextPage()}>Retry</Button></Alert>}
        {documentsQuery.hasNextPage && <div className="flex justify-center"><Button type="button" variant="neutralSecondary" disabled={documentsQuery.isFetchingNextPage} isLoading={documentsQuery.isFetchingNextPage} onClick={() => documentsQuery.fetchNextPage()}>Load more documents</Button></div>}
      </section>}

      {activeTab === "reports" && <section role="tabpanel" id="knowledge-panel-reports" aria-labelledby="knowledge-tab-reports" tabIndex={0} className="space-y-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus">
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
          <label className="relative min-w-0 flex-1"><span className="sr-only">Search loaded reports</span><Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 axiom-text-muted" aria-hidden="true" /><input type="search" aria-label="Search loaded reports" value={reportSearch} onChange={(event) => setReportSearch(event.target.value)} placeholder="Search by topic or project" className="h-10 w-full rounded-md border axiom-border axiom-bg-secondary pl-9 pr-3 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus" /></label>
          <label className="sr-only" htmlFor="knowledge-report-project">Filter reports by project</label><select id="knowledge-report-project" value={reportProjectFilter} onChange={(event) => setReportProjectFilter(event.target.value)} className="h-10 min-w-36 rounded-md border axiom-border axiom-bg-secondary px-3 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"><option value="all">All projects</option>{projects.map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}</select>
          <label className="sr-only" htmlFor="knowledge-report-sort">Sort loaded reports</label><select id="knowledge-report-sort" value={reportSort} onChange={(event) => setReportSort(event.target.value as typeof reportSort)} className="h-10 min-w-40 rounded-md border axiom-border axiom-bg-secondary px-3 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"><option value="created-desc">Newest created</option><option value="updated-desc">Recently updated</option><option value="topic-asc">Topic</option></select>
        </div>
        <p className="text-xs axiom-text-muted" aria-live="polite">{eligibleReports.length} eligible report{eligibleReports.length === 1 ? "" : "s"} in {loadedJobs.length} loaded research jobs.{reportsQuery.hasNextPage ? " Search and filtering cover loaded jobs only; use Load more to continue through history." : reportsQuery.data ? " No further research-job page was returned." : ""} No authoritative total report count is provided by the API.</p>
        {reportsQuery.isLoading ? <div className="flex justify-center py-14"><Spinner size="lg" /></div> : reportsQuery.isError && loadedJobs.length === 0 ? <Alert variant="danger" title="Could not load research reports"><div className="flex flex-wrap items-center justify-between gap-2"><span>Check your connection and workspace access.</span><Button type="button" variant="outline" size="sm" onClick={() => reportsQuery.refetch()}>Retry</Button></div></Alert> : filteredReports.length === 0 ? <Card className="border axiom-border-soft axiom-bg-secondary"><CardContent className="py-10 text-center"><h2 className="font-medium axiom-text-primary">{eligibleReports.length ? "No matching loaded reports" : reportsQuery.hasNextPage ? "No eligible reports in the loaded jobs" : "No completed reports available"}</h2><p className="mx-auto mt-2 max-w-lg text-sm axiom-text-muted">{eligibleReports.length ? "Change the search or project filter to review other loaded reports." : reportsQuery.hasNextPage ? "Additional research history may contain completed reports. Continue loading job pages to check." : "Completed research with polished or draft article content appears here."}</p></CardContent></Card> :
          <div className="space-y-3">{filteredReports.map((job: ResearchJobResponse) => {
            const hasPolished = Boolean(job.polished_article);
            const projectName = projectMap.get(job.project_id);
            const artifactOpen = artifactJobId === job.id;
            return <Card key={job.id} className="border axiom-border-soft axiom-bg-elevated"><CardContent className="flex flex-col gap-4 p-4 sm:p-5">
              <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
                <div className="min-w-0 flex-1"><h2 className="break-words text-base font-semibold axiom-text-primary">{formatTopicLabel(job.topic)}</h2><div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs axiom-text-muted"><span>{projectName ?? "Project information unavailable"}</span><span>Created {formatDate(job.created_at)}</span><span>Updated {formatDate(job.updated_at)}</span><Badge variant={hasPolished ? "success" : "warning"}>{hasPolished ? "Polished report" : "Draft report"}</Badge>{hasPolished && job.draft_article && <Badge variant="default">Draft also available</Badge>}</div></div>
                <div className="flex shrink-0 flex-wrap items-center gap-2">
                <Link href={`/w/${workspaceId}/research/${job.id}/report`}><Button type="button" variant="neutralPrimary" size="sm">Read Report</Button></Link>
                <PdfExportButton job={job} activeVersion={hasPolished ? "polished" : "draft"} projectName={projectName} />
                <Button type="button" variant="neutralSecondary" size="sm" aria-expanded={artifactOpen} aria-controls={`artifacts-${job.id}`} onClick={() => setArtifactJobId(artifactOpen ? null : job.id)}>{artifactOpen ? <ChevronDown className="mr-1 h-4 w-4" /> : <ChevronRight className="mr-1 h-4 w-4" />}Artifacts</Button>
                </div>
              </div>
              {artifactOpen && <div id={`artifacts-${job.id}`} className="border-t axiom-border-soft pt-3">
                {artifactQuery.isLoading ? <div className="flex items-center gap-2 text-sm axiom-text-muted"><Spinner size="sm" />Loading artifacts…</div> : artifactQuery.isError ? <Alert variant="danger" title="Artifact list could not be loaded"><Button type="button" variant="outline" size="sm" onClick={() => artifactQuery.refetch()}>Retry</Button></Alert> : artifactQuery.data?.length ? <ul className="space-y-2">{artifactQuery.data.map((artifact) => <li key={artifact.id} className="flex flex-wrap items-center justify-between gap-2 rounded-md border axiom-border-soft p-3"><div className="min-w-0"><p className="break-all text-sm font-medium axiom-text-primary">{artifact.file_name}</p><p className="text-xs axiom-text-muted">{artifact.content_type || "File"} · {formatBytes(artifact.file_size_bytes)} · {formatDate(artifact.created_at)}</p></div><ArtifactDownloadButton workspaceId={workspaceId} jobId={job.id} artifactId={artifact.id} fileName={artifact.file_name} fileSizeBytes={artifact.file_size_bytes} /></li>)}</ul> : <p className="text-sm axiom-text-muted">No artifacts are available for this report.</p>}
              </div>}
            </CardContent></Card>;
          })}</div>}
        {reportsQuery.isFetchNextPageError && <Alert variant="danger" title="More research history could not be loaded"><Button type="button" variant="outline" size="sm" onClick={() => reportsQuery.fetchNextPage()}>Retry</Button></Alert>}
        {reportsQuery.hasNextPage && <div className="flex justify-center"><Button type="button" variant="neutralSecondary" disabled={reportsQuery.isFetchingNextPage} isLoading={reportsQuery.isFetchingNextPage} onClick={() => reportsQuery.fetchNextPage()}>Load more research history</Button></div>}
      </section>}

      <DocumentUploadDialog key={`${workspaceId}-knowledge-upload`} workspaceId={workspaceId} open={uploadOpen} onClose={closeUpload} initialProjectId={initialUploadProjectId} onUploadsSettled={onUploadSettled} />

      {selectedDocumentId && selectedDocumentWorkspaceId === workspaceId && <div className="fixed inset-0 z-[70] flex items-center justify-center axiom-overlay p-3 sm:p-5" onMouseDown={(event) => { if (event.target === event.currentTarget && !deletePending) { if (deleteConfirmOpen) setDeleteConfirmOpen(false); else { setSelectedDocumentId(null); setSelectedDocumentWorkspaceId(null); } } }}>
        <div ref={detailDialogRef} role={deleteConfirmOpen ? "alertdialog" : "dialog"} aria-modal="true" aria-labelledby={deleteConfirmOpen ? "confirmation-dialog-title" : "details-dialog-title"} aria-describedby={deleteConfirmOpen ? "confirmation-dialog-description" : undefined} className="max-h-[90vh] w-full max-w-xl overflow-y-auto rounded-xl border axiom-border axiom-bg-elevated p-4 shadow-xl sm:p-6">
          {!deleteConfirmOpen && <div className="flex items-start justify-between gap-3"><div><h2 id="details-dialog-title" className="text-lg font-semibold axiom-text-primary">Document details</h2><p className="mt-1 text-sm axiom-text-muted">Workspace document metadata and association state.</p></div><Button type="button" variant="ghost" size="sm" aria-label="Close document details" onClick={() => { setSelectedDocumentId(null); setSelectedDocumentWorkspaceId(null); }}><X className="h-4 w-4" /></Button></div>}
          {selectedDocumentQuery.isLoading ? <div className="flex justify-center py-10"><Spinner size="lg" /></div> : selectedDocumentQuery.isError ? <Alert variant="danger" title="Document details could not be loaded"><Button type="button" variant="outline" size="sm" onClick={() => selectedDocumentQuery.refetch()}>Retry</Button></Alert> : selectedDocument && <div className="mt-5 space-y-4">
            {!deleteConfirmOpen && deleteError && <Alert variant={selectedDocumentDeletionUncertain ? "warning" : "danger"} title={selectedDocumentDeletionUncertain ? "Deletion outcome uncertain" : "Document not deleted"}>{deleteError}</Alert>}
            {deleteConfirmOpen ? <ConfirmationDialog
              embedded embeddedRole="none" open title="Permanently delete document?"
              description={permanentDeleteEnabled
                ? "This document will be permanently removed from your Knowledge Base and all associated projects."
                : "Permanent document deletion is currently unavailable."}
              confirmLabel="Delete permanently" pendingLabel="Deleting…" pending={deletePending}
              confirmDisabled={selectedDocumentDeletionUncertain || !permanentDeleteEnabled}
              error={deletionPolicyQuery.isError
                ? "The server deletion policy could not be verified. Refresh the page before deleting this document."
                : !permanentDeleteEnabled ? "Permanent document deletion is currently unavailable." : deleteError}
              onCancel={() => { if (!deletePending) { setDeleteConfirmOpen(false); if (!selectedDocumentDeletionUncertain) setDeleteError(null); } }}
              onConfirm={() => { void deleteDocument(); }} cancelRef={deleteCancelRef}
              resource={<div className="space-y-1">
                <p className="break-words font-medium axiom-text-primary">{selectedDocument.title || selectedDocument.original_filename}</p>
                <p className="break-all text-xs axiom-text-muted">{selectedDocument.original_filename}</p>
                <p className="text-xs axiom-text-muted">{selectedDocument.file_type || "Unknown file type"} · {formatBytes(selectedDocument.file_size_bytes)} · {typeof selectedDocument.chunk_count === "number" ? `${selectedDocument.chunk_count} indexed chunks` : "Chunk count unavailable"}</p>
                <p className="text-xs axiom-text-muted">{typeof deletionAssociationCount === "number" ? deletionAssociationCount : "Associated project count unavailable"} associated project(s)</p>
                {(() => {
                  const names = deletionProjectIds.map((id) => projectMap.get(id)).filter(Boolean) as string[];
                  return names.length
                    ? <p className="break-words text-xs axiom-text-muted">{names.join(", ")}{names.length < deletionProjectIds.length || projectsQuery.isLoading || projectsQuery.isError ? " · Some project names are unavailable." : ""}</p>
                    : deletionProjectIds.length ? <p className="text-xs axiom-text-muted">Project names are unavailable.</p> : null;
                })()}
              </div>}
              warning={<p><strong className="axiom-text-primary">This action cannot be undone.</strong> Documents protected by ongoing processing or retained research cannot be permanently deleted. {permanentDeleteEnabled ? "Source-file cleanup status will be reported separately." : "Permanent document deletion is currently unavailable."}</p>}
            /> : <>
            <div className="rounded-md border axiom-border-soft axiom-bg-secondary p-3"><div className="flex flex-wrap items-start justify-between gap-2"><div className="min-w-0"><p className="break-words font-medium axiom-text-primary">{selectedDocument.title || selectedDocument.original_filename}</p><p className="mt-1 break-all text-xs axiom-text-muted">{selectedDocument.original_filename}</p></div>{(() => { const status = statusLabel(selectedDocument.parsing_status); return <Badge variant={status.variant} className="inline-flex items-center gap-1.5">{status.icon}{status.label}</Badge>; })()}</div></div>
            <dl className="grid gap-3 sm:grid-cols-2">{[
              ["File type", selectedDocument.file_type || "Unknown"], ["File size", formatBytes(selectedDocument.file_size_bytes)],
              ["SHA-256 checksum", selectedDocument.sha256_checksum || "Not available"],
              ["Associated projects", (selectedDocument.associated_project_ids ?? [selectedDocument.project_id]).map((id) => projectMap.get(id)).filter(Boolean).join(", ") || "No active project association"],
              ["Indexed chunks", typeof selectedDocument.chunk_count === "number" ? String(selectedDocument.chunk_count) : "Not reported"],
              ["Uploaded", formatDate(selectedDocument.created_at)], ["Updated", formatDate(selectedDocument.updated_at)],
            ].map(([label, value]) => <div key={label} className="rounded-md border axiom-border-soft p-3"><dt className="text-xs axiom-text-muted">{label}</dt><dd className="mt-1 break-words text-sm axiom-text-primary">{value}</dd></div>)}</dl>
            <div className="flex flex-wrap justify-end gap-2 border-t axiom-border-soft pt-4"><Button type="button" variant="neutralSecondary" disabled={deletePending} onClick={() => { setSelectedDocumentId(null); setSelectedDocumentWorkspaceId(null); }}>Close</Button><Button ref={deleteActionRef} type="button" variant="mutedDanger" disabled={!permanentDeleteEnabled || deletePending || selectedDocumentDeletionUncertain} onClick={() => { if (permanentDeleteEnabled && !selectedDocumentDeletionUncertain) { setDeleteError(null); setDeleteConfirmOpen(true); } }}>Delete permanently</Button></div>
            {!permanentDeleteEnabled && <p role="status" className="text-sm axiom-text-muted">Permanent document deletion is currently unavailable.</p>}
            </>}
          </div>}
        </div>
      </div>}
    </div>
  );
}
