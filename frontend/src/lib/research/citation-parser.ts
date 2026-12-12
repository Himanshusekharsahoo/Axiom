/**
 * AXIOM - Research Citation & Reference Parser
 * 
 * Provides truthful parsing of citations, references, and table of contents
 * from STORM / Co-STORM generated Markdown articles.
 * 
 * Compliance & Honesty Rule:
 * Never label a source as "Verified", "Fact-checked", "Trustworthy", or "Officially validated"
 * unless genuine backend verification metadata exists. All references extracted from markdown
 * are strictly classified as "Extracted Reference".
 */

export interface ParsedHeading {
  id: string;
  text: string;
  level: number;
}

export interface ParsedCitation {
  id: string;
  index: number;
  title: string;
  url: string;
  domain: string;
  document_id?: string | null;
  chunk_id?: string | null;
  originalFilename?: string;
  pageNumber?: number;
  publicationDate?: string;
  retrievedAt?: string;
  sourceType?: string;
  snippet?: string;
  isExternal: boolean;
  verificationStatus: "extracted_reference" | "verified" | string;
  verificationNote: string;
}

/**
 * Validates and sanitizes link URLs to prevent XSS (blocks javascript:, data:, vbscript:).
 */
export function sanitizeSafeUrl(url: string | undefined): string | undefined {
  if (!url) return undefined;
  const trimmed = url.trim();

  // Allow anchor links
  if (trimmed.startsWith("#")) return trimmed;

  // Allow safe external protocols
  try {
    const parsed = new URL(trimmed, "http://localhost");
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return trimmed;
    }
  } catch {
    return undefined;
  }

  return undefined;
}

/**
 * Extracts domain hostname from a URL string safely.
 */
export function extractDomain(url: string): string {
  try {
    const parsed = new URL(url);
    return parsed.hostname.replace(/^www\./, "");
  } catch {
    return "source-link";
  }
}

/**
 * Generates URL-friendly slug ID for headings.
 */
export function generateHeadingSlug(text: string): string {
  return text
    .toLowerCase()
    .replace(/[^\w\s-]/g, "")
    .trim()
    .replace(/\s+/g, "-");
}

/**
 * Extracts Table of Contents headings (H1, H2, H3) from Markdown content.
 */
