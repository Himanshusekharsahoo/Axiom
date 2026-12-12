"""Storm AI Document Text Extraction Service.

Provides format-specific extractors for PDF, DOCX, TXT, and Markdown files.
Performs text normalization, captures section and page provenance metadata,
and safely rejects scanned-only, empty, or unparseable files without arbitrary execution.
"""

import logging
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.core.exceptions import AppException

logger = logging.getLogger("storm_ai.extractors")


class DocumentExtractionError(AppException):
    """Exception raised when document text extraction fails or yields no extractable content."""

    def __init__(self, detail: str = "Failed to extract text from document"):
        super().__init__(
            status_code=422,
            detail=detail,
            error_code="EXTRACTION_FAILED",
        )


@dataclass
class ExtractedSection:
    """Represents a text segment with provenance metadata (e.g. page or section type)."""

    text: str
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ExtractedDocument:
    """Full extraction result containing normalized sections and aggregate statistics."""

    sections: List[ExtractedSection]
    total_characters: int
    format_type: str

    @property
    def full_text(self) -> str:
        return "\n\n".join(s.text for s in self.sections if s.text.strip())


def normalize_text(raw_text: str) -> str:
    """Normalize text removing null bytes, normalizing Unicode NFKC, and trimming whitespace."""
    if not raw_text:
        return ""
    # Remove null bytes and non-printable control characters except standard whitespace
    cleaned = "".join(ch for ch in raw_text if ch in "\n\r\t " or unicodedata.category(ch)[0] != "C")
    # Normalize Unicode characters (e.g. ligatures, full-width characters)
    normalized = unicodedata.normalize("NFKC", cleaned)
    # Standardize newline representations
    normalized = normalized.replace("\r\n", "\n").replace("\r", "\n")
    return normalized.strip()


class PDFExtractor:
    """Extracts text page-by-page from PDF documents using pypdf."""

    @staticmethod
    def extract(file_path: Path) -> ExtractedDocument:
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError

        sections: List[ExtractedSection] = []
        total_chars = 0

        try:
            reader = PdfReader(str(file_path))
            num_pages = len(reader.pages)

            if num_pages == 0:
                raise DocumentExtractionError("PDF document has 0 pages")

            for page_idx, page in enumerate(reader.pages):
                page_num = page_idx + 1
                try:
                    page_text = page.extract_text() or ""
                except Exception as page_err:
                    logger.warning("Error extracting text from PDF page %d: %s", page_num, page_err)
                    page_text = ""

                norm_text = normalize_text(page_text)
                if norm_text:
                    sections.append(
                        ExtractedSection(
                            text=norm_text,
                            metadata={"page_number": page_num, "total_pages": num_pages},
                        )
                    )
                    total_chars += len(norm_text)

        except (PdfReadError, Exception) as exc:
            if isinstance(exc, DocumentExtractionError):
                raise
            raise DocumentExtractionError(f"Failed to read PDF document: {exc}")

        if not sections or total_chars == 0:
            raise DocumentExtractionError(
                "PDF contains no extractable text. The file may be scanned, image-only, or password protected."
            )

        return ExtractedDocument(sections=sections, total_characters=total_chars, format_type="pdf")


class DOCXExtractor:
    """Extracts text from DOCX files including paragraphs and tables using python-docx."""

    @staticmethod
    def extract(file_path: Path) -> ExtractedDocument:
        import docx
        from docx.opc.exceptions import PackageNotFoundError

        sections: List[ExtractedSection] = []
        total_chars = 0

        try:
            doc = docx.Document(str(file_path))

            # 1. Extract paragraphs
            for p_idx, para in enumerate(doc.paragraphs):
                text = normalize_text(para.text)
                if text:
                    meta = {"section_type": "paragraph", "paragraph_index": p_idx}
                    if para.style and para.style.name:
                        meta["style"] = para.style.name
                    sections.append(ExtractedSection(text=text, metadata=meta))
                    total_chars += len(text)

            # 2. Extract tables
            for t_idx, table in enumerate(doc.tables):
                table_lines = []
                for row in table.rows:
                    row_cells = [normalize_text(cell.text) for cell in row.cells]
                    row_text = " | ".join(c for c in row_cells if c)
                    if row_text:
                        table_lines.append(row_text)

                if table_lines:
                    table_content = "\n".join(table_lines)
                    sections.append(
                        ExtractedSection(
                            text=table_content,
                            metadata={"section_type": "table", "table_index": t_idx},
                        )
                    )
                    total_chars += len(table_content)

        except (PackageNotFoundError, Exception) as exc:
            if isinstance(exc, DocumentExtractionError):
                raise
            raise DocumentExtractionError(f"Failed to read DOCX document: {exc}")

        if not sections or total_chars == 0:
            raise DocumentExtractionError("DOCX document contains no extractable text")

        return ExtractedDocument(sections=sections, total_characters=total_chars, format_type="docx")


