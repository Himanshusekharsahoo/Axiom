"""Fail-closed physical cleanup for database-authorized document targets."""

from __future__ import annotations

import ctypes
import errno
import hashlib
import os
import re
import stat
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal, Optional

from app.core.config import settings


CleanupOutcome = Literal["removed", "already_absent"]
_ALLOWED_TYPES = {"pdf", "docx", "txt", "md"}
_CHECKSUM = re.compile(r"^[0-9a-f]{64}$")


class DocumentCleanupError(RuntimeError):
    """A non-secret cleanup failure that maps to the A1 safe failure codes."""

    def __init__(self, failure_code: str, message: str) -> None:
        super().__init__(message)
        self.failure_code = failure_code


@dataclass(frozen=True)
class CleanupTarget:
    operation_id: uuid.UUID
    workspace_id: uuid.UUID
    project_id: uuid.UUID
    document_id: uuid.UUID
    file_type: str
    storage_key: str
    sha256_checksum: str

    @classmethod
    def from_claim(cls, value: object) -> "CleanupTarget":
        if not isinstance(value, dict):
            raise DocumentCleanupError("identity_mismatch", "Cleanup claim did not return target metadata")
        try:
            target = cls(
                operation_id=uuid.UUID(str(value["id"])),
                workspace_id=uuid.UUID(str(value["workspace_id"])),
                project_id=uuid.UUID(str(value["project_id"])),
                document_id=uuid.UUID(str(value["document_id"])),
                file_type=str(value["file_type"]),
                storage_key=str(value["storage_key"]),
                sha256_checksum=str(value["sha256_checksum"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise DocumentCleanupError("identity_mismatch", "Cleanup claim metadata is incomplete") from exc
        expected_key = (
            f"documents/{target.workspace_id}/{target.project_id}/"
            f"{target.document_id}.{target.file_type}"
        )
        if (
            target.file_type not in _ALLOWED_TYPES
            or target.storage_key != expected_key
            or not _CHECKSUM.fullmatch(target.sha256_checksum)
        ):
            raise DocumentCleanupError("unsafe_target", "Cleanup target does not match the canonical storage contract")
        return target


class DocumentCleanupStorage:
    """Resolve one canonical key and remove only the verified file object."""

    @staticmethod
    def is_supported() -> bool:
        """Return whether this runtime exposes the secure deletion primitives."""
        if os.name == "nt":
            return hasattr(ctypes, "WinDLL") and hasattr(os, "open_osfhandle")
        required = ("O_DIRECTORY", "O_NOFOLLOW")
        if os.name != "posix" or any(not hasattr(os, name) for name in required):
            return False
        return (
            os.link in getattr(os, "supports_dir_fd", set())
            and os.stat in getattr(os, "supports_dir_fd", set())
            and os.unlink in getattr(os, "supports_dir_fd", set())
            and os.link in getattr(os, "supports_follow_symlinks", set())
        )

    @staticmethod
    def _is_reparse_or_link(info: os.stat_result) -> bool:
        if stat.S_ISLNK(info.st_mode):
            return True
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        return bool(getattr(info, "st_file_attributes", 0) & reparse)

    @classmethod
    def _trusted_parent(cls, target: CleanupTarget) -> tuple[Path, str]:
        configured_root = Path(settings.DOCUMENT_STORAGE_DIR).absolute()
        current = Path(configured_root.anchor)
        for part in configured_root.parts[1:]:
            current = current / part
            try:
                info = os.lstat(current)
            except FileNotFoundError as exc:
                raise DocumentCleanupError("temporary_io", "Configured document storage root is unavailable") from exc
            except PermissionError as exc:
                raise DocumentCleanupError("permission_denied", "Configured document storage root access was denied") from exc
            except OSError as exc:
                raise DocumentCleanupError("temporary_io", "Configured document storage root could not be inspected") from exc
            if cls._is_reparse_or_link(info) or not stat.S_ISDIR(info.st_mode):
                raise DocumentCleanupError("unsafe_target", "Configured document storage root contains an unsafe component")
            if os.name != "nt" and info.st_mode & 0o022:
                raise DocumentCleanupError("unsafe_target", "Document storage path is writable by another local account")

        parent = configured_root / str(target.workspace_id) / str(target.project_id)
        for directory in (parent.parent, parent):
            try:
                info = os.lstat(directory)
            except FileNotFoundError:
                # A missing workspace/project directory proves this canonical
                # target is absent, provided the configured root was verified.
                return parent, f"{target.document_id}.{target.file_type}"
            except PermissionError as exc:
                raise DocumentCleanupError("permission_denied", "Document storage directory access was denied") from exc
            except OSError as exc:
                raise DocumentCleanupError("temporary_io", "Document storage directory could not be inspected") from exc
            if cls._is_reparse_or_link(info) or not stat.S_ISDIR(info.st_mode):
                raise DocumentCleanupError("unsafe_target", "Document storage parent is not a trusted directory")
            if os.name != "nt" and info.st_mode & 0o022:
                raise DocumentCleanupError("unsafe_target", "Document storage parent is writable by another local account")

        try:
            parent.resolve(strict=True).relative_to(configured_root.resolve(strict=True))
        except (OSError, ValueError) as exc:
            raise DocumentCleanupError("unsafe_target", "Document storage target escapes the configured root") from exc
        return parent, f"{target.document_id}.{target.file_type}"

    @classmethod
    def remove_verified_target(
        cls, target: CleanupTarget, heartbeat: Optional[Callable[[], None]] = None
    ) -> CleanupOutcome:
        parent, filename = cls._trusted_parent(target)
        try:
            parent_info = os.lstat(parent)
        except FileNotFoundError:
            return "already_absent"
        except PermissionError as exc:
            raise DocumentCleanupError("permission_denied", "Document storage directory access was denied") from exc
        except OSError as exc:
            raise DocumentCleanupError("temporary_io", "Document storage directory could not be inspected") from exc
        if cls._is_reparse_or_link(parent_info) or not stat.S_ISDIR(parent_info.st_mode):
            raise DocumentCleanupError("unsafe_target", "Document storage parent is not a trusted directory")
        path = parent / filename
        if os.name == "nt":
            return cls._remove_windows_handle(path, target.sha256_checksum, heartbeat)
        return cls._remove_posix_at(parent, filename, target.sha256_checksum, target.operation_id, heartbeat)

    @classmethod
    def _remove_posix_at(
        cls, parent: Path, filename: str, expected_digest: str, operation_id: uuid.UUID,
        heartbeat: Optional[Callable[[], None]],
    ) -> CleanupOutcome:
        if not hasattr(os, "O_DIRECTORY") or not hasattr(os, "O_NOFOLLOW"):
            raise DocumentCleanupError("unsafe_target", "Platform cannot securely pin document storage directories")
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        root = Path(settings.DOCUMENT_STORAGE_DIR).absolute()
        opened_directories: list[int] = []
        try:
            directory_fd = os.open(root.anchor, flags)
            opened_directories.append(directory_fd)
            # Resolve every configured-root component relative to an already
            # opened directory descriptor; this avoids following swapped links.
            for component in root.parts[1:]:
                directory_fd = os.open(component, flags, dir_fd=directory_fd)
                opened_directories.append(directory_fd)
            for component in parent.relative_to(root).parts:
                try:
                    directory_fd = os.open(component, flags, dir_fd=directory_fd)
                    opened_directories.append(directory_fd)
                except FileNotFoundError:
                    for opened_fd in reversed(opened_directories):
                        os.close(opened_fd)
                    return "already_absent"
        except PermissionError as exc:
            for opened_fd in reversed(opened_directories):
                try:
                    os.close(opened_fd)
                except OSError:
                    pass
            raise DocumentCleanupError("permission_denied", "Document storage directory access was denied") from exc
        except OSError as exc:
            for opened_fd in reversed(opened_directories):
                try:
                    os.close(opened_fd)
                except OSError:
                    pass
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise DocumentCleanupError("unsafe_target", "Document storage path contains a link or non-directory") from exc
            raise DocumentCleanupError("temporary_io", "Document storage directory could not be opened") from exc

        directory_fd = opened_directories[-1]

        # A deterministic operation-bound name makes an interrupted isolation recoverable.
        quarantine = f".axiom-cleanup-{operation_id.hex}.pending"
        moved = False
        try:
            try:
                quarantined = os.stat(quarantine, dir_fd=directory_fd, follow_symlinks=False)
                quarantine_exists = True
            except FileNotFoundError:
                quarantined = None
                quarantine_exists = False
            try:
                before = os.stat(filename, dir_fd=directory_fd, follow_symlinks=False)
                canonical_exists = True
            except FileNotFoundError:
                before = None
                canonical_exists = False
            except PermissionError as exc:
                raise DocumentCleanupError("permission_denied", "Document target access was denied") from exc
            except OSError as exc:
                raise DocumentCleanupError("temporary_io", "Document target could not be inspected") from exc
            if quarantine_exists and canonical_exists:
                # A prior attempt may have stopped after creating the hard link
                # but before removing the canonical name. Accept only the exact
                # same inode; two different files are an ambiguous unsafe state.
                if (quarantined.st_dev, quarantined.st_ino) != (before.st_dev, before.st_ino):
                    raise DocumentCleanupError("unsafe_target", "Canonical and operation quarantine targets differ")
                if cls._is_reparse_or_link(quarantined) or not stat.S_ISREG(quarantined.st_mode):
                    raise DocumentCleanupError("unsafe_target", "Operation quarantine is not a regular non-link file")
                os.unlink(filename, dir_fd=directory_fd)
                canonical_exists = False
            if not quarantine_exists and not canonical_exists:
                return "already_absent"
            if quarantine_exists:
                before = quarantined
                moved = True
            if cls._is_reparse_or_link(before) or not stat.S_ISREG(before.st_mode):
                raise DocumentCleanupError("unsafe_target", "Cleanup or quarantine target is not a regular non-link file")
            if heartbeat:
                heartbeat()

            if not quarantine_exists:
                try:
                    # link() creates the operation-bound quarantine name atomically
                    # without replacing an existing entry. This avoids rename's
                    # destination-overwrite behavior if another executor races.
                    os.link(
                        filename, quarantine, src_dir_fd=directory_fd,
                        dst_dir_fd=directory_fd, follow_symlinks=False,
                    )
                    moved = True
                    linked = os.stat(quarantine, dir_fd=directory_fd, follow_symlinks=False)
                    current_canonical = os.stat(filename, dir_fd=directory_fd, follow_symlinks=False)
                    if (linked.st_dev, linked.st_ino) != (current_canonical.st_dev, current_canonical.st_ino):
                        raise DocumentCleanupError("unsafe_target", "Canonical target changed during quarantine")
                    os.unlink(filename, dir_fd=directory_fd)
                    moved = True
                except FileExistsError:
                    # A concurrent execution may have created our exact operation
                    # quarantine. Continue only if both names identify one inode.
                    try:
                        quarantined = os.stat(quarantine, dir_fd=directory_fd, follow_symlinks=False)
                        current_canonical = os.stat(filename, dir_fd=directory_fd, follow_symlinks=False)
                    except FileNotFoundError:
                        raise DocumentCleanupError("unsafe_target", "Concurrent quarantine state is incomplete")
                    if (quarantined.st_dev, quarantined.st_ino) != (current_canonical.st_dev, current_canonical.st_ino):
                        raise DocumentCleanupError("unsafe_target", "Concurrent quarantine target differs")
                    os.unlink(filename, dir_fd=directory_fd)
                    before = quarantined
                    moved = True
                except FileNotFoundError:
                    try:
                        quarantined = os.stat(quarantine, dir_fd=directory_fd, follow_symlinks=False)
                        if cls._is_reparse_or_link(quarantined) or not stat.S_ISREG(quarantined.st_mode):
                            raise DocumentCleanupError("unsafe_target", "Interrupted quarantine is not a regular file")
                        moved = True
                        before = quarantined
                    except FileNotFoundError:
                        try:
                            os.stat(filename, dir_fd=directory_fd, follow_symlinks=False)
                        except FileNotFoundError:
                            return "already_absent"
                        raise DocumentCleanupError("temporary_io", "Document target changed during cleanup")
                except PermissionError as exc:
                    raise DocumentCleanupError("permission_denied", "Document target could not be moved for verification") from exc
                except OSError as exc:
                    raise DocumentCleanupError("temporary_io", "Document target could not be isolated for verification") from exc

            try:
                isolated = os.stat(quarantine, dir_fd=directory_fd, follow_symlinks=False)
                if cls._is_reparse_or_link(isolated) or not stat.S_ISREG(isolated.st_mode):
                    raise DocumentCleanupError("unsafe_target", "Isolated cleanup target is not a regular file")
                file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                file_fd = os.open(quarantine, file_flags, dir_fd=directory_fd)
                try:
                    opened = os.fstat(file_fd)
                    if (opened.st_dev, opened.st_ino) != (isolated.st_dev, isolated.st_ino):
                        raise DocumentCleanupError("unsafe_target", "Cleanup target changed during secure open")
                    digest = hashlib.sha256()
                    while True:
                        chunk = os.read(file_fd, 1024 * 1024)
                        if not chunk:
                            break
                        digest.update(chunk)
                        if heartbeat:
                            heartbeat()
                finally:
                    os.close(file_fd)
                if digest.hexdigest() != expected_digest:
                    raise DocumentCleanupError("identity_mismatch", "Stored file checksum does not match cleanup ownership")

                try:
                    os.stat(filename, dir_fd=directory_fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise DocumentCleanupError("unsafe_target", "Canonical target was replaced during cleanup")
                current = os.stat(quarantine, dir_fd=directory_fd, follow_symlinks=False)
                if (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino):
                    raise DocumentCleanupError("unsafe_target", "Isolated cleanup target identity changed")
                if heartbeat:
                    heartbeat()
                os.unlink(quarantine, dir_fd=directory_fd)
                moved = False
                try:
                    os.stat(quarantine, dir_fd=directory_fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise DocumentCleanupError("unsafe_target", "Operation quarantine was recreated during cleanup")
                try:
                    os.stat(filename, dir_fd=directory_fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise DocumentCleanupError("unsafe_target", "Canonical target was recreated during cleanup")
                return "removed"
            except DocumentCleanupError:
                raise
            except PermissionError as exc:
                raise DocumentCleanupError("permission_denied", "Document cleanup permission was denied") from exc
            except OSError as exc:
                raise DocumentCleanupError("temporary_io", "Document cleanup encountered a temporary I/O failure") from exc
            finally:
                if moved:
                    # Preserve an unverified file. Restore only when the original
                    # canonical name is still absent; never overwrite a replacement.
                    try:
                        os.stat(filename, dir_fd=directory_fd, follow_symlinks=False)
                    except FileNotFoundError:
                        try:
                            # Restore without replacing a canonical file created
                            # after isolation. Link-then-unlink is no-replace.
                            os.link(
                                quarantine, filename, src_dir_fd=directory_fd,
                                dst_dir_fd=directory_fd, follow_symlinks=False,
                            )
                            restored = os.stat(filename, dir_fd=directory_fd, follow_symlinks=False)
                            isolated_now = os.stat(quarantine, dir_fd=directory_fd, follow_symlinks=False)
                            if (restored.st_dev, restored.st_ino) == (isolated_now.st_dev, isolated_now.st_ino):
                                os.unlink(quarantine, dir_fd=directory_fd)
                                moved = False
                        except OSError:
                            # Leave the deterministic quarantine in place for a
                            # later authorized retry; never overwrite a replacement.
                            pass
        finally:
            for opened_fd in reversed(opened_directories):
                try:
                    os.close(opened_fd)
                except OSError:
                    pass

    @staticmethod
    def _remove_windows_handle(
        path: Path, expected_digest: str, heartbeat: Optional[Callable[[], None]] = None
    ) -> CleanupOutcome:
        """Use an exclusive non-following handle and delete that exact file object."""
        if os.name != "nt":
            raise DocumentCleanupError("unsafe_target", "Windows handle cleanup is unavailable")
        import msvcrt

        class FileTime(ctypes.Structure):
            _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]

        class FileInfo(ctypes.Structure):
            _fields_ = [
                ("dwFileAttributes", ctypes.c_uint32), ("ftCreationTime", FileTime),
                ("ftLastAccessTime", FileTime), ("ftLastWriteTime", FileTime),
                ("dwVolumeSerialNumber", ctypes.c_uint32), ("nFileSizeHigh", ctypes.c_uint32),
                ("nFileSizeLow", ctypes.c_uint32), ("nNumberOfLinks", ctypes.c_uint32),
                ("nFileIndexHigh", ctypes.c_uint32), ("nFileIndexLow", ctypes.c_uint32),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.restype = ctypes.c_void_p
        kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                       ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
        kernel.GetFileInformationByHandle.argtypes = [ctypes.c_void_p, ctypes.POINTER(FileInfo)]
        kernel.GetFileInformationByHandle.restype = ctypes.c_int
        kernel.GetFileType.argtypes = [ctypes.c_void_p]
        kernel.GetFileType.restype = ctypes.c_uint32
        kernel.GetFileAttributesW.argtypes = [ctypes.c_wchar_p]
        kernel.GetFileAttributesW.restype = ctypes.c_uint32
        kernel.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                                    ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
        kernel.ReadFile.restype = ctypes.c_int
        kernel.SetFileInformationByHandle.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                                      ctypes.c_void_p, ctypes.c_uint32]
        kernel.SetFileInformationByHandle.restype = ctypes.c_int
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.CloseHandle.restype = ctypes.c_int
        invalid = ctypes.c_void_p(-1).value
        directory_handles = []
        handle = None
        fd = -1
        try:
            # Pin the configured root and both tenant directories against
            # reparse-point replacement, rename, or new directory writers.
            root = path.parent.parent.parent
            for directory in (root, root / path.parent.parent.name, path.parent):
                directory_handle = kernel.CreateFileW(
                    str(directory), 0x80, 0x1, None, 3,
                    0x00200000 | 0x02000000, None,
                )
                if directory_handle == invalid:
                    error = ctypes.get_last_error()
                    if directory != root and error in (2, 3):
                        return "already_absent"
                    if error == 5:
                        raise DocumentCleanupError("permission_denied", "Document storage directory access was denied")
                    raise DocumentCleanupError("temporary_io", "Document storage directory could not be pinned")
                directory_info = FileInfo()
                if not kernel.GetFileInformationByHandle(directory_handle, ctypes.byref(directory_info)):
                    kernel.CloseHandle(ctypes.c_void_p(directory_handle))
                    raise DocumentCleanupError("temporary_io", "Document storage directory identity could not be read")
                if not directory_info.dwFileAttributes & 0x10 or directory_info.dwFileAttributes & 0x400:
                    kernel.CloseHandle(ctypes.c_void_p(directory_handle))
                    raise DocumentCleanupError("unsafe_target", "Document storage directory is not a trusted directory")
                directory_handles.append(directory_handle)

            handle = kernel.CreateFileW(str(path), 0x00010000 | 0x80000000 | 0x80, 0, None,
                                        3, 0x00200000 | 0x08000000, None)
            if handle == invalid:
                error = ctypes.get_last_error()
                if error in (2, 3):
                    return "already_absent"
                if error == 5:
                    raise DocumentCleanupError("permission_denied", "Document target access was denied")
                raise DocumentCleanupError("temporary_io", "Document target could not be opened exclusively")

            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
            handle = None
            native_handle = ctypes.c_void_p(msvcrt.get_osfhandle(fd))
            info = FileInfo()
            if not kernel.GetFileInformationByHandle(native_handle, ctypes.byref(info)):
                raise DocumentCleanupError("temporary_io", "Document target identity could not be read")
            if info.dwFileAttributes & (0x10 | 0x400) or kernel.GetFileType(native_handle) != 1:
                raise DocumentCleanupError("unsafe_target", "Document target is a directory, reparse point, or non-disk object")
            if heartbeat:
                heartbeat()

            digest = hashlib.sha256()
            buffer = ctypes.create_string_buffer(1024 * 1024)
            read_count = ctypes.c_uint32()
            while True:
                if not kernel.ReadFile(native_handle, buffer, len(buffer), ctypes.byref(read_count), None):
                    raise DocumentCleanupError("temporary_io", "Document target could not be streamed for verification")
                if read_count.value == 0:
                    break
                digest.update(buffer.raw[:read_count.value])
                if heartbeat:
                    heartbeat()
            if digest.hexdigest() != expected_digest:
                raise DocumentCleanupError("identity_mismatch", "Stored file checksum does not match cleanup ownership")

            class FileDispositionInfo(ctypes.Structure):
                _fields_ = [("DeleteFile", ctypes.c_bool)]

            disposition = FileDispositionInfo(True)
            if heartbeat:
                heartbeat()
            if not kernel.SetFileInformationByHandle(native_handle, 4, ctypes.byref(disposition), ctypes.sizeof(disposition)):
                error = ctypes.get_last_error()
                if error == 5:
                    raise DocumentCleanupError("permission_denied", "Verified document file could not be removed")
                raise DocumentCleanupError("temporary_io", "Verified document file removal failed")
            # FileDispositionInfo marks this exact opened object for deletion;
            # close it before reporting success, then verify the canonical name
            # is absent while the trusted directory handles are still pinned.
            os.close(fd)
            fd = -1
            attributes = kernel.GetFileAttributesW(str(path))
            if attributes == 0xFFFFFFFF:
                error = ctypes.get_last_error()
                if error in (2, 3):
                    return "removed"
                raise DocumentCleanupError("temporary_io", "Deleted document absence could not be verified")
            raise DocumentCleanupError("unsafe_target", "A file remains at the canonical document path after deletion")
        except OSError as exc:
            if getattr(exc, "winerror", None) == 5:
                raise DocumentCleanupError("permission_denied", "Document target access was denied") from exc
            raise DocumentCleanupError("temporary_io", "Windows document cleanup failed") from exc
        finally:
            if fd >= 0:
                os.close(fd)
            elif handle not in (None, invalid):
                kernel.CloseHandle(ctypes.c_void_p(handle))
            for directory_handle in reversed(directory_handles):
                kernel.CloseHandle(ctypes.c_void_p(directory_handle))

