#!/usr/bin/env python3
"""Descriptor-relative, no-follow atomic writes for generated output trees."""

import hashlib
import json
import os
import secrets
import stat
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Optional, Tuple


_DIRECTORY_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
)
_FILE_READ_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
_FILE_CREATE_FLAGS = (
    os.O_WRONLY
    | os.O_CREAT
    | os.O_EXCL
    | getattr(os, "O_NOFOLLOW", 0)
)


def canonical_json_bytes(payload: Any) -> bytes:
    """Return the renderer's stable, human-readable JSON representation."""

    return (
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")


def _safe_parts(relative: object) -> Tuple[str, ...]:
    text = relative.as_posix() if isinstance(relative, Path) else str(relative)
    path = PurePosixPath(text)
    if (
        not text
        or path.is_absolute()
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        raise ValueError("unsafe generated relative path: {!r}".format(text))
    return tuple(path.parts)


class SafeOutputTree:
    """Pin an output root and perform all writes below directory descriptors."""

    def __init__(self, root: Path) -> None:
        if os.name != "posix":
            raise OSError(
                "SafeOutputTree currently supports POSIX platforms only"
            )
        absolute = Path(os.path.abspath(os.fspath(root)))
        if (
            len(absolute.parts) >= 2
            and absolute.parts[1] in {"tmp", "var"}
            and os.path.islink("/" + absolute.parts[1])
            and os.path.realpath("/" + absolute.parts[1])
            == "/private/" + absolute.parts[1]
        ):
            absolute = Path(
                "/private", absolute.parts[1], *absolute.parts[2:]
            )
        if not absolute.is_absolute():
            raise ValueError("output root must resolve to an absolute path")
        self.root = absolute
        self._root_fd = self._open_absolute_directory(absolute, create=True)

    def __enter__(self) -> "SafeOutputTree":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        if self._root_fd is not None:
            os.close(self._root_fd)
            self._root_fd = None

    @staticmethod
    def _open_absolute_directory(path: Path, create: bool) -> int:
        current_fd = os.open("/", _DIRECTORY_FLAGS)
        try:
            for part in path.parts[1:]:
                try:
                    next_fd = os.open(
                        part, _DIRECTORY_FLAGS, dir_fd=current_fd
                    )
                except FileNotFoundError:
                    if not create:
                        raise
                    try:
                        os.mkdir(part, mode=0o755, dir_fd=current_fd)
                    except FileExistsError:
                        pass
                    next_fd = os.open(
                        part, _DIRECTORY_FLAGS, dir_fd=current_fd
                    )
                opened = os.fstat(next_fd)
                if not stat.S_ISDIR(opened.st_mode):
                    os.close(next_fd)
                    raise ValueError(
                        "output path component is not a directory: {}".format(
                            part
                        )
                    )
                os.close(current_fd)
                current_fd = next_fd
            return current_fd
        except Exception:
            os.close(current_fd)
            raise

    def _require_open(self) -> int:
        if self._root_fd is None:
            raise ValueError("output tree is closed")
        return self._root_fd

    def _open_parent(
        self, parts: Iterable[str], create: bool
    ) -> int:
        current_fd = os.dup(self._require_open())
        try:
            for part in parts:
                try:
                    next_fd = os.open(
                        part, _DIRECTORY_FLAGS, dir_fd=current_fd
                    )
                except FileNotFoundError:
                    if not create:
                        raise
                    try:
                        os.mkdir(part, mode=0o755, dir_fd=current_fd)
                    except FileExistsError:
                        pass
                    next_fd = os.open(
                        part, _DIRECTORY_FLAGS, dir_fd=current_fd
                    )
                opened = os.fstat(next_fd)
                if not stat.S_ISDIR(opened.st_mode):
                    os.close(next_fd)
                    raise ValueError(
                        "generated parent is not a directory: {}".format(part)
                    )
                os.close(current_fd)
                current_fd = next_fd
            return current_fd
        except Exception:
            os.close(current_fd)
            raise

    @staticmethod
    def _leaf_stat(parent_fd: int, leaf: str) -> Optional[os.stat_result]:
        try:
            return os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            return None

    @staticmethod
    def _validate_replaceable_leaf(
        metadata: Optional[os.stat_result], relative: object
    ) -> None:
        if metadata is None:
            return
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError(
                "generated leaf is not a regular file: {}".format(relative)
            )
        if metadata.st_nlink != 1:
            raise ValueError(
                "generated leaf has multiple hard links: {}".format(relative)
            )

    def write_bytes(self, relative: object, content: bytes) -> str:
        """Write one leaf atomically without following output-tree symlinks."""

        if not isinstance(content, bytes):
            raise TypeError("content must be bytes")
        parts = _safe_parts(relative)
        parent_fd = self._open_parent(parts[:-1], create=True)
        leaf = parts[-1]
        before = self._leaf_stat(parent_fd, leaf)
        self._validate_replaceable_leaf(before, relative)
        temporary = ".{}.{}.tmp".format(leaf, secrets.token_hex(16))
        temporary_fd: Optional[int] = None
        try:
            temporary_fd = os.open(
                temporary,
                _FILE_CREATE_FLAGS,
                0o600,
                dir_fd=parent_fd,
            )
            created = os.fstat(temporary_fd)
            if not stat.S_ISREG(created.st_mode) or created.st_nlink != 1:
                raise ValueError("atomic temporary leaf is not private")
            remaining = memoryview(content)
            while remaining:
                written = os.write(temporary_fd, remaining)
                if written <= 0:
                    raise OSError("short write while rendering output")
                remaining = remaining[written:]
            os.fchmod(temporary_fd, 0o644)
            os.fsync(temporary_fd)
            os.close(temporary_fd)
            temporary_fd = None

            current = self._leaf_stat(parent_fd, leaf)
            if before is None:
                if current is not None:
                    raise ValueError(
                        "generated leaf appeared concurrently: {}".format(
                            relative
                        )
                    )
            elif (
                current is None
                or current.st_dev != before.st_dev
                or current.st_ino != before.st_ino
                or not stat.S_ISREG(current.st_mode)
                or current.st_nlink != 1
            ):
                raise ValueError(
                    "generated leaf changed concurrently: {}".format(relative)
                )
            os.replace(
                temporary,
                leaf,
                src_dir_fd=parent_fd,
                dst_dir_fd=parent_fd,
            )
            os.fsync(parent_fd)
        finally:
            if temporary_fd is not None:
                os.close(temporary_fd)
            try:
                os.unlink(temporary, dir_fd=parent_fd)
            except FileNotFoundError:
                pass
            os.close(parent_fd)
        return hashlib.sha256(content).hexdigest()

    def write_text(
        self, relative: object, content: str, encoding: str = "utf-8"
    ) -> str:
        return self.write_bytes(relative, content.encode(encoding))

    def write_json(self, relative: object, payload: Any) -> str:
        return self.write_bytes(relative, canonical_json_bytes(payload))

    def read_bytes(self, relative: object) -> bytes:
        """Read an existing regular single-link leaf through pinned parents."""

        parts = _safe_parts(relative)
        parent_fd = self._open_parent(parts[:-1], create=False)
        file_fd: Optional[int] = None
        try:
            file_fd = os.open(leaf := parts[-1], _FILE_READ_FLAGS, dir_fd=parent_fd)
            opened = os.fstat(file_fd)
            if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
                raise ValueError(
                    "generated leaf is not a private regular file: {}".format(
                        relative
                    )
                )
            lexical = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
            if (
                lexical.st_dev != opened.st_dev
                or lexical.st_ino != opened.st_ino
                or not stat.S_ISREG(lexical.st_mode)
                or lexical.st_nlink != 1
            ):
                raise ValueError(
                    "generated leaf changed while reading: {}".format(relative)
                )
            chunks = []
            while True:
                chunk = os.read(file_fd, 1024 * 1024)
                if not chunk:
                    break
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            if file_fd is not None:
                os.close(file_fd)
            os.close(parent_fd)

    def read_json_if_present(self, relative: object) -> Any:
        try:
            raw = self.read_bytes(relative)
        except FileNotFoundError:
            return None
        return json.loads(raw.decode("utf-8"))

    def unlink_if_digest(self, relative: object, expected_sha256: str) -> bool:
        """Unlink an owned leaf only when its pinned-fd digest still matches.

        Every ancestor is opened relative to the already pinned root descriptor.
        Renaming or replacing any lexical ancestor therefore cannot redirect the
        read or unlink outside the output tree.
        """

        if not isinstance(expected_sha256, str) or len(expected_sha256) != 64:
            return False
        parts = _safe_parts(relative)
        try:
            parent_fd = self._open_parent(parts[:-1], create=False)
        except (FileNotFoundError, NotADirectoryError, OSError, ValueError):
            return False
        leaf = parts[-1]
        file_fd: Optional[int] = None
        try:
            file_fd = os.open(leaf, _FILE_READ_FLAGS, dir_fd=parent_fd)
            opened = os.fstat(file_fd)
            if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
                return False
            digest = hashlib.sha256()
            while True:
                chunk = os.read(file_fd, 1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
            if digest.hexdigest() != expected_sha256:
                return False
            lexical = self._leaf_stat(parent_fd, leaf)
            if (
                lexical is None
                or not stat.S_ISREG(lexical.st_mode)
                or lexical.st_nlink != 1
                or lexical.st_dev != opened.st_dev
                or lexical.st_ino != opened.st_ino
            ):
                return False
            os.unlink(leaf, dir_fd=parent_fd)
            os.fsync(parent_fd)
            return True
        except (FileNotFoundError, NotADirectoryError, OSError, ValueError):
            return False
        finally:
            if file_fd is not None:
                os.close(file_fd)
            os.close(parent_fd)
