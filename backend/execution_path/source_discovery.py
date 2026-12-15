"""Bounded discovery of source files from a repository snapshot.

The module accepts source text supplied by RepoMind's existing repository loader;
it never opens or executes repository files itself.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Mapping

SUPPORTED_EXTENSIONS = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
}
KNOWN_SOURCE_EXTENSIONS = {
    ".java", ".go", ".rs", ".c", ".cpp", ".h", ".hpp", ".cs", ".rb",
    ".php", ".swift", ".kt", ".scala", ".r", ".m", ".sh", ".bash", ".sql", ".vue",
}
IGNORED_DIRECTORIES = {
    ".git", "node_modules", ".venv", "venv", "__pycache__", "dist",
    "build", "coverage", ".next", "vendor",
}
MAX_SOURCE_FILES = 500
MAX_SOURCE_FILE_BYTES = 256 * 1024
MAX_TOTAL_SOURCE_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True)
class SourceFile:
    path: str
    language: str
    size_bytes: int
    total_lines: int
    content: str
    parsing_status: str = "pending"
    extracted_at: str = ""


def _is_safe_relative_path(path: str) -> bool:
    """Reject absolute, parent-traversing, empty, and control-character paths."""
    if not path or "\\" in path or any(ord(char) < 32 for char in path):
        return False
    candidate = PurePosixPath(path)
    return (
        path == candidate.as_posix()
        and not candidate.is_absolute()
        and all(part not in {"", ".", ".."} for part in candidate.parts)
    )


def _is_generated(path: str) -> bool:
    basename = PurePosixPath(path).name.lower()
    return (
        basename.endswith((".min.js", ".min.jsx", ".min.ts", ".min.tsx"))
        or basename.endswith((".generated.js", ".generated.ts", ".g.js", ".g.ts"))
        or basename in {"bundle.js", "vendor.js"}
    )


def discover_sources(
    file_contents: Mapping[str, str],
    file_tree: list[str] | None = None,
    *,
    max_files: int = MAX_SOURCE_FILES,
    max_file_bytes: int = MAX_SOURCE_FILE_BYTES,
    max_total_bytes: int = MAX_TOTAL_SOURCE_BYTES,
) -> tuple[list[SourceFile], list[dict[str, str]]]:
    """Select supported, bounded source files and report skipped-file reasons."""
    tree_paths = {path for path in (file_tree or []) if _is_safe_relative_path(path)}
    candidates = sorted(file_contents.items(), key=lambda item: item[0])
    discovered: list[SourceFile] = []
    skipped: list[dict[str, str]] = []
    total_bytes = 0
    stamp = datetime.now(timezone.utc).isoformat()

    for raw_path, content in candidates:
        if not _is_safe_relative_path(raw_path):
            skipped.append({"path": str(raw_path)[:256], "reason": "unsafe_path"})
            continue
        path = PurePosixPath(raw_path).as_posix()
        parts = PurePosixPath(path).parts
        if any(part.lower() in IGNORED_DIRECTORIES for part in parts[:-1]):
            skipped.append({"path": path, "reason": "ignored_directory"})
            continue
        extension = PurePosixPath(path).suffix.lower()
        language = SUPPORTED_EXTENSIONS.get(extension)
        if not language:
            if extension in KNOWN_SOURCE_EXTENSIONS:
                skipped.append({"path": path, "reason": "unsupported_language"})
            continue
        if _is_generated(path):
            skipped.append({"path": path, "reason": "generated_or_minified"})
            continue
        if not isinstance(content, str):
            skipped.append({"path": path, "reason": "not_text"})
            continue
        if "\x00" in content or (
            len(content)
            and sum(ord(char) < 9 or 13 < ord(char) < 32 for char in content) / len(content) > 0.02
        ):
            skipped.append({"path": path, "reason": "binary_content"})
            continue
        if (
            len(content.splitlines()) <= 1
            and len(content) > 5000
            and sum(char.isspace() for char in content) / len(content) < 0.01
        ):
            skipped.append({"path": path, "reason": "generated_or_minified"})
            continue
        encoded = content.encode("utf-8", errors="replace")
        size = len(encoded)
        if size > max_file_bytes:
            skipped.append({"path": path, "reason": "file_size_limit"})
            continue
        if total_bytes + size > max_total_bytes:
            skipped.append({"path": path, "reason": "total_size_limit"})
            continue
        if len(discovered) >= max_files:
            skipped.append({"path": path, "reason": "file_count_limit"})
            continue
        discovered.append(SourceFile(
            path=path,
            language=language,
            size_bytes=size,
            total_lines=len(content.splitlines()),
            content=content,
            extracted_at=stamp,
        ))
        total_bytes += size

    # The snapshot may intentionally contain fewer contents than its full tree.
    for path in sorted(tree_paths - set(file_contents)):
        extension = PurePosixPath(path).suffix.lower()
        if SUPPORTED_EXTENSIONS.get(extension):
            skipped.append({"path": path, "reason": "source_not_in_loaded_snapshot"})
        elif extension in KNOWN_SOURCE_EXTENSIONS:
            skipped.append({"path": path, "reason": "unsupported_language"})
    return discovered, skipped
