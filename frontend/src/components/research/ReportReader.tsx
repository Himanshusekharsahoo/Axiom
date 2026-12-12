"use client";

import React, { useState, useMemo, useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Copy, Check, Maximize2, Minimize2 } from "lucide-react";
import { Alert } from "@/components/ui/Alert";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, CardContent } from "@/components/ui/Card";
import { TableOfContents } from "@/components/research/TableOfContents";
import { CitationExplorer } from "@/components/research/CitationExplorer";
import { PdfExportButton } from "@/components/research/PdfExportButton";
import { researchApi } from "@/lib/api/research";
import { workspaceKeys, queryClient } from "@/lib/query-client";
import {
  extractHeadings,
  extractCitations,
  extractDomain,
  sanitizeSafeUrl,
  generateHeadingSlug,
  type ParsedHeading,
  type ParsedCitation,
} from "@/lib/research/citation-parser";
import { formatTopicLabel, MAX_TOPIC_DISPLAY_LABEL_LENGTH } from "@/lib/research/topic-label";
import type { CitationResponse, ResearchJobResponse, ResearchEngineType } from "@/types/research";

const SOURCE_MODE_LABELS: Record<string, string> = {
  knowledge_base: "Knowledge Base only",
  internet: "Internet only",
  hybrid: "Combined Knowledge Base + Internet",
};

const SOURCE_STATUS_LABELS: Record<string, string> = {
  retrieved: "Retrieved",
  excluded_by_source_mode: "Excluded by selected source mode",
  unavailable_mock_mode: "Unavailable in Mock Mode",
  unauthorized: "Unavailable: provider execution was not authorized",
  not_configured: "Provider not configured",
  no_results_or_provider_failure: "No results or provider failure",
  no_eligible_or_relevant_evidence: "No eligible or relevant evidence",
};

function formatSourceStatus(value: string | null | undefined): string | null {
  if (!value) return null;
  return SOURCE_STATUS_LABELS[value] ?? value.replace(/_/g, " ");
}

function validPassageCount(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0;
}

interface ReportReaderProps {
  polishedArticle: string | null;
  draftArticle: string | null;
  topic: string;
  engineType: string;
  job?: ResearchJobResponse;
  projectName?: string;
  workspaceId?: string;
  completedAt?: string;
  className?: string;
}