export function extractHeadings(markdown: string | null | undefined): ParsedHeading[] {
  if (!markdown) return [];

  const headings: ParsedHeading[] = [];
  const lines = markdown.split(/\r?\n/);

  for (const line of lines) {
    const match = line.match(/^(#{1,3})\s+(.+)$/);
    if (match) {
      const level = match[1].length;
      const text = match[2].trim();
      const id = generateHeadingSlug(text);
      if (text && id) {
        headings.push({ id, text, level });
      }
    }
  }

  return headings;
}

/**
 * Extracts genuine citations and source links from Markdown content.
 * 
 * Supports:
 * 1. Markdown links: [Title](https://...)
 * 2. Footnotes: [^1]: https://... or [1] https://...
 * 3. Reference list items under "### References" or "## References"
 */
export function extractCitations(markdown: string | null | undefined): ParsedCitation[] {
  if (!markdown) return [];

  const citations: ParsedCitation[] = [];
  const seenUrls = new Set<string>();
  const seenIndices = new Set<number>();
  let currentIndex = 1;

  // Native report references can carry provider metadata on the same Markdown line:
  // [1] Title (2025-02-03) - https://example.org. Retrieved 2026-01-02T03:04:05+00:00 UTC.
  for (const rawLine of markdown.split(/\r?\n/)) {
    let line = rawLine.trim();
    const retrievedAtIndex = line.lastIndexOf(" Retrieved ");
    let retrievedAt: string | undefined;
    if (retrievedAtIndex >= 0 && line.endsWith(" UTC.")) {
      const rawTimestamp = line.slice(retrievedAtIndex + " Retrieved ".length, -" UTC.".length);
      if (/[zZ]|[+-]\d{2}:?\d{2}$/.test(rawTimestamp) && Number.isFinite(Date.parse(rawTimestamp))) {
        retrievedAt = rawTimestamp;
        line = line.slice(0, retrievedAtIndex);
      }
    }
    const referenceMatch = /^\[(\d+)\]\s+(.+?)\s+-\s+(https?:\/\/\S+)\.?$/.exec(line);
    if (!referenceMatch) continue;
    const index = Number(referenceMatch[1]);
    const rawUrl = referenceMatch[3].replace(/\.$/, "");
    const safeUrl = sanitizeSafeUrl(rawUrl);
    if (!Number.isInteger(index) || index < 1 || !safeUrl || seenUrls.has(safeUrl)) continue;

    let title = referenceMatch[2].trim();
    let publicationDate: string | undefined;
    const dateMatch = /\s+\((\d{4}-\d{2}-\d{2})\)$/.exec(title);
    if (dateMatch) {
      const [year, month, day] = dateMatch[1].split("-").map(Number);
      const date = new Date(Date.UTC(year, month - 1, day));
      if (date.getUTCFullYear() === year && date.getUTCMonth() === month - 1 && date.getUTCDate() === day) {
        publicationDate = dateMatch[1];
        title = title.slice(0, dateMatch.index).trim();
      }
    }
    seenUrls.add(safeUrl);
    seenIndices.add(index);
    citations.push({
      id: `cite-${index}`,
      index,
      title: title || extractDomain(safeUrl),
      url: safeUrl,
      domain: extractDomain(safeUrl),
      publicationDate,
      retrievedAt,
      sourceType: "web",
      isExternal: true,
      verificationStatus: "extracted_reference",
      verificationNote: "Extracted from report references. Source metadata is shown only when present in the compiled report.",
    });
  }

  // Pattern 1: Footnote references like [^1]: https://... or [1] https://... or [1]: https://...
  const footnoteRegex = /^\s*\[(?:\^)?(\d+)\]:?\s+(https?:\/\/[^\s]+)(?:\s+"([^"]+)")?/gm;
  let fnMatch: RegExpExecArray | null;
  while ((fnMatch = footnoteRegex.exec(markdown)) !== null) {
    const rawUrl = fnMatch[2].trim();
    const safeUrl = sanitizeSafeUrl(rawUrl);
    if (safeUrl && !seenUrls.has(safeUrl) && !safeUrl.includes("localhost") && !safeUrl.includes("127.0.0.1")) {
      seenUrls.add(safeUrl);
      const title = fnMatch[3] ? fnMatch[3].trim() : `Source Reference [${fnMatch[1]}]`;
      citations.push({
        id: `cite-${currentIndex}`,
        index: currentIndex++,
        title,
        url: safeUrl,
        domain: extractDomain(safeUrl),
        isExternal: true,
        verificationStatus: "extracted_reference",
        verificationNote: "Extracted from article references. Not independently fact-checked.",
      });
    }
  }

  // Pattern 2: Standard markdown links: [Title](https://...)
  const linkRegex = /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g;
  let linkMatch: RegExpExecArray | null;
  while ((linkMatch = linkRegex.exec(markdown)) !== null) {
    const title = linkMatch[1].trim();
    const rawUrl = linkMatch[2].trim();
    const safeUrl = sanitizeSafeUrl(rawUrl);

    if (safeUrl && !seenUrls.has(safeUrl) && !safeUrl.includes("localhost") && !safeUrl.includes("127.0.0.1")) {
      seenUrls.add(safeUrl);
      citations.push({
        id: `cite-${currentIndex}`,
        index: currentIndex++,
        title: title || extractDomain(safeUrl),
        url: safeUrl,
        domain: extractDomain(safeUrl),
        isExternal: true,
        verificationStatus: "extracted_reference",
        verificationNote: "Extracted from article references. Not independently fact-checked.",
      });
    }
  }

  // Pattern 3: Local workspace document references inside a References section
  const refSectionMatch = /(?:^|\n)#{2,3}\s+References\s*\n([\s\S]*)$/i.exec(markdown);
  if (refSectionMatch) {
    const refBody = refSectionMatch[1];
    const localRefRegex = /^\s*\[(\d+)\]\s+(.+?)\s*$/gm;
    const localSeenIndices = new Set<number>([...seenIndices, ...citations.map((c) => c.index)]);
    let localMatch: RegExpExecArray | null;
    while ((localMatch = localRefRegex.exec(refBody)) !== null) {
      const refNum = Number(localMatch[1]);
      let lineBody = localMatch[2].trim();
      if (!lineBody || /https?:\/\//i.test(lineBody) || localSeenIndices.has(refNum)) {
        continue;
      }

      let domain = "local_vault";
      const domainMatch = /\s+\((local_vault|Local Workspace)\)\s*$/i.exec(lineBody);
      if (domainMatch) {
        domain = domainMatch[1];
        lineBody = lineBody.slice(0, domainMatch.index).trim();
      }

      let pageNumber: number | undefined;
      let publicationDate: string | undefined;
      const datePatterns = [
        /\b(\d{4}-\d{2}-\d{2})\b/,
        /\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},?\s+\d{4}\b/i,
        /\b\d{1,2}\s+(January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4}\b/i,
      ];
      for (const pattern of datePatterns) {
        const dateMatch = pattern.exec(lineBody);
        if (dateMatch) {
          const parsedDate = new Date(dateMatch[0]);
          if (!Number.isNaN(parsedDate.getTime())) publicationDate = dateMatch[0];
          lineBody = `${lineBody.slice(0, dateMatch.index)} ${lineBody.slice(dateMatch.index + dateMatch[0].length)}`
            .replace(/\s{2,}/g, " ")
            .replace(/\s+[—-]{1,2}\s+[—-]{1,2}\s+/g, " — ")
            .trim();
          break;
        }
      }
      const pageMatch = /(?:^|\s+[—-]{1,2}\s+|\s+|\[\s*)Page\s+(\d+)\s*\]?(?=\s|$)/i.exec(lineBody);
      if (pageMatch) {
        const parsedPage = Number(pageMatch[1]);
        if (Number.isInteger(parsedPage) && parsedPage >= 1) {
          pageNumber = parsedPage;
        }
        lineBody = `${lineBody.slice(0, pageMatch.index)} ${lineBody.slice(pageMatch.index + pageMatch[0].length)}`
          .replace(/\s+[—-]{1,2}\s*$/, "")
          .replace(/\[\s*$/, "")
          .replace(/^\s*\]/, "")
          .trim();
      }

      let title = lineBody;
      let originalFilename: string | undefined;
      const splitIdx = lineBody.lastIndexOf(" / ");
      if (splitIdx > 0) {
        const maybeFilename = lineBody.slice(splitIdx + 3).trim();
        if (/\.[a-z0-9]{2,5}$/i.test(maybeFilename)) {
          title = lineBody.slice(0, splitIdx).trim() || maybeFilename;
          originalFilename = maybeFilename;
        }
      }

      localSeenIndices.add(refNum);
      citations.push({
        id: `cite-local-${refNum}`,
        index: refNum,
        title: title || "Workspace Document",
        url: "",
        domain,
        originalFilename,
        pageNumber,
        publicationDate,
        sourceType: "local_document",
        isExternal: false,
        verificationStatus: "extracted_reference",
        verificationNote: "Extracted from local workspace document references.",
      });
    }
  }

  return citations;
}
