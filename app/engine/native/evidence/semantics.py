"""Shared source-identity and scope-aware proposition semantics for native engine.

Used across E4 (evaluator), E5 (claim_validator), E9-A (quality_assessor),
E9-B (verifier), and E9-C (coverage assessor) so document/work identity,
qualifier scoping, and contradiction detection follow one consistent rule set.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple
from urllib.parse import urlparse


# ---------------------------------------------------------------------------
# Source & Canonical Work Identity
# ---------------------------------------------------------------------------

_LOCAL_VAULT_DOMAINS = {"local_vault", "vault", "unknown", ""}
_GENERIC_WORK_TITLES = {
    "untitled",
    "untitled source",
    "unknown",
    "unknown source",
    "document",
    "source",
    "file",
    "test",
    "local document",
}

_EXT_RE = re.compile(r"\.(?:pdf|md|txt|docx?|html?)$", re.IGNORECASE)
_PAGE_RANGE_RE = re.compile(r"[-_\s]+\d{3,6}[-_]\d{3,6}$")
_PART_SUFFIX_RE = re.compile(
    r"(?:[-_\s]+(?:part|pt|vol|volume|book|section|ch|chapter)[-_\s.]*\d+|\s*\((?:part|pt|vol\.?|volume)\s*\d+\))$",
    re.IGNORECASE,
)
_PAPER_SIZE_RE = re.compile(r"(?:^|[-_.])(a4|letter|usletter)(?=[-_. ]|$)", re.IGNORECASE)


def _is_usable_source_attr(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (Mapping, list, tuple, set, frozenset)):
        return len(value) > 0
    return True


def _get_source_attr(source: Any, name: str, default: Any = None) -> Any:
    """Safely read a source attribute with nested ``provenance_metadata`` fallback."""
    if source is None:
        return default

    top_val: Any = None
    if isinstance(source, Mapping):
        top_val = source.get(name)
    else:
        try:
            top_val = getattr(source, name, None)
        except Exception:
            top_val = None

    if _is_usable_source_attr(top_val):
        return top_val

    if name != "provenance_metadata":
        meta: Any = None
        if isinstance(source, Mapping):
            meta = source.get("provenance_metadata")
        else:
            try:
                meta = getattr(source, "provenance_metadata", None)
            except Exception:
                meta = None
        if isinstance(meta, Mapping):
            nested_val = meta.get(name)
            if _is_usable_source_attr(nested_val):
                return nested_val

    return default


def document_identity_key(source: Any) -> str:
    """Return the distinct underlying document/artifact key for traceability.

    Two chunks from the same file share the same ``document_id`` (or URL/filename)
    and map to one document key, while distinct files (including split PDF parts)
    keep separate ``document_id`` keys.
    """
    doc_id = _get_source_attr(source, "document_id")
    if doc_id:
        return f"doc:{doc_id}"
    url = _get_source_attr(source, "url") or _get_source_attr(source, "source_url")
    if url:
        return f"url:{str(url).strip()}"
    filename = _get_source_attr(source, "original_filename") or _get_source_attr(source, "filename")
    if filename:
        return f"file:{str(filename).strip().lower()}"
    title = _get_source_attr(source, "title") or _get_source_attr(source, "source_title")
    if title:
        return f"title:{str(title).strip().lower()}"
    domain = _get_source_attr(source, "domain") or _get_source_attr(source, "source_domain") or "unknown"
    return f"domain:{str(domain).strip().lower()}"


def _normalize_work_slug(raw_name: str) -> Tuple[str, bool]:
    """Normalize a filename or title into a canonical publication slug.

    Returns ``(slug, stripped_multipart_or_edition)``.
    """
    cleaned = str(raw_name or "").strip()
    if not cleaned:
        return "", False

    had_pdf_ext = bool(_EXT_RE.search(cleaned))
    cleaned = _EXT_RE.sub("", cleaned).strip()

    stripped_multipart = False
    for _ in range(3):
        after_range = _PAGE_RANGE_RE.sub("", cleaned).strip()
        if after_range != cleaned:
            cleaned = after_range
            stripped_multipart = True
        after_part = _PART_SUFFIX_RE.sub("", cleaned).strip()
        if after_part != cleaned:
            cleaned = after_part
            stripped_multipart = True

    after_paper = _PAPER_SIZE_RE.sub("", cleaned).strip(" -_.")
    if after_paper:
        cleaned = after_paper

    slug = re.sub(r"[^a-z0-9._-]+", " ", cleaned.lower()).strip(" ._-")
    slug = re.sub(r"\s+", " ", slug)
    return slug, (stripped_multipart or had_pdf_ext)


def canonical_work_identity_key(source: Any) -> str:
    """Return the canonical publication/work key for independent source counting.

    Distinguishes independent works even when stored under ``local_vault``
    (e.g., MySQL 8.4 Reference Manual vs PostgreSQL 19 Documentation), while
    collapsing multi-part exports of the same manual (such as
    ``refman-8.4-en.a4-0001-3000.pdf`` and ``refman-8.4-en.a4-3001-6056.pdf``)
    into one canonical work key.
    """
    domain = str(
        _get_source_attr(source, "domain") or _get_source_attr(source, "source_domain") or ""
    ).strip().lower()
    url = str(_get_source_attr(source, "url") or _get_source_attr(source, "source_url") or "").strip()
    if not domain and url:
        domain = (urlparse(url).netloc or "").strip().lower()

    filename = str(
        _get_source_attr(source, "original_filename") or _get_source_attr(source, "filename") or ""
    ).strip()
    title = str(
        _get_source_attr(source, "title") or _get_source_attr(source, "source_title") or ""
    ).strip()

    # Prefer filename when it looks like a concrete file/publication identifier
    for candidate in (filename, title):
        if not candidate:
            continue
        slug, has_file_or_part = _normalize_work_slug(candidate)
        if not slug or slug in _GENERIC_WORK_TITLES:
            continue
        if has_file_or_part:
            return f"work:{slug}"

    # External web domains remain authoritative work boundaries when available
    if domain and domain not in _LOCAL_VAULT_DOMAINS:
        return f"web:{domain}"

    # Non-file local documents: use distinct document_id if available so generic test
    # titles on distinct docs do not spuriously merge, otherwise fall back to title slug
    doc_id = _get_source_attr(source, "document_id")
    if doc_id:
        return f"doc:{doc_id}"

    if title:
        slug, _ = _normalize_work_slug(title)
        if slug and slug not in _GENERIC_WORK_TITLES:
            return f"work:{slug}"

    return document_identity_key(source)


def source_origin_key(source: Any) -> str:
    """Origin identity key used to avoid self-corroboration from the same publication."""
    return canonical_work_identity_key(source)


# ---------------------------------------------------------------------------
# Proposition Noise & Walkthrough Filtering
# ---------------------------------------------------------------------------

_PURE_POINTER_RE = re.compile(
    r"(?i)^(?:"
    r".*?\b(?:is|are)\s+covered\s+in\s+(?:chapter|section|appendix|table)\b.*|"
    r"(?:for\s+(?:answers?|more|further|additional|other|complete)\b.{0,220}\b)?(?:please\s+)?(?:see|refer\s+to)\s+(?:chapter|section|appendix|table|figure|[A-Z]\.\d+)\b.*|"
    r"(?:please\s+)?see\s+also\b.*|refer\s+to\s+(?:chapter|section|appendix|table)\b.*|"
    r"(?:chapter|section|appendix)\s+\d+(?:\.\d+)*[,:\s].{0,80}$|"
    r"(?:this|that|the\s+(?:following|previous|next))\s+(?:chapter|section|subsection|appendix)\s+"
    r"(?:covers?|contains?|describes?|discusses?|explains?|lists?|introduces?|outlines?|provides?\s+(?:an\s+overview|information))\b.*|"
    r"(?:in\s+the\s+(?:example|table|figure|diagram|listing|query|output|code|case)\s+(?:above|below|preceding|following)|"
    r"as\s+shown\s+(?:above|below|in\s+the\s+(?:example|preceding|following))|see\s+the\s+example\s+(?:above|below))\b.*|"
    r"it\s+also\s+(?:discusses|describes|covers|explains)\b.*"
    r")"
)

_SHOW_ENGINES_KV_RE = re.compile(
    r"(?i)(?:"
    r"(?:^|\s)support:\s*(?:yes|no|default)\b.{0,180}\b(?:comment:|transactions:|xa:|savepoints:)|"
    r"\btransactions:\s*(?:yes|no)\b.{0,80}\bxa:\s*(?:yes|no)\b|"
    r"^\*{1,2}\s*\d+\.?\s*row\s*\*{1,2}"
    r")"
)

_WALKTHROUGH_SQL_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:first|second|third|next|other)\s+transaction\s+(?:executes?|waits?|blocks?|is\s+(?:now\s+)?waiting)\b|"
    r"\btransaction\s+(?:one|two|three|1|2|3)\b[^.]{0,100}\b(?:executes?|attempts?\s+to|acquires?|waits?|is\s+(?:now\s+)?waiting|blocks?|blocking|succeeds?|fails?|already)\b|"
    r"\bT[123]\b[^.]{0,90}\b(?:acquires?|waits?|waiting|blocks?|blocking|locks?|commits?|rolls?\s+back|aborts?|selects?|updates?|inserts?|deletes?|deadlocks?|issues?)\b|"
    r"\b(?:the\s+)?(?:first|second|third)\s+(?:UPDATE|INSERT|DELETE|SELECT|LOCK)\s+statement\b|"
    r"^(?:this|that)\s+(?:acquires?|releases?|blocks?|updates?)\b[^.]{0,120}\bspecified\s+(?:row|account|acctnum|record)\b|"
    r"\b(?:mysql|psql)>\s+|"
    r"\bquery\s+ok,\s+\d+\s+rows?|"
    r"\berror\s+\d{4}\s*\(|"
    r"\b(?:update|insert\s+into|delete\s+from|select)\b[^.]{0,120}\b(?:acctnum|balance\s*=|emp_id)\b"
    r")"
)

_FAQ_PROMPT_RE = re.compile(
    r"(?i)^(?:"
    r"(?:\d{1,5}\s+)?[A-Z]\.\d+(?:\.\d+)*\s+(?:is|are|why|how|what|when|where|can|could|do|does|should|have|has)\b.*|"
    r"(?:why|how|what|when|where|can|could|do|does|is|are|should|have|has)\s+[A-Za-z0-9_ ,\-/()'\"`]{4,140}\?(?:\s+.*)?$"
    r")"
)

_BARE_HEADING_VERB_RE = re.compile(
    r"\b(?:is|are|was|were|be|been|being|has|have|had|can|could|may|might|will|would|shall|should|must|"
    r"do|does|did|not|no|never|cannot|can't|supports?|provides?|uses?|reduces?|increases?|causes?|"
    r"prevents?|allows?|enables?|improves?|requires?|stores?|executes?|performs?|ensures?|shows?|"
    r"limits?|acquires?|blocks?|locks?|fails?|refutes?|confirms?|confirmed|verified|established|observed|"
    r"reported|effective|ineffective|safe|unsafe)\b",
    re.IGNORECASE,
)

_STRUCTURAL_END_HEADING_RE = re.compile(
    r"^(?:(?:Chapter|Section|Appendix)\s+\d+(?:\.\d+)*|\d+(?:\.\d+)+\.?)\s+[A-Z].{0,90}$"
)

_INDEX_LINE_PAGE_RE = re.compile(
    r"^[A-Za-z0-9\"'(\[][A-Za-z0-9'\"()_\-/.,\s]{1,80},\s*\d{1,5}(?:\s*[-\u2013]\s*\d{1,5})?(?:\s*,\s*\d{1,5})*\s*$"
)
_FLATTENED_INDEX_PAIR_RE = re.compile(
    r"[A-Za-z][A-Za-z0-9'_\-/ ]{1,55},\s*\d{2,5}(?=\s+[A-Za-z]|\s*$)"
)
_SECTION_REF_TOC_RE = re.compile(
    r"\b(?:Section|Chapter|Appendix)\s+\d+(?:\.\d+)*\b",
    re.IGNORECASE,
)
_SECTION_CROSS_REFERENCE_RE = re.compile(
    r"\b(?:Section|Chapter|Appendix)\s+\d+(?:\.\d+)+\b",
    re.IGNORECASE,
)
_QUOTED_TITLE_RE = re.compile(r"^[,;:\s]*(?:\"[^\"]+\"|'[^']+'|[\u201c][^\u201d]+[\u201d])(?:\.{3}|\u2026)?[.!]?$")
_DOT_LEADER_RE = re.compile(r"\.{4,}|(?:\s\.){3,}")


def is_index_or_toc_noise(text: str) -> bool:
    """Return True for back-of-book index pages, TOC cross-reference lists, or dot-leader listings.

    Distinguishes navigation/reference listings (e.g. ``ip address permissions, 3663`` or
    ``Section 15.7.2.4, "SET ROLE Statement"``) from substantive technical documentation.
    """
    raw = (text or "").strip()
    if not raw:
        return False

    # 1. Explicit dot-leader table-of-contents lines
    if len(_DOT_LEADER_RE.findall(raw)) >= 2:
        return True

    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw.splitlines() if ln.strip()]
    clean = re.sub(r"\s+", " ", raw)

    # A short heading followed by a numbered section and quoted title is navigation,
    # unless the surrounding text contains an explanatory predicate.
    section_ref = _SECTION_CROSS_REFERENCE_RE.search(clean)
    if section_ref:
        prefix = clean[:section_ref.start()].strip(" ,:;.-")
        suffix = clean[section_ref.end():].strip()
        quoted_title = bool(_QUOTED_TITLE_RE.fullmatch(suffix))
        title_words = re.findall(r"[A-Za-z][A-Za-z0-9'-]*", suffix)
        minor_title_words = {"a", "an", "and", "as", "at", "by", "for", "from", "in", "of", "on", "or", "the", "to", "via", "with"}
        significant_title_words = [w for w in title_words if w.lower() not in minor_title_words] or title_words
        title_case = bool(significant_title_words) and sum(w[0].isupper() for w in significant_title_words) >= max(
            1, (2 * len(significant_title_words) + 2) // 3
        )
        plain_title = (
            0 < len(suffix) <= 100
            and len(suffix.split()) <= 12
            and not re.search(r"[.!?]", suffix)
            and (title_case or not _BARE_HEADING_VERB_RE.search(suffix))
        )
        if (quoted_title or plain_title) and len(prefix.split()) <= 14:
            if not _BARE_HEADING_VERB_RE.search(prefix):
                return True

    # Count genuine declarative sentences outside decimal/section numbers
    no_section_nums = re.sub(r"\b\d+(?:\.\d+)+\b", "SEC", clean)
    declarative_endings = len(re.findall(r"[A-Za-z0-9)][.!?](?:\s+[A-Z]|\s*$)", no_section_nums))

    # 2. Multi-line back-of-book index listing ("term, 3616 / term, 3622")
    if len(lines) >= 3:
        index_lines = sum(1 for ln in lines if _INDEX_LINE_PAGE_RE.match(ln))
        if index_lines >= 3 and (index_lines / float(len(lines))) >= 0.40 and declarative_endings < 2:
            return True

    # Flattened single-line index block (after newline collapsing)
    flattened_pairs = _FLATTENED_INDEX_PAIR_RE.findall(clean)
    if len(flattened_pairs) >= 3 and declarative_endings <= 1:
        return True

    # 3. Section/Chapter TOC cross-reference list ("Section 7.1.16, 'Resource Groups' ...")
    sec_refs = _SECTION_REF_TOC_RE.findall(clean)
    if len(sec_refs) >= 3:
        if len(lines) >= 3:
            toc_lines = sum(
                1
                for ln in lines
                if _SECTION_REF_TOC_RE.match(ln) or re.match(r"^(?:See\s+Also\b|[A-Z][A-Z0-9_ ]{2,40}$)", ln)
            )
            if toc_lines >= 3 and declarative_endings == 0:
                return True
        # Also catch flattened Section-title TOC lists lacking finite prose verbs outside quotes
        unquoted = re.sub(r'["\u201c][^"\u201d]{1,120}["\u201d]', " ", clean)
        unquoted_no_refs = _SECTION_REF_TOC_RE.sub(" ", unquoted)
        if not _BARE_HEADING_VERB_RE.search(unquoted_no_refs) and declarative_endings == 0:
            return True

    # 4. Pure "See Also" index/glossary stub block lacking explanatory sentences
    see_also_lines = sum(1 for ln in lines if re.match(r"^(?:please\s+)?see\s+also\b", ln, re.IGNORECASE))
    if see_also_lines >= 2 and declarative_endings <= see_also_lines:
        return True

    return False


def is_non_propositional_or_walkthrough(text: str) -> bool:
    """Return True for questions, navigation pointers, index/TOC listings, bare headings, or SQL walkthrough snippets."""
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if not clean:
        return True
    if is_index_or_toc_noise(text):
        return True
    if clean.endswith("?"):
        return True
    if _FAQ_PROMPT_RE.match(clean):
        return True
    if _PURE_POINTER_RE.match(clean):
        return True
    if _SHOW_ENGINES_KV_RE.search(clean):
        return True
    if _WALKTHROUGH_SQL_RE.search(clean):
        return True
    if re.match(r"^(?:Yes|No)[.,]\s+", clean):
        return True
    # Trailing unmatched closing paren/quote fragment like 'Storage Engine Architecture”).'
    if clean.endswith((").", "\").", "\u201d).")) and "(" not in clean:
        return True
    # Short bare Title-Case/noun-phrase headings lacking any finite predicate or numeric/negation cue
    words = re.findall(r"[A-Za-z0-9'-]+", clean)
    has_lowercase_participle = bool(re.search(r"\b[a-z]{3,}ed\b", clean))
    if (
        len(words) <= 6
        and not has_lowercase_participle
        and not _BARE_HEADING_VERB_RE.search(clean)
        and not _NUM_UNIT_RE.search(clean)
    ):
        return True
    return False


def split_propositional_sentences(text: str) -> List[str]:
    """Unwrap PDF hard line breaks into complete sentences before propositional comparison."""
    if not text or not text.strip():
        return []
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    sentences: List[str] = []

    for block in re.split(r"\n{2,}", normalized):
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        paragraphs: List[str] = []
        buf: List[str] = []
        for ln in lines:
            if _STRUCTURAL_END_HEADING_RE.match(ln):
                if buf:
                    paragraphs.append(" ".join(buf))
                    buf.clear()
                paragraphs.append(ln)
                continue
            if re.match(r"^(?:[-*\u2022\u25aa]|\d{1,3}[.)])\s+", ln):
                if buf:
                    paragraphs.append(" ".join(buf))
                    buf.clear()
                ln = re.sub(r"^(?:[-*\u2022\u25aa]|\d{1,3}[.)])\s+", "", ln).strip()
            if (
                buf
                and buf[-1].endswith("-")
                and len(buf[-1]) >= 3
                and buf[-1][-2].isalpha()
                and ln
                and ln[0].islower()
            ):
                buf[-1] = buf[-1][:-1] + ln
            else:
                buf.append(ln)
        if buf:
            paragraphs.append(" ".join(buf))

        for para in paragraphs:
            for sent in re.split(r"(?<=[.!?])\s+", para):
                s = re.sub(r"\s+", " ", sent).strip()
                if len(s) >= 15:
                    sentences.append(s)

    return sentences or ([text.strip()] if len(text.strip()) >= 15 else [])


# ---------------------------------------------------------------------------
# Scope & Qualifier Extraction
# ---------------------------------------------------------------------------

_SYSTEM_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("postgresql", re.compile(r"\b(?:postgresql|postgres)\b", re.IGNORECASE)),
    ("mysql", re.compile(r"\bmysql\b", re.IGNORECASE)),
    ("mariadb", re.compile(r"\bmariadb\b", re.IGNORECASE)),
    ("sqlite", re.compile(r"\bsqlite\b", re.IGNORECASE)),
    ("oracle", re.compile(r"\boracle\b", re.IGNORECASE)),
    ("sql_server", re.compile(r"\bsql\s+server\b", re.IGNORECASE)),
)

_ENGINE_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("innodb", re.compile(r"\binnodb\b", re.IGNORECASE)),
    ("myisam", re.compile(r"\bmyisam\b", re.IGNORECASE)),
    ("ndb", re.compile(r"\bndb(?:cluster|\s+cluster|\s+storage\s+engine)?\b", re.IGNORECASE)),
    ("memory", re.compile(r"\bmemory\s+(?:tables?|(?:storage\s+)?engine)\b|\bheap\s+tables?\b", re.IGNORECASE)),
    ("archive", re.compile(r"\barchive\s+(?:storage\s+)?engine\b", re.IGNORECASE)),
    ("federated", re.compile(r"\bfederated\s+(?:storage\s+)?engine\b|\bfederatedx?\b", re.IGNORECASE)),
    ("blackhole", re.compile(r"\bblackhole\b", re.IGNORECASE)),
    ("example", re.compile(r"\bexample\s+(?:storage\s+)?engine\b", re.IGNORECASE)),
    ("csv", re.compile(r"\bcsv\s+(?:storage\s+)?engine\b", re.IGNORECASE)),
)

_INDEX_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("spatial", re.compile(r"\bspatial\s+index(?:es|ing)?\b|\br-?tree\b", re.IGNORECASE)),
    ("fulltext", re.compile(r"\bfull[-\s]?text\s+index(?:es|ing)?\b", re.IGNORECASE)),
    ("hash", re.compile(r"\bhash\s+index(?:es|ing)?\b", re.IGNORECASE)),
    ("btree", re.compile(r"\bb[-\s]?tree\s+index(?:es|ing)?\b", re.IGNORECASE)),
    ("gin", re.compile(r"\bgin\s+index(?:es|ing)?\b", re.IGNORECASE)),
    ("gist", re.compile(r"\bgist\s+index(?:es|ing)?\b", re.IGNORECASE)),
    ("brin", re.compile(r"\bbrin\s+index(?:es|ing)?\b", re.IGNORECASE)),
)

_ISOLATION_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("read_uncommitted", re.compile(r"\bread[\s-]+uncommitted\b", re.IGNORECASE)),
    ("read_committed", re.compile(r"\bread[\s-]+committed\b", re.IGNORECASE)),
    ("repeatable_read", re.compile(r"\brepeatable[\s-]+read\b", re.IGNORECASE)),
    ("serializable", re.compile(r"\bserializable\b", re.IGNORECASE)),
)

_LOCK_MODE_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("auto_inc", re.compile(r"\bauto[-_\s]?inc(?:rement)?\s+locks?\b|\binnodb_autoinc_lock_mode\b", re.IGNORECASE)),
    ("advisory", re.compile(r"\badvisory\s+locks?\b", re.IGNORECASE)),
    ("metadata", re.compile(r"\bmetadata\s+locks?\b", re.IGNORECASE)),
    ("gap_next_key", re.compile(r"\b(?:gap|next[-\s]?key|insert\s+intention)\s+locks?\b", re.IGNORECASE)),
    ("predicate", re.compile(r"\bpredicate\s+locks?\b", re.IGNORECASE)),
)

_DEFAULT_ISOLATION_RE = re.compile(r"\bdefault(?:\s+transaction)?\s+isolation\s+level\b", re.IGNORECASE)
_SPECIFIC_ISO_SCOPE_RE = re.compile(
    r"\b(?:under|with|in|using|for|at|by|during)\s+(?:the\s+)?"
    r"(?:read[\s-]+uncommitted|read[\s-]+committed|repeatable[\s-]+read|serializable)\b"
    r"|\b(?:read[\s-]+uncommitted|read[\s-]+committed|repeatable[\s-]+read|serializable)\s+"
    r"(?:transactions?|isolation(?:\s+level)?)\b",
    re.IGNORECASE,
)
_ALL_ISO_LEVELS_RE = re.compile(r"\ball\s+(?:four\s+)?(?:sql\s+standard\s+)?isolation\s+levels\b", re.IGNORECASE)
_CONFIG_IDENT_RE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+){1,}\b")

_CONTEXT_MODE_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("hot_standby", re.compile(r"\bhot\s+standby\b", re.IGNORECASE)),
    ("group_replication", re.compile(r"\bgroup\s+replication\b", re.IGNORECASE)),
    ("logical_replication", re.compile(r"\blogical\s+replication\b", re.IGNORECASE)),
    ("streaming_replication", re.compile(r"\bstreaming\s+replication\b", re.IGNORECASE)),
    ("traditional_sql_mode", re.compile(r"\btraditional\s+sql\s+mode\b|\bsql_mode\b", re.IGNORECASE)),
    ("row_based_replication", re.compile(r"\brow[-\s]based\s+replication\b", re.IGNORECASE)),
    ("statement_based_replication", re.compile(r"\bstatement[-\s]based\s+replication\b", re.IGNORECASE)),
)

_VERSION_QUALIFIER_RE = re.compile(
    r"(?i)\b(?:prior\s+to|before|removed\s+in|deprecated\s+in|added\s+in|since|as\s+of)\s+"
    r"(?:mysql|postgresql|postgres|version)?\s*\d+(?:\.\d+)*"
)


def _match_set(text: str, patterns: Tuple[Tuple[str, re.Pattern[str]], ...]) -> Set[str]:
    return {name for name, pat in patterns if pat.search(text)}


def _first_match(text: str, patterns: Tuple[Tuple[str, re.Pattern[str]], ...]) -> Optional[str]:
    best_pos: Optional[int] = None
    best_name: Optional[str] = None
    for name, pat in patterns:
        m = pat.search(text)
        if m is not None and (best_pos is None or m.start() < best_pos):
            best_pos = m.start()
            best_name = name
    return best_name


def _infer_system_from_source(source: Any) -> Set[str]:
    if source is None:
        return set()
    parts = [
        str(_get_source_attr(source, "title") or _get_source_attr(source, "source_title") or ""),
        str(_get_source_attr(source, "original_filename") or _get_source_attr(source, "filename") or ""),
        str(_get_source_attr(source, "url") or _get_source_attr(source, "source_url") or ""),
    ]
    joined = " ".join(parts)
    inferred = _match_set(joined, _SYSTEM_PATTERNS)
    if not inferred and "refman" in joined.lower():
        inferred.add("mysql")
    # MySQL engines unambiguously imply mysql when system wasn't stated
    return inferred


def has_scope_or_qualifier_mismatch(
    text_a: str,
    text_b: str,
    source_a: Any = None,
    source_b: Any = None,
) -> bool:
    """Return True when two statements address non-comparable systems, engines, or scopes."""
    explicit_sys_a = _match_set(text_a, _SYSTEM_PATTERNS)
    explicit_sys_b = _match_set(text_b, _SYSTEM_PATTERNS)

    # Engine mentions imply MySQL when PostgreSQL isn't mentioned
    eng_a = _match_set(text_a, _ENGINE_PATTERNS)
    eng_b = _match_set(text_b, _ENGINE_PATTERNS)

    if explicit_sys_a and explicit_sys_b and not (explicit_sys_a & explicit_sys_b):
        return True
    first_sys_a = _first_match(text_a, _SYSTEM_PATTERNS)
    first_sys_b = _first_match(text_b, _SYSTEM_PATTERNS)
    if first_sys_a and first_sys_b and first_sys_a != first_sys_b:
        return True

    src_sys_a = _infer_system_from_source(source_a)
    src_sys_b = _infer_system_from_source(source_b)
    if src_sys_a and src_sys_b and not (src_sys_a & src_sys_b):
        return True

    # Explicit numeric versions (e.g., PostgreSQL 18.0 vs MySQL 8.4)
    num_vers_a = set(re.findall(r"\b(?:v(?:ersion)?\s*)?\d+(?:\.\d+)+\b", text_a.lower()))
    num_vers_b = set(re.findall(r"\b(?:v(?:ersion)?\s*)?\d+(?:\.\d+)+\b", text_b.lower()))
    if num_vers_a and num_vers_b and not (num_vers_a & num_vers_b):
        return True

    # Storage engines within MySQL (e.g. NDB vs InnoDB, MyISAM vs InnoDB)
    if eng_a and eng_b and not (eng_a & eng_b):
        return True
    first_eng_a = _first_match(text_a, _ENGINE_PATTERNS)
    first_eng_b = _first_match(text_b, _ENGINE_PATTERNS)
    if first_eng_a and first_eng_b and first_eng_a != first_eng_b:
        return True
    # Engine-scoped assertion (especially specialized MyISAM/NDB/MEMORY) vs engine-unscoped
    # cross-system or PostgreSQL assertion
    sys_a = explicit_sys_a | _infer_system_from_source(source_a) | ({"mysql"} if eng_a else set())
    sys_b = explicit_sys_b | _infer_system_from_source(source_b) | ({"mysql"} if eng_b else set())
    if sys_a and sys_b and not (sys_a & sys_b):
        return True

    # If one statement references a non-default specialized engine (ndb, myisam, memory, etc.)
    # that is absent from the other statement, avoid conflating distinct engines as a contradiction
    specialized_engines = {"ndb", "myisam", "memory", "archive", "federated", "csv"}
    if ((eng_a & specialized_engines) - eng_b) or ((eng_b & specialized_engines) - eng_a):
        return True

    # Specialized lock mechanisms (e.g. AUTO-INC lock, advisory lock, metadata lock) vs general locking
    lock_a = _match_set(text_a, _LOCK_MODE_PATTERNS)
    lock_b = _match_set(text_b, _LOCK_MODE_PATTERNS)
    if lock_a != lock_b:
        return True

    # Disjoint technical configuration parameter identifiers
    cfg_a = {c for c in _CONFIG_IDENT_RE.findall(text_a.lower()) if c not in {"row_level", "table_level", "read_only", "read_write"}}
    cfg_b = {c for c in _CONFIG_IDENT_RE.findall(text_b.lower()) if c not in {"row_level", "table_level", "read_only", "read_write"}}
    if cfg_a and cfg_b and not (cfg_a & cfg_b):
        return True

    # Index-type qualifiers (e.g., SPATIAL indexes exception vs general locking)
    idx_a = _match_set(text_a, _INDEX_PATTERNS)
    idx_b = _match_set(text_b, _INDEX_PATTERNS)
    if idx_a != idx_b and (idx_a - {"btree"} or idx_b - {"btree"}):
        return True

    # Distinct isolation levels & default-isolation-level properties
    iso_a = _match_set(text_a, _ISOLATION_PATTERNS)
    iso_b = _match_set(text_b, _ISOLATION_PATTERNS)
    def_a = bool(_DEFAULT_ISOLATION_RE.search(text_a))
    def_b = bool(_DEFAULT_ISOLATION_RE.search(text_b))
    if def_a != def_b:
        return True
    if not (def_a and def_b):
        if iso_a and iso_b and not (iso_a & iso_b):
            return True
        if (iso_a and not iso_b and _SPECIFIC_ISO_SCOPE_RE.search(text_a) and not _ALL_ISO_LEVELS_RE.search(text_b)):
            return True
        if (iso_b and not iso_a and _SPECIFIC_ISO_SCOPE_RE.search(text_b) and not _ALL_ISO_LEVELS_RE.search(text_a)):
            return True

    # Distinct operational/replication/SQL-mode contexts
    mode_a = _match_set(text_a, _CONTEXT_MODE_PATTERNS)
    mode_b = _match_set(text_b, _CONTEXT_MODE_PATTERNS)
    if mode_a != mode_b:
        return True

    # Explicit version/historical scoping present on only one statement or conflicting versions
    ver_a = {m.lower() for m in _VERSION_QUALIFIER_RE.findall(text_a)}
    ver_b = {m.lower() for m in _VERSION_QUALIFIER_RE.findall(text_b)}
    if ver_a != ver_b:
        return True

    return False


# ---------------------------------------------------------------------------
# Strict Subject-Predicate Contradiction Check
# ---------------------------------------------------------------------------

_STOP_WORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
    "has", "have", "had", "not", "does", "did", "can", "could", "will", "would",
    "should", "may", "might", "also", "more", "most", "some", "any", "all",
    "each", "every", "other", "such", "only", "when", "where", "which", "while",
    "into", "onto", "upon", "than", "then", "there", "these", "those", "they",
    "them", "their", "its", "been", "being", "about", "because", "however",
    "highly", "completely", "significantly", "substantially", "earlier", "later",
    "really", "actually", "chapter", "section", "table", "figure", "appendix", "page",
})

_NEGATION_RE = re.compile(
    r"\b(?:not|never|no|cannot|can't|doesn't|does\s+not|don't|do\s+not|"
    r"isn't|is\s+not|aren't|are\s+not|wasn't|was\s+not|won't|will\s+not|"
    r"unable\s+to|fails?\s+to|failed\s+to|lacks?)\b",
    re.IGNORECASE,
)

_REFUTATION_RE = re.compile(
    r"\b(?:contrary\s+to|in\s+contrast\s+to|however,?\s+not|refutes?|refuted|"
    r"disproves?|disproved|contradicts?|contradicted|debunks?|debunked|"
    r"incorrectly|false\s+that|unsupported)\b",
    re.IGNORECASE,
)

_ANTONYM_PAIRS = (
    ({"increase", "increases", "increased", "increasing", "higher", "more", "grows"},
     {"decrease", "decreases", "decreased", "decreasing", "lower", "less", "shrinks", "reduces", "reduced"}),
    ({"enable", "enables", "enabled", "enabling", "active", "activated", "allows", "allow", "supported", "supports"},
     {"disable", "disables", "disabled", "disabling", "inactive", "prohibited", "prevents", "prevent", "unsupported"}),
    ({"effective", "efficacy", "efficient", "reliable", "scalable", "beneficial", "favorable", "feasible", "superior", "improvement", "improved", "improves", "outperform", "outperforms", "outperformed", "faster"},
     {"ineffective", "ineffectiveness", "inefficient", "unreliable", "unscalable", "harmful", "unfavorable", "infeasible", "inferior", "failed", "failure", "worsened", "worsens", "underperform", "underperforms", "underperformed", "slower"}),
    ({"atomic", "atomically"}, {"non-atomic", "nonatomic", "not atomic", "not really atomic"}),
    ({"consistent", "consistency"}, {"inconsistent", "inconsistency"}),
    ({"true", "valid", "safe", "safety", "guaranteed", "possible"},
     {"false", "invalid", "unsafe", "toxic", "toxicity", "unguaranteed", "impossible"}),
    ({"achieve", "achieves", "achieved", "attain", "attains", "attained", "met"},
     {"fail", "fails", "failed", "missed"}),
)

_NUM_UNIT_RE = re.compile(
    r"(?<!\d)(\d+(?:\.\d+)?)\s*(%|(?:percent|ms|s|sec|seconds?|minutes?|hours?|days?|months?|years?|fold|cycles?|mg|ml|kg|kb|mb|gb|tb|mw|gw|kw|wh|kwh|mwh|hz|khz|mhz|ghz|meters?|patients?|connections?|threads?|rows?|bytes?)\b)",
    re.IGNORECASE,
)

_NEG_PREP_BOUNDARY_RE = re.compile(
    r"\b(?:at|during|under|with|when|where|for|while|because|unless|after|before)\b",
    re.IGNORECASE,
)
_AUX_FILLER_STEMS = frozenset({"be", "been", "being", "get", "gets", "got", "any", "ever", "yet", "longer", "really", "certai"})
_SUPPORT_ALIAS_STEMS = frozenset({"suppor", "provid", "offer", "allow", "enabl"})


def _stem_word(w: str) -> str:
    low = w.lower()
    if low.endswith("ies") and len(low) > 4:
        norm = low[:-3] + "y"
    elif re.search(r"(?:ch|sh|ss|zz|x|o)es$", low):
        norm = low[:-2]
    elif re.search(r"ings?$", low) and len(low) > 4:
        norm = re.sub(r"ings?$", "", low)
        if len(norm) == 2 and low[:-3] == norm:
            norm = norm + "e"
    elif re.search(r"eds?$", low) and len(low) > 3:
        norm = re.sub(r"eds?$", "", low)
        if len(norm) == 2:
            norm = norm + "e"
    elif low.endswith("s") and not low.endswith("ss") and len(low) > 3:
        norm = low[:-1]
    else:
        norm = low
    if len(norm) >= 5 and norm.endswith("e"):
        norm = norm[:-1]
    if len(norm) < 3 and not any(ch.isdigit() for ch in low):
        norm = low
    return norm[:6] if len(norm) > 6 else norm


def _content_stems(text: str) -> Set[str]:
    words = re.findall(r"\b(?:[a-z]{3,}|[a-z]+\d+|\d+[a-z]+)\b", text.lower())
    return {_stem_word(w) for w in words if w not in _STOP_WORDS}


def _has_aligned_negation_target(text_neg: str, affirm_stems: Set[str]) -> bool:
    """Confirm a negation cue directly governs a predicate/target present in the affirmative sentence."""
    for m in _NEGATION_RE.finditer(text_neg):
        # Ignore hypothetical/conditional antecedents (e.g. "If you did not make a deliberate decision, ...")
        last_punct = max(text_neg.rfind(ch, 0, m.start()) for ch in (".", ";", "!", "?"))
        clause_start = last_punct + 1 if last_punct >= 0 else 0
        pre_ctx = text_neg[clause_start:m.start()].strip().lower()
        if re.match(r"^(?:if|unless)\b", pre_ctx) and "," in text_neg[m.end():]:
            # Check negation isn't in a comma-separated clause preceding a main clause
            if text_neg.find(",", clause_start, m.start()) == -1:
                continue

        # Take immediate post-negation span up to clause delimiter
        clause_stop = len(text_neg)
        for ch in (".", ";", "!", "?", ","):
            pos = text_neg.find(ch, m.end())
            if pos != -1 and pos < clause_stop:
                clause_stop = pos
        after_raw = text_neg[m.end():clause_stop]

        prep_m = _NEG_PREP_BOUNDARY_RE.search(after_raw)
        verb_obj_span = after_raw[:prep_m.start()] if prep_m else after_raw
        words = re.findall(r"\b(?:[a-z]{3,}|[a-z]+\d+|\d+[a-z]+)\b", verb_obj_span.lower())
        ordered_stems = [_stem_word(w) for w in words if w not in _STOP_WORDS]
        ordered_stems = [st for st in ordered_stems if st not in _AUX_FILLER_STEMS]

        if not ordered_stems:
            # Passive or predicate-before-negation fallback (using full post-clause stems)
            words = re.findall(r"\b(?:[a-z]{3,}|[a-z]+\d+|\d+[a-z]+)\b", after_raw.lower())
            ordered_stems = [
                _stem_word(w) for w in words
                if w not in _STOP_WORDS and _stem_word(w) not in _AUX_FILLER_STEMS
            ]

        if not ordered_stems:
            continue

        head = ordered_stems[0]
        head_matches = (head in affirm_stems) or (
            head in _SUPPORT_ALIAS_STEMS and bool(_SUPPORT_ALIAS_STEMS & affirm_stems)
        )
        if head_matches:
            return True

    return False


def _has_antonym_conflict(text_a: str, text_b: str) -> bool:
    low_a = text_a.lower()
    low_b = text_b.lower()
    for group_1, group_2 in _ANTONYM_PAIRS:
        a_in_1 = any(re.search(rf"\b{re.escape(t)}\b", low_a) for t in group_1)
        b_in_2 = any(re.search(rf"\b{re.escape(t)}\b", low_b) for t in group_2)
        if a_in_1 and b_in_2:
            return True
        a_in_2 = any(re.search(rf"\b{re.escape(t)}\b", low_a) for t in group_2)
        b_in_1 = any(re.search(rf"\b{re.escape(t)}\b", low_b) for t in group_1)
        if a_in_2 and b_in_1:
            return True
    return False


def _has_numeric_unit_conflict(text_a: str, text_b: str) -> bool:
    nums_a = {(val, _norm_unit(unit)) for val, unit in _NUM_UNIT_RE.findall(text_a)}
    nums_b = {(val, _norm_unit(unit)) for val, unit in _NUM_UNIT_RE.findall(text_b)}
    for val_a, unit_a in nums_a:
        for val_b, unit_b in nums_b:
            if unit_a == unit_b and val_a != val_b:
                return True
    return False


def _norm_unit(unit: str) -> str:
    u = unit.lower()
    if u in {"%", "percent"}:
        return "%"
    if u in {"s", "sec", "second", "seconds"}:
        return "s"
    if u.endswith("s") and u not in {"ms"}:
        return u[:-1]
    return u


_ANAPHORIC_ALT_NEGATION_RE = re.compile(
    r"(?i)\b(?:some\s+other|other\s+(?:database\s+)?(?:products?|engines?|systems?|implementations?|vendors?|platforms?))"
    r"[^.?!]{0,90}\b(?:do|does|did|can|could|may|might|will|would)\s+not\s+"
    r"(?:support|provide|implement|offer|allow|use|enable)\s+(?:it|this|that|them|these|those)\b"
)


def verify_sentence_opposition(
    claim_text: str,
    candidate_sentence: str,
    *,
    claim_source: Any = None,
    passage_source: Any = None,
    min_overlap: float = 0.35,
) -> Tuple[bool, str]:
    """Verify whether ``candidate_sentence`` genuinely contradicts ``claim_text``.

    Requires:
    1. Neither text is a pure chapter/table pointer, FAQ prompt, or interactive SQL walkthrough.
    2. Compatible system, storage engine, lock mechanism, config option, index, isolation, mode, and version scope.
    3. Substantive subject/predicate alignment (``overlap >= min_overlap``).
    4. Explicit propositional opposition: aligned-target polarity/negation flip, explicit refutation,
       antonym flip, or matching-unit numeric contradiction.
    """
    if is_non_propositional_or_walkthrough(claim_text) or is_non_propositional_or_walkthrough(candidate_sentence):
        return False, "Non-propositional pointer, question, or walkthrough snippet"

    if has_scope_or_qualifier_mismatch(
        claim_text, candidate_sentence, source_a=claim_source, source_b=passage_source
    ):
        return False, "Scope or qualifier mismatch"

    # Guard against indefinite alternative-subject anaphoric negation ("Some other database products... do not support it.")
    if _ANAPHORIC_ALT_NEGATION_RE.search(claim_text) or _ANAPHORIC_ALT_NEGATION_RE.search(candidate_sentence):
        return False, "Anaphoric negation refers to unspecified alternative systems/engines"

    stems_a = _content_stems(claim_text)
    stems_b = _content_stems(candidate_sentence)
    min_stems = min(len(stems_a), len(stems_b))
    if min_stems < 2:
        return False, "Insufficient propositional content"

    neg_a = bool(_NEGATION_RE.search(claim_text))
    neg_b = bool(_NEGATION_RE.search(candidate_sentence))
    polarity_flip = neg_a != neg_b
    refutation = bool(_REFUTATION_RE.search(candidate_sentence))
    antonym = _has_antonym_conflict(claim_text, candidate_sentence)
    numeric = _has_numeric_unit_conflict(claim_text, candidate_sentence)

    if polarity_flip and not (refutation or antonym or numeric):
        neg_text = claim_text if neg_a else candidate_sentence
        affirm_stems = stems_b if neg_a else stems_a
        if not _has_aligned_negation_target(neg_text, affirm_stems):
            polarity_flip = False

    if not (polarity_flip or refutation or antonym or numeric):
        return False, "No propositional opposition detected"

    shared = stems_a & stems_b
    # Predicate antonyms or explicit refutation contribute conceptual subject-predicate alignment
    concept_bonus = 1 if (antonym or refutation) else 0
    overlap = (len(shared) + concept_bonus) / float(max(1, min_stems))
    compact_aligned = min_stems <= 4 and len(shared) >= 2 and overlap >= min_overlap
    antonym_aligned = (antonym or refutation) and len(shared) >= 2 and overlap >= min_overlap
    standard_aligned = len(shared) >= 3 and overlap >= min_overlap
    if not (compact_aligned or antonym_aligned or standard_aligned):
        return False, f"Weak subject alignment ({overlap:.2f}, shared={len(shared)})"

    reason_parts = []
    if polarity_flip:
        reason_parts.append("polarity opposition")
    if refutation:
        reason_parts.append("explicit refutation")
    if antonym:
        reason_parts.append("antonym conflict")
    if numeric:
        reason_parts.append("numeric conflict")
    return True, (
        f"Confirmed contradiction via {', '.join(reason_parts)} "
        f"on aligned terms ({', '.join(sorted(shared)[:4])})"
    )
