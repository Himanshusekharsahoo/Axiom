"use client";

import React, { useEffect, useMemo, useState } from "react";
import { ExternalLink, FileText, Link2, Info, ChevronRight, ChevronDown, BookOpen, Search, X } from "lucide-react";
import type { ParsedCitation } from "@/lib/research/citation-parser";

function displayPublicationDate(value: string | undefined): string | null {
  if (!value) return null;
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (match) {
    const [, year, month, day] = match;
    const parsed = new Date(Date.UTC(Number(year), Number(month) - 1, Number(day)));
    return parsed.getUTCFullYear() === Number(year) && parsed.getUTCMonth() === Number(month) - 1 && parsed.getUTCDate() === Number(day)
      ? value
      : null;
  }
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? null : parsed.toLocaleDateString();
}

function displayRetrievedAt(value: string | undefined): string | null {
  if (!value) return null;
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? null : parsed.toLocaleString();
}

interface CitationExplorerProps {
  citations: ParsedCitation[];
  selectedCitationIndex?: number | null;
  onSelectCitation?: (index: number) => void;
  isCollapsed?: boolean;
  onToggleCollapse?: () => void;
  className?: string;
  revealRequest?: number;
}

export function CitationExplorer({
  citations,
  selectedCitationIndex,
  onSelectCitation,
  isCollapsed = false,
  onToggleCollapse,
  className = "",
  revealRequest = 0,
}: CitationExplorerProps) {
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [sourceFilter, setSourceFilter] = useState<"all" | "local" | "web">("all");

  useEffect(() => {
    setSearch("");
    setSourceFilter("all");
    setExpandedId(null);
  }, [citations]);

  useEffect(() => {
    if (revealRequest > 0) {
      setSearch("");
      setSourceFilter("all");
    }
  }, [revealRequest]);

  const visibleCitations = useMemo(() => {
    const query = search.trim().toLocaleLowerCase();
    return citations.filter((citation) => {
      const sourceType = citation.sourceType?.toLocaleLowerCase();
      const isWeb = Boolean(citation.url) || citation.isExternal || sourceType === "web" || sourceType === "external";
      const isLocal = !isWeb && (sourceType === "local_document" || Boolean(citation.document_id || citation.originalFilename));
      if (sourceFilter === "local" && !isLocal) return false;
      if (sourceFilter === "web" && !isWeb) return false;
      if (!query) return true;
      return [
        citation.index,
        citation.title,
        citation.originalFilename,
        citation.domain,
        citation.url,
        citation.snippet,
        citation.sourceType,
        citation.pageNumber,
        citation.document_id,
        citation.chunk_id,
      ].some((value) => String(value ?? "").toLocaleLowerCase().includes(query));
    });
  }, [citations, search, sourceFilter]);

  const toggleExpand = (id: string) => {
    setExpandedId((prev) => (prev === id ? null : id));
  };

  if (isCollapsed) {
    return (
      <div className={`p-2 bg-slate-900/90 border border-slate-800 rounded-lg ${className}`}>
        <button
          type="button"
          onClick={onToggleCollapse}
          className="p-1.5 rounded hover:bg-slate-800 text-slate-400 hover:text-slate-200 transition-colors"
          title="Expand Sources & Citations"
          aria-label="Expand Sources & Citations"
        >
          <BookOpen className="w-4 h-4" />
        </button>
      </div>
    );
  }

  return (
    <div
      className={`bg-slate-900/80 backdrop-blur border border-slate-800 rounded-xl p-4 flex flex-col max-h-[calc(100vh-160px)] sticky top-6 shadow-sm ${className}`}
    >
      <div className="flex items-center justify-between pb-3 border-b border-slate-800 mb-3">
        <div className="flex items-center space-x-2">
          <Link2 className="w-3.5 h-3.5 text-indigo-400" />
          <span className="text-xs font-semibold uppercase tracking-wider text-slate-300">
            Sources &amp; Citations
          </span>
          <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-800 text-slate-400" aria-label={`${citations.length} citations available`}>
            {citations.length}
          </span>
        </div>
        {onToggleCollapse && (
          <button
            type="button"
            onClick={onToggleCollapse}
            className="text-slate-500 hover:text-slate-300 p-1 rounded hover:bg-slate-800 transition-colors text-xs"
            title="Collapse Sources"
            aria-label="Collapse Sources"
          >
            <ChevronRight className="w-3.5 h-3.5" />
          </button>
        )}
      </div>

      {/* Honesty disclaimer box */}
      <div className="mb-3 p-2 rounded-lg bg-slate-950/60 border border-slate-800/80 text-[10px] text-slate-400 flex items-start space-x-2">
        <Info className="w-3.5 h-3.5 text-slate-500 shrink-0 mt-0.5" />
        <p className="leading-tight">
          Citations are parsed directly from compiled research references. Sources are not independently verified or fact-checked by third-party registries.
        </p>
      </div>

      {citations.length === 0 ? (
        <p className="text-xs text-slate-500 py-3 italic">
          No citations are available for this report.
        </p>
      ) : (
        <>
        <div className="space-y-2 mb-3">
          <label className="relative block">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" aria-hidden="true" />
            <input
              type="search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Search citations"
              aria-label="Search citation number, title, filename, URL, or snippet"
              className="h-9 w-full rounded-md border border-slate-700 bg-slate-950 pl-8 pr-8 text-xs text-slate-200 placeholder:text-slate-500 focus:outline-none focus-visible:ring-2 focus-visible:ring-slate-400"
            />
            {search && <button type="button" onClick={() => setSearch("")} aria-label="Clear citation search" className="absolute right-2 top-2 rounded text-slate-400 hover:text-slate-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-slate-400"><X className="h-4 w-4" /></button>}
          </label>
          <div className="flex items-center justify-between gap-2">
            <label className="sr-only" htmlFor="citation-source-filter">Filter citation source type</label>
            <select
              id="citation-source-filter"
              value={sourceFilter}
              onChange={(event) => setSourceFilter(event.target.value as "all" | "local" | "web")}
              className="h-8 rounded-md border border-slate-700 bg-slate-950 px-2 text-[11px] text-slate-300 focus:outline-none focus-visible:ring-2 focus-visible:ring-slate-400"
            >
              <option value="all">All sources</option>
              <option value="local">Workspace documents</option>
              <option value="web">Web sources</option>
            </select>
            <span className="text-[10px] text-slate-500" aria-live="polite">{visibleCitations.length} of {citations.length} available</span>
          </div>
        </div>
        <div className="space-y-2.5 overflow-y-auto pr-1 text-xs" role="feed" aria-label="Discovered citations">
          {visibleCitations.length === 0 ? (
            <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-3 text-xs text-slate-400">
              <p>No citations match this search and filter.</p>
              <button type="button" onClick={() => { setSearch(""); setSourceFilter("all"); }} className="mt-2 text-slate-200 underline underline-offset-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-slate-400">Clear search and filters</button>
            </div>
          ) : visibleCitations.map((cite) => {
            const isSelected = selectedCitationIndex === cite.index;
            const isExpanded = expandedId === cite.id;

            return (
              <div
                key={cite.id}
                id={`citation-item-${cite.index}`}
                className={`p-2.5 rounded-lg border transition-all ${
                  isSelected
                    ? "bg-indigo-950/50 border-indigo-500/80 shadow-md ring-1 ring-indigo-500/50"
                    : "bg-slate-950/40 border-slate-800/90 hover:border-slate-700/80 hover:bg-slate-900/60"
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="flex items-start space-x-2 flex-1 min-w-0">
                    <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-800 text-indigo-300 font-semibold shrink-0 mt-0.5">
                      [{cite.index}]
                    </span>
                    <div className="min-w-0 flex-1">
                      {cite.url ? (
                        <a
                          href={cite.url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="font-medium text-slate-200 hover:text-indigo-400 line-clamp-2 transition-colors flex items-center gap-1"
                          title={cite.title}
                        >
                          <span>{cite.title}</span>
                          <ExternalLink className="w-3 h-3 inline shrink-0 opacity-70" />
                        </a>
                      ) : (
                        <span
                          className="font-medium text-slate-200 line-clamp-2 flex items-center gap-1"
                          title={cite.originalFilename ? `${cite.title} / ${cite.originalFilename}` : cite.title}
                        >
                          <span>
                            {cite.title}
                            {cite.originalFilename &&
                            !cite.title.toLowerCase().includes(cite.originalFilename.toLowerCase())
                              ? ` / ${cite.originalFilename}`
                              : ""}
                          </span>
                          <FileText className="w-3 h-3 inline shrink-0 text-slate-400" />
                        </span>
                      )}
                      <span className="block text-[10px] text-slate-500 truncate mt-0.5">
                        {cite.pageNumber !== undefined
                          ? `${cite.originalFilename || cite.domain} — Page ${cite.pageNumber}`
                          : cite.originalFilename || cite.domain}
                      </span>
                    </div>
                  </div>

                  <button
                    type="button"
                    onClick={() => toggleExpand(cite.id)}
                    className="text-slate-500 hover:text-slate-300 p-1 rounded"
                    title={isExpanded ? "Collapse details" : "Expand details"}
                    aria-label={isExpanded ? "Collapse details" : "Expand details"}
                  >
                    {isExpanded ? (
                      <ChevronDown className="w-3.5 h-3.5" />
                    ) : (
                      <ChevronRight className="w-3.5 h-3.5" />
                    )}
                  </button>
                </div>

                {/* Expandable details */}
                {isExpanded && (
                  <div className="mt-2.5 pt-2 border-t border-slate-800/80 space-y-1.5 text-[11px]">
                    {cite.url && (displayPublicationDate(cite.publicationDate) || displayRetrievedAt(cite.retrievedAt)) && (
                      <dl className="grid gap-1 sm:grid-cols-2">
                        {displayPublicationDate(cite.publicationDate) && (
                          <div><dt className="text-slate-500 text-[10px] uppercase font-mono">Publication date</dt><dd className="text-slate-300">{displayPublicationDate(cite.publicationDate)}</dd></div>
                        )}
                        {displayRetrievedAt(cite.retrievedAt) && (
                          <div><dt className="text-slate-500 text-[10px] uppercase font-mono">Retrieved</dt><dd className="text-slate-300">{displayRetrievedAt(cite.retrievedAt)}</dd></div>
                        )}
                      </dl>
                    )}
                    {cite.snippet && (
                      <div>
                        <span className="text-slate-500 text-[10px] uppercase font-mono block">
                          Source Provenance &amp; Snippet
                        </span>
                        <p className="text-[11px] text-slate-300 italic bg-slate-900/90 p-2 rounded border border-slate-800 mt-0.5 leading-relaxed">
                          &ldquo;{cite.snippet}&rdquo;
                        </p>
                      </div>
                    )}
                    {cite.url ? (
                      <div>
                        <span className="text-slate-500 text-[10px] uppercase font-mono block">
                          Full URL
                        </span>
                        <a
                          href={cite.url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="text-indigo-400 hover:underline break-all text-[10px]"
                        >
                          {cite.url}
                        </a>
                      </div>
                    ) : (
                      <div className="space-y-1">
                        {cite.originalFilename && (
                          <div>
                            <span className="text-slate-500 text-[10px] uppercase font-mono block">
                              Original Filename
                            </span>
                            <span className="text-[10px] text-slate-300 break-all block">
                              {cite.originalFilename}
                            </span>
                          </div>
                        )}
                        {cite.pageNumber !== undefined && (
                          <div>
                            <span className="text-slate-500 text-[10px] uppercase font-mono block">
                              Document Location
                            </span>
                            <span className="text-[10px] text-slate-300 block">
                              Page {cite.pageNumber}
                            </span>
                          </div>
                        )}
                      </div>
                    )}
                    <div>
                      <span className="text-slate-500 text-[10px] uppercase font-mono block">
                        Classification
                      </span>
                      <span
                        className={`text-[10px] px-1.5 py-0.5 rounded inline-block mt-0.5 ${
                          cite.verificationStatus === "verified"
                            ? "bg-emerald-950/60 text-emerald-300 border border-emerald-800/60"
                            : cite.verificationStatus === "disputed"
                            ? "bg-red-950/60 text-red-300 border border-red-800/60"
                            : "bg-slate-800 text-slate-300"
                        }`}
                      >
                        {cite.verificationStatus === "verified"
                          ? "Verified Citation"
                          : cite.verificationStatus === "extracted_reference"
                          ? "Extracted Reference"
                          : cite.verificationStatus}
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-500 text-[10px] uppercase font-mono block">
                        Status Note
                      </span>
                      <span className="text-[10px] text-slate-400 block mt-0.5">
                        {cite.verificationNote}
                      </span>
                    </div>
                    {cite.document_id && (
                      <div>
                        <span className="text-slate-500 text-[10px] uppercase font-mono block">
                          Document ID
                        </span>
                        <span className="text-[10px] text-slate-300 break-all block">
                          {cite.document_id}
                        </span>
                      </div>
                    )}
                    {cite.chunk_id && (
                      <div>
                        <span className="text-slate-500 text-[10px] uppercase font-mono block">
                          Chunk ID
                        </span>
                        <span className="text-[10px] text-slate-300 break-all block">
                          {cite.chunk_id}
                        </span>
                      </div>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
        </>
      )}
    </div>
  );
}
