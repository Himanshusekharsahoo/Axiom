"""Storm AI Secure Document Storage Service.

Provides workspace-isolated, atomic file storage with path traversal protection,
cryptographic SHA-256 checksum generation, MIME/magic-byte content validation,
and configurable file size enforcement.
"""

import hashlib
import logging
import os
import re
import uuid
import zipfile
from pathlib import Path
from typing import BinaryIO, Optional, Set, Tuple

from app.core.config import settings
from app.core.exceptions import AppException, SecurityError, ValidationError

logger = logging.getLogger("storm_ai.storage")

ALLOWED_EXTENSIONS: Set[str] = {".pdf", ".docx", ".txt", ".md"}
PDF_MAGIC: bytes = b"%PDF-"
DOCX_ZIP_MAGIC: bytes = b"PK\x03\x04"


class PayloadTooLargeError(AppException):
    """File size exceeds the configured maximum limit."""

    def __init__(self, detail: str = "File size exceeds the allowed limit"):
        super().__init__(
            status_code=413,
            detail=detail,
            error_code="PAYLOAD_TOO_LARGE",
        )


class UnsupportedMediaTypeError(AppException):
    """File format or content is not supported or does not match extension."""

    def __init__(self, detail: str = "Unsupported file type or format"):
        super().__init__(
            status_code=415,
            detail=detail,
            error_code="UNSUPPORTED_MEDIA_TYPE",
        )


def sanitize_filename(filename: str) -> str:
    """Sanitize user-supplied filename to prevent path traversal and shell injection."""
    if not filename:
        return "unnamed_document"
    # Remove directory separators and path traversal sequences
    cleaned = filename.replace("\\", "/").split("/")[-1]
    # Remove null bytes and non-printable characters
    cleaned = re.sub(r"[\x00-\x1f\x7f]", "", cleaned)
    # Strip dangerous characters
    cleaned = re.sub(r"[^\w\.\-\_ ]", "_", cleaned).strip()
    return cleaned[:255] if cleaned else "document"


def validate_file_content(content_preview: bytes, extension: str) -> None:
    """Validate that the binary header/content matches the stated file extension."""
    ext = extension.lower()
    if ext == ".pdf":
        if not content_preview.startswith(PDF_MAGIC):
            raise UnsupportedMediaTypeError("File extension is .pdf but content is not a valid PDF document (missing %PDF- header)")
    elif ext == ".docx":
        if not content_preview.startswith(DOCX_ZIP_MAGIC):
            raise UnsupportedMediaTypeError("File extension is .docx but content is not a valid ZIP/Office document container")
    elif ext in (".txt", ".md"):
        # Ensure it is not a binary executable or archive
        if b"\x00" in content_preview[:1024]:
            raise UnsupportedMediaTypeError(f"File extension is {ext} but content contains binary null bytes")
    else:
        raise UnsupportedMediaTypeError(f"Extension '{ext}' is not among allowed extensions: {sorted(ALLOWED_EXTENSIONS)}")


