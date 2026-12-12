/**
 * AXIOM - Professional Research Report PDF Generator
 * 
 * Generates publication-grade research reports from structured Markdown
 * using jsPDF client-side vector rendering with headers, footers, table of contents,
 * clean typography, page numbering, tables, blockquotes, and clickable citation links.
 */

import { jsPDF } from "jspdf";
import { extractCitations } from "@/lib/research/citation-parser";
import { formatTopicLabel } from "@/lib/research/topic-label";
import type { ResearchJobResponse } from "@/types/research";
import type { CitationResponse } from "@/types/research";
import type { ParsedCitation } from "@/lib/research/citation-parser";

export interface PdfExportOptions {
  version: "polished" | "draft";
  projectName?: string;
  authorWorkspaceName?: string;
  citations?: CitationResponse[];
}

export interface ExtractedCitation {
  index: number;
  title: string;
  url: string;
  sourceType?: string;
  originalFilename?: string | null;
  documentId?: string | null;
  chunkId?: string | null;
  page?: number | null;
  publicationDate?: string | null;
}

export interface MarkdownBlock {
  type: "h1" | "h2" | "h3" | "paragraph" | "list-item" | "table" | "blockquote" | "code" | "hr";
  text: string;
  rows?: string[][]; // For table blocks
}

/**
 * Sanitizes a string for use in safe filenames across operating systems.
 */
export function sanitizeFilename(topic: string, version: "polished" | "draft"): string {
  const cleanTopic = topic
    .toLowerCase()
    .replace(/[^\w\s-]/g, "")
    .trim()
    .replace(/\s+/g, "-")
    .slice(0, 50);

  return `axiom-${cleanTopic || "research-report"}-${version}.pdf`;
}

/**
 * Parses markdown text into structural blocks for PDF rendering.
 */