class TextExtractor:
    """Extracts text from plain text (.txt) files supporting UTF-8 and fallback encodings."""

    @staticmethod
    def extract(file_path: Path) -> ExtractedDocument:
        raw_bytes = file_path.read_bytes()
        decoded_text = None

        for encoding in ("utf-8-sig", "utf-8", "latin-1", "cp1252"):
            try:
                decoded_text = raw_bytes.decode(encoding)
                break
            except (UnicodeDecodeError, LookupError):
                continue

        if decoded_text is None:
            raise DocumentExtractionError("Unable to decode plain text document using standard encodings")

        norm_text = normalize_text(decoded_text)
        if not norm_text:
            raise DocumentExtractionError("Plain text document is empty")

        sections = [
            ExtractedSection(
                text=norm_text,
                metadata={"section_type": "document"},
            )
        ]
        return ExtractedDocument(sections=sections, total_characters=len(norm_text), format_type="txt")


class MarkdownExtractor:
    """Extracts text and section structure from Markdown (.md) documents."""

    @staticmethod
    def extract(file_path: Path) -> ExtractedDocument:
        raw_bytes = file_path.read_bytes()
        try:
            decoded_text = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError:
            decoded_text = raw_bytes.decode("latin-1", errors="replace")

        norm_text = normalize_text(decoded_text)
        if not norm_text:
            raise DocumentExtractionError("Markdown document is empty")

        # Split into logical sections by Markdown headings
        lines = norm_text.split("\n")
        sections: List[ExtractedSection] = []
        current_heading = "Introduction"
        current_lines: List[str] = []

        for line in lines:
            if line.startswith("#"):
                if current_lines:
                    sec_text = "\n".join(current_lines).strip()
                    if sec_text:
                        sections.append(
                            ExtractedSection(
                                text=sec_text,
                                metadata={"section_type": "markdown_section", "heading": current_heading},
                            )
                        )
                    current_lines = []
                current_heading = line.lstrip("#").strip()
                current_lines.append(line)
            else:
                current_lines.append(line)

        if current_lines:
            sec_text = "\n".join(current_lines).strip()
            if sec_text:
                sections.append(
                    ExtractedSection(
                        text=sec_text,
                        metadata={"section_type": "markdown_section", "heading": current_heading},
                    )
                )

        if not sections:
            sections = [ExtractedSection(text=norm_text, metadata={"section_type": "markdown_body"})]

        total_chars = sum(len(s.text) for s in sections)
        return ExtractedDocument(sections=sections, total_characters=total_chars, format_type="md")


def extract_document_text(file_path: Path, file_type: str) -> ExtractedDocument:
    """Format dispatcher routing document files to their respective extractors."""
    ft = file_type.lower().strip()
    if not ft.startswith("."):
        ft = f".{ft}"

    if ft == ".pdf":
        return PDFExtractor.extract(file_path)
    elif ft == ".docx":
        return DOCXExtractor.extract(file_path)
    elif ft == ".txt":
        return TextExtractor.extract(file_path)
    elif ft in (".md", ".markdown"):
        return MarkdownExtractor.extract(file_path)
    else:
        raise DocumentExtractionError(f"Unsupported file type for text extraction: '{file_type}'")
