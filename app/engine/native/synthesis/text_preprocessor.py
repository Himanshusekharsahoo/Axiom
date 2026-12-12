"""AXIOM Native Deterministic Evidence Text Preprocessor (Phase 2 P1-A).

Cleans PDF extraction artifacts and structural layout noise prior to atomic
claim extraction and evidence quality scoring without mutating stored database
chunks or altering semantic meaning:

1. Normalizes invisible control characters, soft hyphens, and cross-line word breaks.
2. Strips ASCII/Unicode table borders (+---+), TOC dot leaders (.......), isolated
   page numbers, repeated running headers/footers, index entries, and bare CLI/SQL
   prompt lines while preserving substantive technical specifications and examples.
3. Unwraps hard line-broken PDF prose into complete sentences while preserving genuine
   paragraph boundaries, list items, and section heading context.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import re
from typing import Dict, List, Optional, Sequence, Set, Tuple

# ---------------------------------------------------------------------------
# Structural Noise Patterns
# ---------------------------------------------------------------------------

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufeff\u200b\xad]")

# ASCII / Unicode box-drawing rules & borders: +----+----+, |====|, --------
_BORDER_LINE_RE = re.compile(r"^\s*[+|=\-*_─│┌┐└┘├┤┬┴┼~]{3,}[+|=\-*_─│┌┐└┘├┤┬┴┼~\s]*$")

# TOC dot leaders and page pointer rows: "12.3 Query Planner .......... 412"
_TOC_LEADER_RE = re.compile(
    r"(?:\.{3,}|(?:\s\.){3,})\s*(?:\d+|[ivxlcdm]+)?\s*$",
    re.IGNORECASE,
)

# Isolated page numbers: "Page 12", "12", "- 12 -", "12 / 450", "xviii"
_PAGE_NUMBER_RE = re.compile(
    r"^\s*(?:page\s*\d+(?:\s*(?:of|/)\s*\d+)?|[-\u2013\u2014]\s*\d{1,5}\s*[-\u2013\u2014]|\d{1,5}(?:\s*/\s*\d{1,5})?|[ivxlcdm]{1,7})\s*$",
    re.IGNORECASE,
)

# Running doc headers / footers typical of PDF manuals when standing alone
_MANUAL_HEADER_FOOTER_RE = re.compile(
    r"^\s*(?:"
    r"(?:postgresql|mysql|mariadb|oracle|sqlite)\s+\d+(?:\.\d+)*\s+(?:documentation|reference\s+manual|manual|guide)"
    r"|(?:chapter|appendix|part)\s+\d+[.:]?\s+[A-Z0-9].{0,80}"
    r"|(?:table\s+of\s+contents|index|bibliography|copyright\s+(?:\(c\)|©).*)"
    r")\s*$",
    re.IGNORECASE,
)

# Book index lines: "B-tree indexes, 142, 189-193, 412" or "See also WAL"
_INDEX_ENTRY_RE = re.compile(
    r"^\s*(?:"
    r"[A-Za-z_][A-Za-z0-9_ ()/\-]{1,60},\s*\d+(?:\s*[-\u2013]\s*\d+)?(?:\s*,\s*\d+(?:\s*[-\u2013]\s*\d+)?)+"
    r"|see\s+also\b[:\s-]*.*"
    r"|see\s+(?:section|chapter|appendix|figure|table|page)\b.*"
    r"|see\s+[A-Za-z][^.]{1,65}"
    r"|please\s+see\b.*"
    r"|.*?\b(?:is|are)\s+covered\s+in\s+(?:chapter|section|appendix|table)\b.*"
    r"|for\s+(?:answers?|more|further|additional|other|complete)\b.{0,220}\b(?:see|refer\s+to)\s+(?:chapter|section|appendix|table|figure|[A-Z]\.\d+)\b.*"
    r"|(?:this|that|the\s+(?:following|previous|next))\s+(?:chapter|section|subsection|appendix)\s+"
    r"(?:covers?|contains?|describes?|discusses?|explains?|lists?|introduces?|outlines?|provides?\s+(?:an\s+overview|information))\b.*"
    r"|(?:in\s+the\s+(?:example|table|figure|diagram|listing|query|output|code|case)\s+(?:above|below|preceding|following)|"
    r"as\s+shown\s+(?:above|below|in\s+the\s+(?:example|preceding|following))|see\s+the\s+example\s+(?:above|below))\b.*"
    r")\s*$",
    re.IGNORECASE,
)

# SHOW ENGINES and vertical/tabular key-value metadata lines
_KV_TABLE_NOISE_RE = re.compile(
    r"^\s*(?:"
    r"\*{1,2}\s*\d+\.?\s*row\s*\*{1,2}"
    r"|(?:Engine|Support|Comment|Transactions|XA|Savepoints):\s*(?:YES|NO|DEFAULT|NULL|DISABLED|.*)"
    r"|.*\bSupport:\s*(?:YES|NO|DEFAULT)\b.{0,180}\b(?:Comment:|Transactions:|XA:|Savepoints:)"
    r"|.*\bTransactions:\s*(?:YES|NO)\b.{0,80}\bXA:\s*(?:YES|NO)\b"
    r")\s*$",
    re.IGNORECASE,
)

# Standalone FAQ prompt headings inside documentation (with or without trailing '?')
_FAQ_QUESTION_HEADING_RE = re.compile(
    r"^\s*(?:(?:\d{1,5}\s+)?[A-Z]\.\d+(?:\.\d+)*\s+)?(?:"
    r"(?:can|could|how|why|what|when|does|do|is|are|should|would|where|have|has)\s+[A-Za-z0-9_ ,\-/()'\"`]{4,140}\?"
    r"|(?:have|has)\s+any\s+[A-Za-z0-9_ ,\-/()'\"`]{4,105}"
    r"|(?:how\s+(?:can|do|does|to|is|are)|what\s+(?:is|are|does|do)|are\s+there|is\s+there)\s+[A-Za-z0-9_ ,\-/()'\"`]{4,100}"
    r")\s*$",
    re.IGNORECASE,
)

# Inline FAQ question prefix before an answer body on the same line
_INLINE_FAQ_PREFIX_RE = re.compile(
    r"^\s*(?:(?:\d{1,5}\s+)?[A-Z]\.\d+(?:\.\d+)*\s+)?"
    r"(?:Why|How|What|When|Where|Can|Could|Do|Does|Is|Are|Should|Have|Has)\s+"
    r"[A-Za-z0-9_ ,\-/()'\"`]{4,140}\?\s+(.+)$",
    re.IGNORECASE,
)

# Fused PDF glossary headword + noun-phrase lead on the same line:
# e.g., "Atomicity The property of...", "Analyze (operation) The act of..."
_FUSED_GLOSSARY_RE = re.compile(
    r"^\s*([A-Z][A-Za-z0-9_/\-]{1,32}(?:\s+(?:[A-Z][A-Za-z0-9_/\-]{1,32}|\([A-Za-z0-9_ /\-]{2,32}\))){0,3})\s+"
    r"((?:The\s+(?:act|property|process|ability|feature|operation|condition|state|mechanism|buffer|log|way|use|practice|set|condition)\s+(?:of|in|for|that|where)\b"
    r"|A\s+(?:type|kind|technique|method|way|form|structure|mechanism|buffer|process|list|set|collection|means)\s+(?:of|for)\b"
    r"|An\s+(?:acronym|internal|operation|attribute|index|area|entry|option)\b).*)$"
)

# Interactive SQL / psql / mysql shell prompt lines without narrative explanation
_CLI_PROMPT_RE = re.compile(
    r"^\s*(?:mysql>|->|postgres(?:ql)?[=#-]*>|psql[=#-]*>|\$\s+(?:psql|mysql|pg_dump|pg_ctl|mysqld)\b).*$",
    re.IGNORECASE,
)

# Raw pipe-delimited ASCII table row
_PIPE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")

# Section heading heuristics (numbered "14.2. Index Types" or short Title-Case heading)
_NUMBERED_HEADING_RE = re.compile(r"^\s*(?:Chapter\s+|Section\s+)?\d+(?:\.\d+)*\.?\s+[A-Z][A-Za-z0-9\s,/:()\-]{2,85}$")

# Bullet / numbered list starter
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*\u2022\u25aa\u25e6]|\d{1,3}[.)]|\([a-zA-Z0-9]{1,3}\))\s+")

# Sentence-ending terminal characters for unwrap decisions
_TERMINAL_PUNCT_RE = re.compile(r'[.!?:"\'\u201d\u2019]\s*$')
_ABBREV_END_RE = re.compile(r"(?:e\.g|i\.e|vs|etc|fig|dr|mr|ms|prof|no|vol|et\s+al)\.\s*$", re.IGNORECASE)

_FINITE_VERB_HINT_RE = re.compile(
    r"\b(?:is|are|was|were|be|been|being|has|have|had|can|could|may|might|will|would|shall|should|must|"
    r"do|does|did|supports?|provides?|uses?|used|using|reduces?|reduced|increases?|increased|causes?|caused|"
    r"prevents?|allows?|enables?|improves?|requires?|stores?|executes?|performs?|ensures?|demonstrates?|"
    r"shows?|indicated?|indicates?|suggests?|reports?|exceeds?|maintains?|handles?|generates?|creates?|"
    r"contains?|returns?|blocks?|locks?|fails?|failed|refutes?|confirms?|reaches?|achieves?|achieved|"
    r"measured|observed|evaluated|dropped|rose|fell|grew|outperformed|operates?|runs?|scales?|replaces?)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class PreprocessedTextResult:
    """Structured output from deterministic PDF / passage text cleanup."""

    cleaned_text: str
    paragraphs: List[Tuple[Optional[str], str]] = field(default_factory=list)
    headings_detected: List[str] = field(default_factory=list)
    stripped_lines_count: int = 0
    total_lines_count: int = 0
    was_cleaned: bool = False
    cleaning_stats: Dict[str, int] = field(default_factory=dict)

    @property
    def noise_ratio(self) -> float:
        """Fraction of source lines identified as structural PDF noise."""
        if self.total_lines_count <= 0:
            return 0.0
        return min(1.0, max(0.0, self.stripped_lines_count / float(self.total_lines_count)))


def _is_heading_line(line: str) -> bool:
    """Identify standalone section headings without treating complete claims as headings."""
    stripped = line.strip()
    if not stripped or len(stripped) > 95:
        return False
    if stripped.endswith((".", "!", "?")):
        return False
    if _NUMBERED_HEADING_RE.match(stripped):
        return True
    # Strip trailing parenthetical qualifiers such as "Analyze (operation)" before title-case scoring
    head_core = re.sub(r"\s*\([^)]{1,35}\)\s*$", "", stripped).strip() or stripped
    words = re.findall(r"[A-Za-z][A-Za-z0-9'-]*", head_core)
    if 1 <= len(words) <= 9 and not _FINITE_VERB_HINT_RE.search(head_core):
        minor = {"a", "an", "and", "as", "at", "by", "for", "from", "in", "of", "on", "or", "the", "to", "via", "with"}
        significant = [w for w in words if w.lower() not in minor] or words
        title_like = sum(1 for w in significant if w[0].isupper())
        if title_like >= max(1, int(len(significant) * 0.6)):
            return True
    return False


def _clean_pipe_table_row(line: str) -> Optional[str]:
    """Convert substantive technical table rows into clean prose or drop empty/border cells."""
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    cells = [c for c in cells if c and not re.fullmatch(r"[-=:+*_\s]+", c)]
    if not cells:
        return None
    if any(k in cells[0] for k in ("Engine", "Support", "Transactions", "Savepoints", "XA")) and len(cells) >= 2:
        if any(c in ("YES", "NO", "DEFAULT") for c in cells):
            return None
    joined = ": ".join(cells) if len(cells) == 2 else ", ".join(cells)
    alpha_words = re.findall(r"\b[A-Za-z]{2,}\b", joined)
    # Keep only substantive technical specification rows with meaningful prose/verb content
    if len(alpha_words) >= 6 and _FINITE_VERB_HINT_RE.search(joined):
        return joined
    return None


def detect_repeated_headers_footers(
    passage_texts: Sequence[str],
    min_occurrences: int = 3,
) -> Set[str]:
    """Detect repeated standalone header/footer lines appearing across multiple passages."""
    if len(passage_texts) < min_occurrences:
        return set()

    doc_line_counts: Counter[str] = Counter()
    for text in passage_texts:
        if not text:
            continue
        seen_in_passage: Set[str] = set()
        for raw_line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            line = raw_line.strip()
            if 6 <= len(line) <= 120:
                norm = re.sub(r"\s+", " ", line)
                # Do not suppress multi-sentence substantive prose that happens to repeat;
                # focus on header/footer-length standalone non-sentence lines or manual headers
                if (
                    norm not in seen_in_passage
                    and (not norm.endswith(".") or bool(_MANUAL_HEADER_FOOTER_RE.match(norm)))
                ):
                    seen_in_passage.add(norm)
                    doc_line_counts[norm] += 1

    return {
        line
        for line, count in doc_line_counts.items()
        if count >= min_occurrences
    }


def preprocess_evidence_text(
    text: str,
    repeated_lines: Optional[Set[str]] = None,
) -> PreprocessedTextResult:
    """Deterministically clean PDF extraction noise and unwrap broken prose sentences.

    Args:
        text: Raw evidence passage text.
        repeated_lines: Optional set of repeated running header/footer lines detected
            across a batch of passages.

    Returns:
        PreprocessedTextResult with reconstructed paragraphs and cleanup diagnostics.
    """
    if not text or not text.strip():
        return PreprocessedTextResult(cleaned_text="", total_lines_count=0)

    normalized = _CONTROL_CHAR_RE.sub("", text)
    normalized = normalized.replace("\r\n", "\n").replace("\r", "\n")

    stats: Dict[str, int] = {
        "borders_stripped": 0,
        "toc_stripped": 0,
        "page_numbers_stripped": 0,
        "headers_stripped": 0,
        "index_stripped": 0,
        "cli_prompts_stripped": 0,
        "table_rows_stripped": 0,
        "lines_unwrapped": 0,
    }

    raw_lines = normalized.split("\n")
    non_empty_lines = sum(1 for ln in raw_lines if ln.strip())
    paragraphs: List[Tuple[Optional[str], str]] = []
    headings: List[str] = []
    current_heading: Optional[str] = None
    buffer_lines: List[str] = []

    def _flush_buffer() -> None:
        if not buffer_lines:
            return
        paragraph_text = ""
        for piece in buffer_lines:
            if not paragraph_text:
                paragraph_text = piece
            elif paragraph_text.endswith("-") and len(paragraph_text) >= 3 and paragraph_text[-2].isalpha() and piece and piece[0].islower():
                # Repair PDF hard line-wrap hyphenation (e.g., "connec-\ntions" -> "connections")
                paragraph_text = paragraph_text[:-1] + piece
            else:
                paragraph_text = f"{paragraph_text} {piece}"
        paragraph_text = re.sub(r"\s{2,}", " ", paragraph_text).strip()
        if paragraph_text:
            paragraphs.append((current_heading, paragraph_text))
        buffer_lines.clear()

    repeated_lookup = repeated_lines or set()

    for raw_line in raw_lines:
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            _flush_buffer()
            continue

        if _BORDER_LINE_RE.match(line):
            stats["borders_stripped"] += 1
            _flush_buffer()
            continue

        if _TOC_LEADER_RE.search(line):
            stats["toc_stripped"] += 1
            _flush_buffer()
            continue

        if _PAGE_NUMBER_RE.match(line):
            stats["page_numbers_stripped"] += 1
            continue

        if line in repeated_lookup or _MANUAL_HEADER_FOOTER_RE.match(line):
            stats["headers_stripped"] += 1
            if _NUMBERED_HEADING_RE.match(line) or "chapter" in line.lower():
                current_heading = line
                if line not in headings:
                    headings.append(line)
            _flush_buffer()
            continue

        if _INDEX_ENTRY_RE.match(line) or _FAQ_QUESTION_HEADING_RE.match(line):
            stats["index_stripped"] += 1
            _flush_buffer()
            continue

        inline_faq = _INLINE_FAQ_PREFIX_RE.match(line)
        if inline_faq:
            stats["index_stripped"] += 1
            _flush_buffer()
            line = inline_faq.group(1).strip()
            if not line:
                continue

        fused_glossary = _FUSED_GLOSSARY_RE.match(line)
        if fused_glossary:
            _flush_buffer()
            g_head = fused_glossary.group(1).strip()
            g_body = fused_glossary.group(2).strip()
            current_heading = g_head
            if g_head not in headings:
                headings.append(g_head)
            line = g_body

        if _CLI_PROMPT_RE.match(line):
            stats["cli_prompts_stripped"] += 1
            _flush_buffer()
            continue

        if _KV_TABLE_NOISE_RE.match(line):
            stats["table_rows_stripped"] += 1
            _flush_buffer()
            continue

        if _PIPE_ROW_RE.match(line):
            converted = _clean_pipe_table_row(line)
            if converted is None:
                stats["table_rows_stripped"] += 1
                _flush_buffer()
                continue
            line = converted

        if _is_heading_line(line):
            _flush_buffer()
            current_heading = line
            if line not in headings:
                headings.append(line)
            continue

        # Bullet / numbered list items start a clean buffer unit
        if _LIST_ITEM_RE.match(line):
            _flush_buffer()
            line_clean = _LIST_ITEM_RE.sub("", line).strip()
            if line_clean:
                buffer_lines.append(line_clean)
            continue

        # Decide whether to unwrap onto previous line or keep sentence separation
        if buffer_lines:
            prev = buffer_lines[-1]
            # Even if previous line ends cleanly with '.', keep flowing inside the same
            # paragraph unless previous block looks complete; _split_into_sentences handles
            # sentence terminators accurately while unwrapping eliminates artificial line cuts.
            if not (_TERMINAL_PUNCT_RE.search(prev) and not _ABBREV_END_RE.search(prev)):
                stats["lines_unwrapped"] += 1
        buffer_lines.append(line)

    _flush_buffer()

    stripped_total = (
        stats["borders_stripped"]
        + stats["toc_stripped"]
        + stats["page_numbers_stripped"]
        + stats["headers_stripped"]
        + stats["index_stripped"]
        + stats["cli_prompts_stripped"]
        + stats["table_rows_stripped"]
    )
    cleaned_text = "\n\n".join(text_part for _, text_part in paragraphs).strip()
    was_cleaned = stripped_total > 0 or stats["lines_unwrapped"] > 0 or (normalized != text)

    return PreprocessedTextResult(
        cleaned_text=cleaned_text,
        paragraphs=paragraphs,
        headings_detected=headings,
        stripped_lines_count=stripped_total,
        total_lines_count=non_empty_lines,
        was_cleaned=was_cleaned,
        cleaning_stats=stats,
    )