export function parseMarkdownToBlocks(markdown: string): {
  blocks: MarkdownBlock[];
  citations: ExtractedCitation[];
} {
  const lines = markdown.split(/\r?\n/);
  const blocks: MarkdownBlock[] = [];

  let inCodeBlock = false;
  let codeBuffer: string[] = [];
  let inTable = false;
  let tableRows: string[][] = [];

  const flushTable = () => {
    if (tableRows.length > 0) {
      blocks.push({
        type: "table",
        text: "",
        rows: [...tableRows],
      });
      tableRows = [];
    }
    inTable = false;
  };

  const flushCode = () => {
    if (codeBuffer.length > 0) {
      blocks.push({
        type: "code",
        text: codeBuffer.join("\n"),
      });
      codeBuffer = [];
    }
    inCodeBlock = false;
  };

  for (let i = 0; i < lines.length; i++) {
    const rawLine = lines[i];
    const line = rawLine.trim();

    // Check code blocks
    if (line.startsWith("```")) {
      if (inCodeBlock) {
        flushCode();
      } else {
        if (inTable) flushTable();
        inCodeBlock = true;
      }
      continue;
    }

    if (inCodeBlock) {
      codeBuffer.push(rawLine);
      continue;
    }

    // Check table rows
    if (line.startsWith("|") && line.endsWith("|")) {
      // Check if it's a separator line like |---|---|
      if (/^\|[\s-:]+\|[\s-:]*\|/.test(line)) {
        continue; // Skip separator line
      }
      const cells = line
        .slice(1, -1)
        .split("|")
        .map((c) => c.trim());
      tableRows.push(cells);
      inTable = true;
      continue;
    } else if (inTable) {
      flushTable();
    }

    // Blank line
    if (!line) {
      continue;
    }

    // Headings
    if (line.startsWith("# ")) {
      blocks.push({ type: "h1", text: line.replace(/^#\s+/, "") });
    } else if (line.startsWith("## ")) {
      blocks.push({ type: "h2", text: line.replace(/^##\s+/, "") });
    } else if (line.startsWith("### ")) {
      blocks.push({ type: "h3", text: line.replace(/^###\s+/, "") });
    } else if (line.startsWith("> ")) {
      blocks.push({ type: "blockquote", text: line.replace(/^>\s+/, "") });
    } else if (line.startsWith("- ") || line.startsWith("* ")) {
      blocks.push({ type: "list-item", text: line.replace(/^[-*]\s+/, "") });
    } else if (/^\d+\.\s+/.test(line)) {
      blocks.push({ type: "list-item", text: line.replace(/^\d+\.\s+/, "") });
    } else if (line === "---" || line === "***") {
      blocks.push({ type: "hr", text: "" });
    } else {
      blocks.push({ type: "paragraph", text: line });
    }
  }

  if (inCodeBlock) flushCode();
  if (inTable) flushTable();

  // Extract comprehensive citations & references
  const citations = selectExportCitations(markdown);

  return { blocks, citations };
}

function selectExportCitations(markdown: string, persisted: CitationResponse[] = []): ExtractedCitation[] {
  const cited = new Set<number>();
  const marker = /\[(\d+(?:\s*,\s*\d+)*)\]/g;
  let match: RegExpExecArray | null;
  while ((match = marker.exec(markdown)) !== null) {
    match[1].split(",").forEach((value) => {
      const index = Number(value.trim());
      if (Number.isInteger(index) && index > 0) cited.add(index);
    });
  }

  // Collect Markdown link URLs referenced in the report (e.g. [Title](https://...))
  const linkedUrls = new Set<string>();
  const linkRegex = /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g;
  let linkMatch: RegExpExecArray | null;
  while ((linkMatch = linkRegex.exec(markdown)) !== null) {
    linkedUrls.add(linkMatch[2].trim());
  }

  const byIndex = new Map<number, ExtractedCitation>();
  const extractedByIndex = new Map(
    extractCitations(markdown).map((citation) => [citation.index, citation])
  );
  for (const citation of persisted) {
    const hasMarker = cited.has(citation.citation_index);
    const url = citation.url?.trim() || "";
    const hasLink = url.length > 0 && linkedUrls.has(url);
    if (!hasMarker && !hasLink || byIndex.has(citation.citation_index)) continue;
    const local = citation.source_type === "local_document" || !url;
    byIndex.set(citation.citation_index, {
      index: citation.citation_index,
      title: citation.title?.trim() || (local ? "Workspace document" : url),
      url: local ? "" : url,
      sourceType: citation.source_type,
      documentId: citation.document_id,
      chunkId: citation.chunk_id,
      originalFilename: extractedByIndex.get(citation.citation_index)?.originalFilename,
      page: citation.page ?? extractedByIndex.get(citation.citation_index)?.pageNumber,
      publicationDate: extractedByIndex.get(citation.citation_index)?.publicationDate,
    });
  }
  if (byIndex.size) return [...byIndex.values()].sort((a, b) => a.index - b.index);

  return extractCitations(markdown)
    .filter((citation) => cited.has(citation.index) || (Boolean(citation.url) && linkedUrls.has(citation.url)))
    .map((citation: ParsedCitation) => ({
      index: citation.index,
      title: citation.title,
      url: citation.url,
      sourceType: citation.sourceType,
      originalFilename: citation.originalFilename,
      page: citation.pageNumber,
      publicationDate: citation.publicationDate,
    }));
}

/**
 * Generates a publication-grade PDF document for a research job.
 */
export function generateResearchPdf(
  job: ResearchJobResponse,
  options: PdfExportOptions
): jsPDF {
  const content = options.version === "polished" ? job.polished_article : job.draft_article;
  if (!content) {
    throw new Error(`Cannot export PDF: No content available for ${options.version} article.`);
  }

  const { blocks } = parseMarkdownToBlocks(content);
  const citations = selectExportCitations(content, options.citations);

  // Initialize jsPDF (A4 format, millimeters, portrait)
  const doc = new jsPDF({
    orientation: "portrait",
    unit: "mm",
    format: "a4",
  });

  const pageWidth = doc.internal.pageSize.getWidth();
  const pageHeight = doc.internal.pageSize.getHeight();
  const marginX = 20;
  const contentWidth = pageWidth - marginX * 2;
  const topMargin = 25;
  const bottomMargin = 22;

  let cursorY = topMargin;

  // Track sections for Table of Contents
  const tableOfContents: { title: string; page: number }[] = [];

  // Helper to add new page with header/footer bookkeeping
  const checkPageBreak = (requiredSpaceMm: number) => {
    if (cursorY + requiredSpaceMm > pageHeight - bottomMargin) {
      doc.addPage();
      cursorY = topMargin;
    }
  };

  // ==========================================
  // 1. COVER / HEADER SECTION
  // ==========================================
  // Brand Header
  doc.setFillColor(15, 23, 42); // slate-900
  doc.rect(marginX, cursorY, contentWidth, 1.5, "F");
  cursorY += 7;

  doc.setFont("helvetica", "bold");
  doc.setFontSize(9);
  doc.setTextColor(79, 70, 229); // indigo-600
  doc.text("AXIOM • RESEARCH INTELLIGENCE PLATFORM", marginX, cursorY);
  cursorY += 8;

  // Title
  doc.setFont("helvetica", "bold");
  doc.setFontSize(22);
  doc.setTextColor(15, 23, 42); // slate-900
  const displayTitle = formatTopicLabel(job.topic, 160);
  const titleLines = doc.splitTextToSize(displayTitle, contentWidth);
  doc.text(titleLines, marginX, cursorY);
  cursorY += titleLines.length * 9 + 4;

  // Metadata Grid / Box
  doc.setFillColor(248, 250, 252); // slate-50
  doc.setDrawColor(226, 232, 240); // slate-200
  doc.rect(marginX, cursorY, contentWidth, 24, "FD");

  doc.setFont("helvetica", "normal");
  doc.setFontSize(8);
  doc.setTextColor(100, 116, 139); // slate-500

  const col1X = marginX + 4;
  const col2X = marginX + (contentWidth / 3);
  const col3X = marginX + (contentWidth * 2 / 3);
  const metaY1 = cursorY + 7;
  const metaY2 = cursorY + 16;

  // Row 1
  doc.text("ENGINE", col1X, metaY1);
  doc.text("PROJECT", col2X, metaY1);
  doc.text("COMPLETED DATE", col3X, metaY1);

  doc.setFont("helvetica", "bold");
  doc.setTextColor(30, 41, 59);
  doc.text(job.engine_type.toUpperCase(), col1X, metaY1 + 4);
  doc.text(options.projectName || "Default Workspace", col2X, metaY1 + 4);
  doc.text(
    job.updated_at ? new Date(job.updated_at).toLocaleDateString() : new Date().toLocaleDateString(),
    col3X,
    metaY1 + 4
  );

  // Row 2
  doc.setFont("helvetica", "normal");
  doc.setTextColor(100, 116, 139);
  doc.text("REPORT VERSION", col1X, metaY2);
  doc.text("RESEARCH DURATION", col2X, metaY2);
  doc.text("STATUS", col3X, metaY2);

  doc.setFont("helvetica", "bold");
  doc.setTextColor(30, 41, 59);
  doc.text(options.version === "polished" ? "Polished Article" : "Draft Article", col1X, metaY2 + 4);
  doc.text(job.execution_time_seconds ? `${job.execution_time_seconds}s` : "Recorded", col2X, metaY2 + 4);
  doc.text(job.status.toUpperCase(), col3X, metaY2 + 4);

  cursorY += 32;

  // ==========================================
  // 2. RENDER MARKDOWN BLOCKS
  // ==========================================
  for (const block of blocks) {
    if (block.type === "h1") {
      checkPageBreak(20);
      cursorY += 4;
      doc.setFont("helvetica", "bold");
      doc.setFontSize(15);
      doc.setTextColor(15, 23, 42); // slate-900

      tableOfContents.push({
        title: block.text,
        page: doc.getNumberOfPages(),
      });

      const lines = doc.splitTextToSize(block.text, contentWidth);
      doc.text(lines, marginX, cursorY);
      cursorY += lines.length * 6 + 2;

      // Subtle underline for H1
      doc.setDrawColor(203, 213, 225); // slate-300
      doc.setLineWidth(0.5);
      doc.line(marginX, cursorY, marginX + contentWidth, cursorY);
      cursorY += 6;
    } else if (block.type === "h2") {
      checkPageBreak(16);
      cursorY += 3;
      doc.setFont("helvetica", "bold");
      doc.setFontSize(12);
      doc.setTextColor(30, 41, 59);

      tableOfContents.push({
        title: `  ${block.text}`,
        page: doc.getNumberOfPages(),
      });

      const lines = doc.splitTextToSize(block.text, contentWidth);
      doc.text(lines, marginX, cursorY);
      cursorY += lines.length * 5 + 4;
    } else if (block.type === "h3") {
      checkPageBreak(12);
      cursorY += 2;
      doc.setFont("helvetica", "bold");
      doc.setFontSize(10);
      doc.setTextColor(51, 65, 85);

      const lines = doc.splitTextToSize(block.text, contentWidth);
      doc.text(lines, marginX, cursorY);
      cursorY += lines.length * 4.5 + 3;
    } else if (block.type === "paragraph") {
      doc.setFont("helvetica", "normal");
      doc.setFontSize(9.5);
      doc.setTextColor(51, 65, 85);

      const lines = doc.splitTextToSize(block.text, contentWidth);
      for (const line of lines) {
        checkPageBreak(5);
        doc.text(line, marginX, cursorY);
        cursorY += 5;
      }
      cursorY += 3; // Paragraph gap
    } else if (block.type === "list-item") {
      checkPageBreak(6);
      doc.setFont("helvetica", "normal");
      doc.setFontSize(9.5);
      doc.setTextColor(51, 65, 85);

      // Bullet dot
      doc.setFillColor(79, 70, 229);
      doc.circle(marginX + 2, cursorY - 1, 0.8, "F");

      const lines = doc.splitTextToSize(block.text, contentWidth - 8);
      for (let j = 0; j < lines.length; j++) {
        if (j > 0) checkPageBreak(5);
        doc.text(lines[j], marginX + 6, cursorY);
        cursorY += 5;
      }
      cursorY += 1.5;
    } else if (block.type === "blockquote") {
      doc.setFont("helvetica", "italic");
      doc.setFontSize(9);
      doc.setTextColor(71, 85, 105);

      const lines = doc.splitTextToSize(block.text, contentWidth - 10);
      const boxHeight = lines.length * 4.5 + 4;
      checkPageBreak(boxHeight);

      // Left bar
      doc.setFillColor(99, 102, 241);
      doc.rect(marginX, cursorY, 1.5, boxHeight, "F");

      // Background
      doc.setFillColor(248, 250, 252);
      doc.rect(marginX + 1.5, cursorY, contentWidth - 1.5, boxHeight, "F");

      let quoteY = cursorY + 4;
      for (const line of lines) {
        doc.text(line, marginX + 6, quoteY);
        quoteY += 4.5;
      }
      cursorY += boxHeight + 4;
    } else if (block.type === "code") {
      doc.setFont("courier", "normal");
      doc.setFontSize(8);
      doc.setTextColor(30, 41, 59);

      const codeLines = doc.splitTextToSize(block.text, contentWidth - 8);
      const codeHeight = codeLines.length * 4 + 6;
      checkPageBreak(Math.min(codeHeight, 40));

      doc.setFillColor(241, 245, 249);
      doc.setDrawColor(226, 232, 240);
      doc.rect(marginX, cursorY, contentWidth, codeHeight, "FD");

      let cY = cursorY + 4.5;
      for (const cLine of codeLines) {
        checkPageBreak(4);
        doc.text(cLine, marginX + 4, cY);
        cY += 4;
      }
      cursorY += codeHeight + 4;
    } else if (block.type === "table" && block.rows && block.rows.length > 0) {
      checkPageBreak(25);
      cursorY += 2;

      const numCols = Math.max(...block.rows.map((r) => r.length));
      const colWidth = contentWidth / numCols;
      const rowHeight = 7;

      for (let rIdx = 0; rIdx < block.rows.length; rIdx++) {
        checkPageBreak(rowHeight + 2);
        const row = block.rows[rIdx];
        const isHeader = rIdx === 0;

        if (isHeader) {
          doc.setFillColor(241, 245, 249);
          doc.rect(marginX, cursorY, contentWidth, rowHeight, "F");
          doc.setFont("helvetica", "bold");
          doc.setFontSize(8.5);
          doc.setTextColor(30, 41, 59);
        } else {
          doc.setFillColor(rIdx % 2 === 0 ? 255 : 250, 250, 250);
          doc.rect(marginX, cursorY, contentWidth, rowHeight, "F");
          doc.setFont("helvetica", "normal");
          doc.setFontSize(8);
          doc.setTextColor(51, 65, 85);
        }

        // Cell borders & text
        doc.setDrawColor(226, 232, 240);
        doc.setLineWidth(0.2);
        doc.rect(marginX, cursorY, contentWidth, rowHeight, "D");

        for (let cIdx = 0; cIdx < row.length; cIdx++) {
          const cellText = row[cIdx];
          const cellX = marginX + cIdx * colWidth + 2;
          const truncated = doc.splitTextToSize(cellText, colWidth - 4)[0] || "";
          doc.text(truncated, cellX, cursorY + 4.8);
        }

        cursorY += rowHeight;
      }
      cursorY += 5;
    } else if (block.type === "hr") {
      checkPageBreak(6);
      doc.setDrawColor(226, 232, 240);
      doc.setLineWidth(0.3);
      doc.line(marginX, cursorY, marginX + contentWidth, cursorY);
      cursorY += 5;
    }
  }

  // ==========================================
  // 3. CITATIONS & REFERENCES SECTION
  // ==========================================
  if (citations.length > 0) {
    checkPageBreak(30);
    cursorY += 6;

    doc.setFont("helvetica", "bold");
    doc.setFontSize(13);
    doc.setTextColor(15, 23, 42);
    doc.text("References & Sources", marginX, cursorY);
    cursorY += 3;

    doc.setDrawColor(203, 213, 225);
    doc.setLineWidth(0.4);
    doc.line(marginX, cursorY, marginX + contentWidth, cursorY);
    cursorY += 6;

    doc.setFont("helvetica", "normal");
    doc.setFontSize(8);

    for (const cite of citations) {
      checkPageBreak(10);
      doc.setTextColor(100, 116, 139);
      doc.text(`[${cite.index}]`, marginX, cursorY);

      doc.setFont("helvetica", "bold");
      doc.setTextColor(30, 41, 59);
      const title = cite.title || cite.url || "Workspace document";
      const titleLines = doc.splitTextToSize(title, contentWidth - 14);
      doc.text(titleLines[0], marginX + 8, cursorY);
      cursorY += 4;

      doc.setFont("helvetica", "normal");
      if (cite.url) {
        doc.setTextColor(79, 70, 229); // indigo-600
        const urlText = cite.url.length > 80 ? cite.url.slice(0, 77) + "..." : cite.url;
        doc.textWithLink(urlText, marginX + 8, cursorY, { url: cite.url });
      } else {
        doc.setTextColor(100, 116, 139);
        const provenance = [
          cite.sourceType === "local_document" ? "Local document" : "Workspace document reference",
          cite.originalFilename,
          cite.page ? `Page ${cite.page}` : null,
          cite.documentId ? `Document ${cite.documentId}` : null,
          cite.chunkId ? `Chunk ${cite.chunkId}` : null,
        ].filter(Boolean).join(" · ");
        doc.text(provenance, marginX + 8, cursorY);
      }
      cursorY += 5;
      if (cite.publicationDate) {
        doc.setTextColor(100, 116, 139);
        doc.text(`Publication date: ${cite.publicationDate}`, marginX + 8, cursorY);
        cursorY += 4;
      }
    }
  }

  // ==========================================
  // 4. RUNNING HEADERS & FOOTERS (All Pages)
  // ==========================================
  const totalPages = doc.getNumberOfPages();

  for (let p = 1; p <= totalPages; p++) {
    doc.setPage(p);

    // Running Header (Pages 2+)
    if (p > 1) {
      doc.setFont("helvetica", "normal");
      doc.setFontSize(7.5);
      doc.setTextColor(148, 163, 184); // slate-400
      doc.text("AXIOM Research Intelligence • " + formatTopicLabel(job.topic, 60), marginX, 12);
      doc.setDrawColor(226, 232, 240);
      doc.setLineWidth(0.2);
      doc.line(marginX, 15, marginX + contentWidth, 15);
    }

    // Running Footer (All Pages)
    doc.setDrawColor(226, 232, 240);
    doc.setLineWidth(0.2);
    doc.line(marginX, pageHeight - 12, marginX + contentWidth, pageHeight - 12);

    doc.setFont("helvetica", "normal");
    doc.setFontSize(7.5);
    doc.setTextColor(148, 163, 184);
    doc.text("Confidential • AXIOM Native Research Output", marginX, pageHeight - 7);

    const pageStr = `Page ${p} of ${totalPages}`;
    const pageStrWidth = doc.getTextWidth(pageStr);
    doc.text(pageStr, pageWidth - marginX - pageStrWidth, pageHeight - 7);
  }

  return doc;
}

/**
 * Downloads a research report as a styled PDF file directly to user device.
 */
export async function downloadReportPdf(
  job: ResearchJobResponse,
  options: PdfExportOptions
): Promise<void> {
  const doc = generateResearchPdf(job, options);
  const filename = sanitizeFilename(job.topic, options.version);

  // Generate blob and trigger browser download
  const blob = doc.output("blob");
  const objectUrl = window.URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = objectUrl;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.URL.revokeObjectURL(objectUrl);
}