export function ReportReader({
  polishedArticle,
  draftArticle,
  topic,
  engineType,
  job,
  projectName,
  workspaceId,
  completedAt,
  className = "",
}: ReportReaderProps) {
  // Version selection: default to polished if available
  const [activeVersion, setActiveVersion] = useState<"polished" | "draft">(
    polishedArticle ? "polished" : "draft"
  );

  // Active content based on version
  const displayVersion = activeVersion === "polished" && polishedArticle
    ? "polished"
    : activeVersion === "draft" && draftArticle
    ? "draft"
    : polishedArticle
    ? "polished"
    : "draft";
  const activeContent = job?.status === "cancelled" ? null : displayVersion === "polished" ? polishedArticle : draftArticle;

  // UI state
  const [isTocCollapsed, setIsTocCollapsed] = useState<boolean>(false);
  const [isCitationsCollapsed, setIsCitationsCollapsed] = useState<boolean>(false);
  const [isFocusMode, setIsFocusMode] = useState<boolean>(false);
  const [selectedCitationIndex, setSelectedCitationIndex] = useState<number | null>(null);
  const [citationRevealRequest, setCitationRevealRequest] = useState(0);
  const [activeHeadingId, setActiveHeadingId] = useState<string | undefined>(undefined);
  const [isCopied, setIsCopied] = useState<boolean>(false);

  // Construct a fallback job if not passed directly
  const effectiveJob: ResearchJobResponse = useMemo(() => {
    if (job) return job;
    return {
      id: "adhoc-job",
      project_id: "adhoc-project",
      workspace_id: workspaceId || "adhoc-workspace",
      topic,
      engine_type: (["native", "storm", "costorm"].includes(engineType) ? engineType : "native") as ResearchEngineType,
      status: "completed",
      idempotency_key: "key",
      created_at: new Date().toISOString(),
      updated_at: completedAt || new Date().toISOString(),
      polished_article: polishedArticle,
      draft_article: draftArticle,
      execution_time_seconds: null,
      error_message: null,
    };
  }, [job, workspaceId, topic, engineType, completedAt, polishedArticle, draftArticle]);

  useEffect(() => {
    setSelectedCitationIndex(null);
  }, [effectiveJob.id]);

  // Fetch backend-persisted fine-grained citations and provenance if available
  const hasValidJobId = !!workspaceId && !!effectiveJob.id && effectiveJob.id !== "adhoc-job";
  const { data: backendCitations } = useQuery(
    {
      queryKey: workspaceKeys.citations(workspaceId || "", effectiveJob.id),
      queryFn: () => researchApi.listCitations(workspaceId!, effectiveJob.id, { limit: 200 }),
      enabled: hasValidJobId,
    },
    queryClient
  );

  // 1. Extract Headings for Table of Contents
  const headings = useMemo<ParsedHeading[]>(() => {
    return extractHeadings(activeContent);
  }, [activeContent]);

  // 2. Extract or reconcile Citations & References
  const citations = useMemo<ParsedCitation[]>(() => {
    const reportReferences = extractCitations(activeContent);
    if (backendCitations && backendCitations.length > 0) {
      return backendCitations.map((c) => {
        const rawUrl = typeof c.url === "string" ? c.url.trim() : "";
        const isLocal = c.source_type === "local_document" || rawUrl.length === 0;
        const reportReference = !isLocal
          ? reportReferences.find((reference) => reference.index === c.citation_index && reference.url === rawUrl)
          : undefined;
        const chunkSuffix = c.chunk_id ? ` (chunk ${c.chunk_id.slice(0, 8)})` : "";
        return {
          id: c.id,
          index: c.citation_index,
          title: c.title || (isLocal ? "Local Document" : extractDomain(rawUrl)),
          url: isLocal ? "" : rawUrl,
          domain: isLocal ? `Local Document${chunkSuffix}` : extractDomain(rawUrl),
          document_id: c.document_id ?? null,
          chunk_id: c.chunk_id ?? null,
          pageNumber: c.page ?? undefined,
          publicationDate: reportReference?.publicationDate,
          retrievedAt: reportReference?.retrievedAt,
          sourceType: c.source_type || (isLocal ? "local_document" : "web"),
          snippet: c.snippet,
          isExternal: !isLocal,
          verificationStatus: c.verification_status,
          verificationNote:
            c.verification_status === "verified" || c.verification_status === "evidence_linked"
              ? "Verified citation record from backend provenance database."
              : `Backend provenance status: ${c.verification_status}`,
        };
      });
    }
    return reportReferences;
  }, [backendCitations, activeContent]);

  // Calculate word count
  const wordCount = useMemo(() => {
    if (!activeContent) return 0;
    return activeContent.trim().split(/\s+/).length;
  }, [activeContent]);

  // Honest zero-evidence detection (never misclassify evidence-backed reports)
  const isZeroEvidenceReport = useMemo(() => {
    const diag = job?.evidence_diagnostics;
    if (diag && typeof diag.is_zero_evidence === "boolean") {
      return diag.is_zero_evidence;
    }
    if (job?.evidence_status === "insufficient_evidence") {
      return true;
    }
    if (job?.evidence_status === "sufficient" || citations.length > 0) {
      return false;
    }
    if (!activeContent) return false;
    const markers = [
      "Empty evidence collection; report contains no substantiated findings.",
      "No empirical claims or evidence passages were available for synthesis.",
      "Research execution completed, but insufficient evidence was available to produce substantiated findings.",
    ];
    return markers.some((m) => activeContent.includes(m));
  }, [activeContent, citations.length, job?.evidence_diagnostics, job?.evidence_status]);

  // Conditional Mock Mode disclosure (never shown for production runs)
  const isMockModeReport = Boolean(job?.evidence_diagnostics?.mock_mode_enabled);
  const mockModeNotice =
    job?.evidence_diagnostics?.mock_mode_notice ||
    (job?.evidence_diagnostics?.local_retrieval_mode === "lexical_bm25"
      ? "Research ran using Mock Mode. The real local job lifecycle, queue, events, report builder, and artifact storage executed normally, while external web retrieval and live LLM generation were bypassed and local document retrieval used deterministic lexical matching instead of semantic embeddings. Treat these results as local workflow validation rather than production-quality semantic research."
      : "Research ran using Mock Mode. External web retrieval and live LLM generation were bypassed, and mock embeddings are not semantic. Treat these results as local workflow validation rather than production-quality semantic research.");

  // Handle section jumping
  const handleSelectHeading = (id: string) => {
    setActiveHeadingId(id);
    const element = document.getElementById(id);
    if (element) {
      element.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  };

  // Handle citation jumping & selection
  const handleSelectCitation = (index: number, revealFromReport = false) => {
    setSelectedCitationIndex(index);
    if (revealFromReport) setCitationRevealRequest((current) => current + 1);
    if (isCitationsCollapsed) {
      setIsCitationsCollapsed(false);
    }
    setTimeout(() => {
      const citeEl = document.getElementById(`citation-item-${index}`);
      if (citeEl) {
        citeEl.scrollIntoView({ behavior: "smooth", block: "center" });
      }
    }, 100);
  };

  const renderCitationMarkers = (children: React.ReactNode): React.ReactNode =>
    React.Children.map(children, (child) => {
      if (typeof child === "string") {
        const matcher = /(?<!\!)\[(\d+(?:\s*,\s*\d+)*)\](?!\()/g;
        const parts: React.ReactNode[] = [];
        let last = 0;
        let match: RegExpExecArray | null;
        while ((match = matcher.exec(child)) !== null) {
          const matchIndex = match.index;
          const indices = match[1].split(",").map((value) => Number(value.trim()));
          if (!indices.every((index) => citations.some((citation) => citation.index === index))) continue;
          if (matchIndex > last) parts.push(child.slice(last, matchIndex));
          parts.push(<span key={`cite-group-${matchIndex}`}>[</span>);
          indices.forEach((index, position) => {
            if (position) parts.push(<span key={`cite-comma-${matchIndex}-${position}`}>, </span>);
            const citation = citations.find((item) => item.index === index);
            if (!citation) return;
            parts.push(
              <button
                key={`cite-${matchIndex}-${index}`}
                type="button"
                className="inline rounded px-0.5 text-indigo-300 underline decoration-indigo-500/50 underline-offset-2 hover:text-indigo-200 focus-visible:outline focus-visible:outline-2 focus-visible:outline-indigo-400"
                aria-label={`Open citation ${index}: ${citation.title}`}
                onClick={(event) => {
                  event.preventDefault();
                  event.stopPropagation();
                  handleSelectCitation(index, true);
                }}
              >{index}</button>
            );
          });
          parts.push(<span key={`cite-close-${matchIndex}`}>]</span>);
          last = matcher.lastIndex;
        }
        if (!parts.length) return child;
        if (last < child.length) parts.push(child.slice(last));
        return <React.Fragment key={`citation-text-${child.slice(0, 24)}`}>{parts}</React.Fragment>;
      }
      if (React.isValidElement<{ children?: React.ReactNode }>(child) && child.props.children) {
        // Do not process citation markers inside inline code spans
        if (child.type === "code") {
          return child;
        }
        return React.cloneElement(child, { children: renderCitationMarkers(child.props.children) });
      }
      return child;
    });

  // Copy report markdown to clipboard
  const handleCopyReport = async () => {
    if (!activeContent) return;
    try {
      await navigator.clipboard.writeText(activeContent);
      setIsCopied(true);
      setTimeout(() => setIsCopied(false), 2500);
    } catch {
      // Fallback
    }
  };

  if (!activeContent) {
    return (
      <Card className="text-center py-16 axiom-bg-elevated axiom-border">
        <CardContent className="space-y-3">
          <div className="w-12 h-12 rounded-full axiom-bg-secondary axiom-text-muted flex items-center justify-center text-xl mx-auto">
            📄
          </div>
          <h3 className="text-base font-bold axiom-text-primary">
            {job?.status === "cancelled" ? "No completed report is available." : "Report not yet compiled"}
          </h3>
          <p className="text-xs axiom-text-muted max-w-md mx-auto">
            {job?.status === "cancelled"
              ? "Research stopped before completion. Existing research history and saved data remain preserved."
              : "Once research execution completes, the compiled research article, citations, and export capabilities will be rendered here."}
          </p>
        </CardContent>
      </Card>
    );
  }

  return (
    <div className={`space-y-6 ${className}`}>
      {/* Top Controls Bar */}
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4 bg-slate-900/90 backdrop-blur p-4 rounded-xl border border-slate-800 shadow-md">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="default" className="uppercase font-mono text-[10px] bg-indigo-950 text-indigo-300 border-indigo-800">
              {engineType === "native"
                ? "AXIOM Native"
                : engineType === "storm"
                ? "AXIOM Native (legacy STORM)"
                : engineType === "costorm" || engineType === "co_storm"
                ? "AXIOM Native (legacy Co-STORM)"
                : engineType.toUpperCase()}
            </Badge>
            {projectName && (
              <span className="text-xs text-slate-400">
                Project: <strong className="text-slate-200">{projectName}</strong>
              </span>
            )}
            {isZeroEvidenceReport && (
              <Badge variant="warning" className="uppercase font-mono text-[10px]">
                Insufficient Evidence
              </Badge>
            )}
            {isMockModeReport && (
              <Badge variant="info" className="uppercase font-mono text-[10px]">
                Mock Mode
              </Badge>
            )}
            <span className="text-xs text-slate-500">&bull;</span>
            <span className="text-xs text-slate-400 font-mono">
              {wordCount.toLocaleString()} words
            </span>
            {citations.length > 0 && (
              <>
                <span className="text-xs text-slate-500">&bull;</span>
                <span className="text-xs text-slate-400 font-mono">
                  {citations.length} sources cited
                </span>
              </>
            )}
          </div>
          <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-slate-100">
            {formatTopicLabel(topic)}
          </h1>
          {topic.trim().length > MAX_TOPIC_DISPLAY_LABEL_LENGTH && (
            <details className="text-xs text-slate-400">
              <summary className="cursor-pointer hover:text-slate-200 select-none">
                View full research brief ({topic.length.toLocaleString()} characters)
              </summary>
              <div className="mt-2 max-h-48 overflow-y-auto rounded-lg border border-slate-800 bg-slate-950/60 p-3 text-xs text-slate-300 whitespace-pre-wrap break-words">
                {topic}
              </div>
            </details>
          )}
        </div>

        {/* Action Controls */}
        <div className="flex flex-wrap items-center gap-2">
          {/* Version Switcher if both exist */}
          {polishedArticle && draftArticle && (
            <div className="flex items-center bg-slate-950/80 p-0.5 rounded-lg border border-slate-800 text-xs">
              <button
                type="button"
                onClick={() => setActiveVersion("polished")}
                className={`px-3 py-1.5 rounded-md font-medium transition-colors ${
                  activeVersion === "polished"
                    ? "bg-indigo-600 text-white shadow-sm"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                Polished Article
              </button>
              <button
                type="button"
                onClick={() => setActiveVersion("draft")}
                className={`px-3 py-1.5 rounded-md font-medium transition-colors ${
                  activeVersion === "draft"
                    ? "bg-indigo-600 text-white shadow-sm"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                Draft Article
              </button>
            </div>
          )}

          {/* Copy Report */}
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={handleCopyReport}
            className="text-xs text-slate-300 border-slate-700 hover:bg-slate-800 flex items-center space-x-1.5"
            title="Copy Report Markdown"
          >
            {isCopied ? (
              <>
                <Check className="w-3.5 h-3.5 text-emerald-400" />
                <span>Copied!</span>
              </>
            ) : (
              <>
                <Copy className="w-3.5 h-3.5" />
                <span>Copy</span>
              </>
            )}
          </Button>

          {/* Focus Mode Toggle */}
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => setIsFocusMode(!isFocusMode)}
            className="text-xs text-slate-300 border-slate-700 hover:bg-slate-800 hidden md:flex items-center space-x-1.5"
            title={isFocusMode ? "Exit Focus Mode" : "Focus Mode (Hide sidebars)"}
          >
            {isFocusMode ? (
              <>
                <Minimize2 className="w-3.5 h-3.5" />
                <span>Default View</span>
              </>
            ) : (
              <>
                <Maximize2 className="w-3.5 h-3.5" />
                <span>Focus Mode</span>
              </>
            )}
          </Button>

          {/* One-Click Professional PDF Export */}
          <PdfExportButton
            job={effectiveJob}
            activeVersion={activeVersion}
            projectName={projectName}
            citations={backendCitations}
          />
        </div>
      </div>

      {/* Honest Insufficient-Evidence Warning */}
      {job?.evidence_diagnostics && (job.evidence_diagnostics.source_mode || job.evidence_diagnostics.source_availability) && (
        <section className="rounded-lg border border-slate-700/80 bg-slate-900/60 px-4 py-3 text-xs" aria-label="Research evidence availability">
          <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
            <h2 className="font-semibold text-slate-200">Research sources</h2>
            {job.evidence_diagnostics.source_mode && SOURCE_MODE_LABELS[job.evidence_diagnostics.source_mode] && (
              <span className="text-slate-400">Selected: {SOURCE_MODE_LABELS[job.evidence_diagnostics.source_mode]}</span>
            )}
          </div>
          {job.evidence_diagnostics.source_availability && (
            <dl className="mt-2 grid gap-x-4 gap-y-1 sm:grid-cols-2">
              {(["knowledge_base", "internet"] as const).map((source) => {
                const status = formatSourceStatus(job.evidence_diagnostics?.source_availability?.[source]);
                if (!status) return null;
                return (
                  <div key={source} className="min-w-0">
                    <dt className="inline text-slate-500">{source === "knowledge_base" ? "Knowledge Base: " : "Internet: "}</dt>
                    <dd className="inline break-words text-slate-300">{status}</dd>
                  </div>
                );
              })}
              {validPassageCount(job.evidence_diagnostics.source_availability.local_passages) && (
                <div><dt className="inline text-slate-500">Local passages: </dt><dd className="inline text-slate-300">{job.evidence_diagnostics.source_availability.local_passages}</dd></div>
              )}
              {validPassageCount(job.evidence_diagnostics.source_availability.web_passages) && (
                <div><dt className="inline text-slate-500">Web passages: </dt><dd className="inline text-slate-300">{job.evidence_diagnostics.source_availability.web_passages}</dd></div>
              )}
            </dl>
          )}
          {job.evidence_diagnostics.reasons?.length ? (
            <ul className="mt-2 list-disc space-y-1 pl-4 text-slate-400">
              {job.evidence_diagnostics.reasons.map((reason, index) => <li key={`${index}-${reason}`}>{reason}</li>)}
            </ul>
          ) : null}
        </section>
      )}

      {isZeroEvidenceReport && (
        <Alert
          variant="warning"
          title="Insufficient Evidence — No Substantiated Findings"
          className="text-xs"
        >
          <p className="font-medium text-amber-100">
            Research execution completed, but insufficient evidence was available to produce substantiated findings.
          </p>
          <p className="mt-1.5 text-amber-200/90">
            The job did not fail at runtime; rather, zero retrieval evidence passages and zero validated claims were available for synthesis.
          </p>
          <ul className="mt-2 list-disc list-inside space-y-1 text-amber-200/90">
            {(job?.evidence_diagnostics?.reasons && job.evidence_diagnostics.reasons.length > 0
              ? job.evidence_diagnostics.reasons
              : [
                  "No indexed documents were available or matched within the selected target project.",
                  "Local vector retrieval returned zero usable evidence passages.",
                  "External web retrieval may be unavailable when Mock / offline mode is enabled.",
                ]
            ).map((reason, idx) => (
              <li key={idx}>{reason}</li>
            ))}
          </ul>
          <p className="mt-2 text-amber-100/90">
            <strong>How to improve evidence availability:</strong> Upload and index documents under the selected target project, or run research against the project that owns your indexed knowledge base documents.
          </p>
        </Alert>
      )}
            {displayVersion === "draft" && !polishedArticle && (
              <Badge variant="warning" className="uppercase font-mono text-[10px]">
                Draft · not finalized
              </Badge>
            )}

      {/* Honest Mock Mode Disclosure (conditional on mock_mode_enabled) */}
      {isMockModeReport && (
        <Alert
          variant="info"
          title="Mock Mode Validation Notice"
          className="text-xs"
        >
          <p className="text-blue-100 leading-relaxed">{mockModeNotice}</p>
        </Alert>
      )}

      {/* Main 3-Column Reading Experience */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
        {/* Left Column: Table of Contents */}
        {!isFocusMode && (
          <aside
            className={`transition-all duration-300 ${
              isTocCollapsed ? "lg:col-span-1" : "lg:col-span-3"
            } order-2 lg:order-1`}
          >
            <TableOfContents
              headings={headings}
              activeHeadingId={activeHeadingId}
              onSelectHeading={handleSelectHeading}
              isCollapsed={isTocCollapsed}
              onToggleCollapse={() => setIsTocCollapsed(!isTocCollapsed)}
            />
          </aside>
        )}

        {/* Center Column: Research Article */}
        <main
          className={`order-1 lg:order-2 transition-all duration-300 ${
            isFocusMode
              ? "lg:col-span-12 max-w-4xl mx-auto"
              : isTocCollapsed && isCitationsCollapsed
              ? "lg:col-span-10"
              : isTocCollapsed || isCitationsCollapsed
              ? "lg:col-span-8"
              : "lg:col-span-6"
          }`}
        >
          <Card className="bg-slate-900/90 border-slate-800 shadow-xl overflow-hidden">
            <CardContent className="p-6 sm:p-10 lg:p-12">
              <article
                className="prose prose-invert prose-slate max-w-none text-slate-200 leading-relaxed
                  prose-headings:text-slate-100 prose-headings:font-bold prose-headings:tracking-tight
                  prose-h1:text-2xl prose-h1:border-b prose-h1:border-slate-800 prose-h1:pb-3 prose-h1:mb-6
                  prose-h2:text-xl prose-h2:mt-8 prose-h2:mb-4
                  prose-h3:text-base prose-h3:mt-6 prose-h3:mb-3
                  prose-p:text-slate-300 prose-p:leading-7 prose-p:mb-5
                  prose-a:text-indigo-400 prose-a:no-underline hover:prose-a:underline
                  prose-blockquote:border-l-indigo-500 prose-blockquote:bg-slate-950/40 prose-blockquote:py-1 prose-blockquote:px-4 prose-blockquote:rounded-r
                  prose-code:text-indigo-300 prose-code:bg-slate-800/80 prose-code:px-1.5 prose-code:py-0.5 prose-code:rounded
                  prose-pre:bg-slate-950 prose-pre:border prose-pre:border-slate-800
                  prose-table:border-collapse prose-th:border prose-th:border-slate-700 prose-th:p-2.5 prose-th:bg-slate-800/50
                  prose-td:border prose-td:border-slate-800 prose-td:p-2.5"
              >
                <ReactMarkdown
                  remarkPlugins={[remarkGfm]}
                  components={{
                    // Sanitize external links & attach citation interaction
                    a: ({ href, children }) => {
                      const safeHref = sanitizeSafeUrl(href);
                      if (!safeHref) {
                        return <span className="text-slate-400">{children}</span>;
                      }

                      // Check if this link corresponds to one of our extracted citations
                      const matchingCite = citations.find((c) => c.url === safeHref);

                      return (
                        <a
                          href={safeHref}
                          target={safeHref.startsWith("#") ? undefined : "_blank"}
                          rel={safeHref.startsWith("#") ? undefined : "noopener noreferrer"}
                          onClick={(e) => {
                            if (matchingCite) {
                              handleSelectCitation(matchingCite.index, true);
                            }
                          }}
                          className="text-indigo-400 hover:text-indigo-300 hover:underline font-medium inline-flex items-center gap-0.5"
                          title={matchingCite ? `Source [${matchingCite.index}]: ${matchingCite.title}` : safeHref}
                        >
                          {children}
                        </a>
                      );
                    },
                    // Assign heading IDs matching Table of Contents
                    h1: ({ children }) => {
                      const text = String(children);
                      const id = generateHeadingSlug(text);
                      return (
                        <h1 id={id} className="scroll-mt-20">
                          {children}
                        </h1>
                      );
                    },
                    h2: ({ children }) => {
                      const text = String(children);
                      const id = generateHeadingSlug(text);
                      return (
                        <h2 id={id} className="scroll-mt-20">
                          {children}
                        </h2>
                      );
                    },
                    h3: ({ children }) => {
                      const text = String(children);
                      const id = generateHeadingSlug(text);
                      return (
                        <h3 id={id} className="scroll-mt-20">
                          {children}
                        </h3>
                      );
                    },
                    p: ({ children }) => <p>{renderCitationMarkers(children)}</p>,
                    li: ({ children }) => <li>{renderCitationMarkers(children)}</li>,
                    td: ({ children }) => <td>{renderCitationMarkers(children)}</td>,
                    th: ({ children }) => <th>{renderCitationMarkers(children)}</th>,
                    blockquote: ({ children }) => <blockquote>{renderCitationMarkers(children)}</blockquote>,
                  }}
                >
                  {activeContent}
                </ReactMarkdown>
              </article>
            </CardContent>
          </Card>
        </main>

        {/* Right Column: Citation & Source Explorer */}
        {!isFocusMode && (
          <aside
            className={`transition-all duration-300 ${
              isCitationsCollapsed ? "lg:col-span-1" : "lg:col-span-3"
            } order-3`}
          >
            <CitationExplorer
              citations={citations}
              selectedCitationIndex={selectedCitationIndex}
              onSelectCitation={handleSelectCitation}
              revealRequest={citationRevealRequest}
              isCollapsed={isCitationsCollapsed}
              onToggleCollapse={() => setIsCitationsCollapsed(!isCitationsCollapsed)}
            />
          </aside>
        )}
      </div>
    </div>
  );
}