class DocumentStorageService:
    """Secure, workspace-scoped local storage service for raw document files."""

    @classmethod
    def get_base_dir(cls) -> Path:
        """Return the resolved root document storage directory."""
        base_dir = Path(settings.DOCUMENT_STORAGE_DIR).resolve()
        base_dir.mkdir(parents=True, exist_ok=True)
        return base_dir

    @classmethod
    def get_workspace_dir(cls, workspace_id: uuid.UUID, project_id: uuid.UUID) -> Path:
        """Get and create the workspace/project-scoped storage directory with containment verification."""
        base_dir = cls.get_base_dir()
        target_dir = (base_dir / str(workspace_id) / str(project_id)).resolve()

        # Enforce strict path containment
        try:
            target_dir.relative_to(base_dir)
        except ValueError:
            raise SecurityError(f"Storage path containment violation: {target_dir}")

        target_dir.mkdir(parents=True, exist_ok=True)
        return target_dir

    @classmethod
    def get_canonical_s3_key(
        cls,
        workspace_id: uuid.UUID,
        project_id: uuid.UUID,
        document_id: uuid.UUID,
        extension: str,
    ) -> str:
        """Generate canonical S3/storage key for durable document references."""
        ext = extension.lower() if extension.startswith(".") else f".{extension.lower()}"
        return f"documents/{workspace_id}/{project_id}/{document_id}{ext}"

    @classmethod
    def get_canonical_artifact_s3_key(
        cls,
        workspace_id: uuid.UUID,
        job_id: uuid.UUID,
        attempt_id: uuid.UUID,
        file_name: str,
    ) -> str:
        """E2-R05: Generate attempt-scoped canonical S3 key for research artifacts.

        Path: artifacts/{workspace_id}/{job_id}/{attempt_id}/{file_name}

        Including attempt_id ensures artifacts from different execution attempts
        of the same job never collide on storage path.
        """
        return f"artifacts/{workspace_id}/{job_id}/{attempt_id}/{file_name}"

    @classmethod
    def resolve_artifact_path(
        cls,
        workspace_id: uuid.UUID,
        job_id: uuid.UUID,
        attempt_id: uuid.UUID,
        file_name: str,
    ) -> Path:
        """E2-R05: Resolve and verify containment of an existing attempt-scoped artifact file."""
        base_dir = cls.get_base_dir()
        target_dir = (base_dir / str(workspace_id) / str(job_id) / str(attempt_id)).resolve()

        try:
            target_dir.relative_to(base_dir)
        except ValueError:
            raise SecurityError(f"Storage path containment violation: {target_dir}")

        file_path = (target_dir / file_name).resolve()
        try:
            file_path.relative_to(base_dir)
        except ValueError:
            raise SecurityError(f"Resolved artifact path escape: {file_path}")

        if not file_path.is_file():
            raise ValidationError(f"Artifact file not found on storage: {file_name}")

        return file_path

    @classmethod
    def save_document_stream(
        cls,
        stream: BinaryIO,
        workspace_id: uuid.UUID,
        project_id: uuid.UUID,
        document_id: uuid.UUID,
        original_filename: str,
        max_bytes: Optional[int] = None,
    ) -> Tuple[str, Path, str, int]:
        """Save a binary file stream atomically with validation, size limits, and SHA-256 computation.

        Returns:
            Tuple[s3_key, local_path, sha256_checksum, total_bytes]
        Raises:
            ValidationError, PayloadTooLargeError, UnsupportedMediaTypeError, SecurityError
        """
        max_size = max_bytes or settings.DOCUMENT_MAX_FILE_SIZE_BYTES
        sanitized_name = sanitize_filename(original_filename)
        ext = Path(sanitized_name).suffix.lower()

        if not ext or ext not in ALLOWED_EXTENSIONS:
            raise UnsupportedMediaTypeError(
                f"File extension '{ext}' is not supported. Supported extensions: {sorted(ALLOWED_EXTENSIONS)}"
            )

        target_dir = cls.get_workspace_dir(workspace_id, project_id)
        final_filename = f"{document_id}{ext}"
        final_path = (target_dir / final_filename).resolve()

        # Verify containment of final target path
        base_dir = cls.get_base_dir()
        try:
            final_path.relative_to(base_dir)
        except ValueError:
            raise SecurityError(f"Storage path escape attempt: {final_path}")

        temp_filename = f"{document_id}_{uuid.uuid4().hex[:8]}.tmp"
        temp_path = (target_dir / temp_filename).resolve()

        sha256_hash = hashlib.sha256()
        total_bytes = 0
        preview_bytes = b""
        chunk_size = 64 * 1024  # 64 KB chunks

        try:
            with open(temp_path, "wb") as f_out:
                while True:
                    chunk = stream.read(chunk_size)
                    if not chunk:
                        break

                    total_bytes += len(chunk)
                    if total_bytes > max_size:
                        raise PayloadTooLargeError(
                            f"File size exceeds maximum allowed limit of {max_size / (1024 * 1024):.1f} MB"
                        )

                    if len(preview_bytes) < 4096:
                        preview_bytes += chunk[: 4096 - len(preview_bytes)]

                    sha256_hash.update(chunk)
                    f_out.write(chunk)

            if total_bytes == 0:
                raise ValidationError("Uploaded file is completely empty (0 bytes)")

            # Validate magic bytes / file structure
            validate_file_content(preview_bytes, ext)

            # Additional DOCX validation: ensure zip structure contains word/document.xml
            if ext == ".docx":
                try:
                    with zipfile.ZipFile(temp_path, "r") as zf:
                        names = zf.namelist()
                        if not any("word/document.xml" in n for n in names):
                            raise UnsupportedMediaTypeError("DOCX file is corrupted or missing word/document.xml")
                except zipfile.BadZipFile:
                    raise UnsupportedMediaTypeError("DOCX file is corrupted or not a valid zip archive")

            # Atomic move from temp to final destination
            os.replace(temp_path, final_path)
            logger.info(
                "Document %s saved successfully: size=%d bytes, sha256=%s",
                document_id,
                total_bytes,
                sha256_hash.hexdigest(),
            )

        except Exception:
            # Clean up temp file on failure
            if temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError:
                    pass
            raise

        s3_key = cls.get_canonical_s3_key(workspace_id, project_id, document_id, ext)
        return s3_key, final_path, sha256_hash.hexdigest(), total_bytes

    @classmethod
    def resolve_document_path(
        cls,
        workspace_id: uuid.UUID,
        project_id: uuid.UUID,
        document_id: uuid.UUID,
        extension: str,
    ) -> Path:
        """Resolve and verify containment of an existing stored document file."""
        target_dir = cls.get_workspace_dir(workspace_id, project_id)
        ext = extension.lower() if extension.startswith(".") else f".{extension.lower()}"
        file_path = (target_dir / f"{document_id}{ext}").resolve()

        base_dir = cls.get_base_dir()
        try:
            file_path.relative_to(base_dir)
        except ValueError:
            raise SecurityError(f"Resolved path escape: {file_path}")

        if not file_path.is_file():
            raise ValidationError(f"Document file not found on storage: {document_id}")

        return file_path

    @classmethod
    def resolve_existing_document_path(
        cls,
        workspace_id: uuid.UUID,
        project_id: uuid.UUID,
        document_id: uuid.UUID,
        extension: str,
    ) -> Optional[Path]:
        """Resolve an existing document without creating directories (safe for dry-run checks)."""
        base_dir = Path(settings.DOCUMENT_STORAGE_DIR).resolve()
        ext = extension.lower() if extension.startswith(".") else f".{extension.lower()}"
        file_path = (base_dir / str(workspace_id) / str(project_id) / f"{document_id}{ext}").resolve()
        try:
            file_path.relative_to(base_dir)
        except ValueError as exc:
            raise SecurityError("Resolved document path is outside the configured storage root") from exc
        return file_path if file_path.is_file() else None

    @classmethod
    def delete_document_file(
        cls,
        workspace_id: uuid.UUID,
        project_id: uuid.UUID,
        document_id: uuid.UUID,
        extension: str,
    ) -> bool:
        """Safely delete a stored document file scoped strictly to the workspace."""
        try:
            file_path = cls.resolve_document_path(workspace_id, project_id, document_id, extension)
            if file_path.exists():
                file_path.unlink()
                logger.info("Deleted document file: %s", file_path)
                return True
        except Exception as err:
            logger.warning("Could not delete document file for %s: %s", document_id, err)
        return False
