#!/usr/bin/env python3
"""Build a deterministic, content-addressed index for Markdown source documents."""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


SCHEMA_VERSION = "1.0"
HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
DOC_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])"
    r"(docs/(?:[A-Za-z0-9_.-]+/)*"
    r"(?:[A-Za-z0-9_.-]+\.md|[A-Za-z0-9_.-]+/))"
)


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_text(value: str) -> str:
    return sha256_bytes(value.encode("utf-8"))


def normalize_text(value: str) -> str:
    """Normalize insignificant trailing whitespace without changing prose."""
    lines = [line.rstrip() for line in value.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def make_portable_path(path: Path, root: Path) -> str:
    resolved = path.resolve()
    try:
        return resolved.relative_to(root.resolve()).as_posix()
    except ValueError:
        return resolved.as_posix()


def resolve_portable_path(root: Path, stored_path: str) -> Path:
    path = Path(stored_path)
    if path.is_absolute():
        return path
    return root / path


def parse_alias(value: str) -> Tuple[str, str]:
    if "=" not in value:
        raise argparse.ArgumentTypeError("alias must use declared=resolved syntax")
    declared, resolved = value.split("=", 1)
    declared = declared.strip().replace("\\", "/").lstrip("./")
    resolved = resolved.strip().replace("\\", "/").lstrip("./")
    if not declared or not resolved:
        raise argparse.ArgumentTypeError("alias paths cannot be empty")
    return declared.rstrip("/"), resolved.rstrip("/")


def discover_markdown_sources(root: Path, inputs: Sequence[str]) -> List[Path]:
    found: Dict[str, Path] = {}
    for raw in inputs:
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = root / candidate
        if candidate.is_dir():
            paths: Iterable[Path] = candidate.rglob("*.md")
        elif candidate.is_file():
            paths = [candidate]
        else:
            # pathlib glob is intentionally rooted, deterministic, and network-free.
            paths = root.glob(raw)
        for path in paths:
            if path.is_file() and path.suffix.lower() == ".md":
                resolved = path.resolve()
                found[resolved.as_posix()] = resolved
    if not found:
        raise ValueError("no Markdown source files were found")
    return [found[key] for key in sorted(found)]


def _anchor(lines: Sequence[str], reverse: bool = False) -> str:
    iterable = reversed(lines) if reverse else iter(lines)
    for line in iterable:
        stripped = line.strip()
        if not stripped or HEADING_RE.match(stripped) or stripped.startswith("<!--"):
            continue
        return stripped[:240]
    return ""


def parse_markdown_sections(text: str, stored_path: str) -> List[Dict[str, Any]]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    headings: List[Dict[str, Any]] = []
    stack: List[Tuple[int, str]] = []

    for line_no, line in enumerate(lines, start=1):
        match = HEADING_RE.match(line)
        if not match:
            continue
        level = len(match.group(1))
        title = match.group(2).strip()
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
        headings.append(
            {
                "line": line_no,
                "level": level,
                "title": title,
                "heading_path": [item[1] for item in stack],
            }
        )

    sections: List[Dict[str, Any]] = []
    id_counts: Dict[str, int] = {}
    for index, heading in enumerate(headings):
        end_line = len(lines)
        for later in headings[index + 1 :]:
            if later["level"] <= heading["level"]:
                end_line = later["line"] - 1
                break
        section_lines = lines[heading["line"] - 1 : end_line]
        normalized = normalize_text("\n".join(section_lines))
        content_sha256 = sha256_text(normalized)
        identity = "\0".join(
            [
                stored_path,
                " > ".join(heading["heading_path"]),
                content_sha256,
            ]
        )
        base_id = "sec-" + sha256_text(identity)[:16]
        occurrence = id_counts.get(base_id, 0) + 1
        id_counts[base_id] = occurrence
        section_id = base_id if occurrence == 1 else "{}-{}".format(base_id, occurrence)
        sections.append(
            {
                "section_id": section_id,
                "title": heading["title"],
                "level": heading["level"],
                "heading_path": heading["heading_path"],
                "line_start": heading["line"],
                "line_end": end_line,
                "start_anchor": _anchor(section_lines),
                "end_anchor": _anchor(section_lines, reverse=True),
                "content_sha256": content_sha256,
                "char_count": len(normalized),
            }
        )
    return sections


def build_document(path: Path, root: Path) -> Dict[str, Any]:
    raw = path.read_bytes()
    text = raw.decode("utf-8")
    stored_path = make_portable_path(path, root)
    file_sha256 = sha256_bytes(raw)
    sections = parse_markdown_sections(text, stored_path)
    title = sections[0]["title"] if sections else path.stem
    document_id = "doc-" + sha256_text(stored_path + "\0" + file_sha256)[:16]
    return {
        "doc_id": document_id,
        "path": stored_path,
        "title": title,
        "sha256": file_sha256,
        "line_count": len(text.replace("\r\n", "\n").replace("\r", "\n").splitlines()),
        "section_count": len(sections),
        "sections": sections,
    }


def _reference_occurrences(text: str) -> List[Tuple[str, int]]:
    results: List[Tuple[str, int]] = []
    for match in DOC_PATH_RE.finditer(text):
        declared = match.group(1).rstrip("/")
        line = text.count("\n", 0, match.start()) + 1
        results.append((declared, line))
    return results


def build_source_index(
    root: Path,
    source_paths: Sequence[Path],
    aliases: Optional[Sequence[Tuple[str, str]]] = None,
) -> Dict[str, Any]:
    root = root.resolve()
    alias_map = dict(aliases or [])
    documents = [build_document(path, root) for path in source_paths]
    warnings: List[Dict[str, Any]] = []
    alias_records: List[Dict[str, Any]] = []

    seen_aliases = set()
    for document, path in zip(documents, source_paths):
        text = path.read_text(encoding="utf-8")
        for declared, line in _reference_occurrences(text):
            declared_path = resolve_portable_path(root, declared)
            if declared_path.exists():
                continue
            resolved = alias_map.get(declared)
            if resolved:
                resolved_path = resolve_portable_path(root, resolved)
                if resolved_path.exists():
                    record = {
                        "code": "source_alias",
                        "severity": "warning",
                        "document": document["path"],
                        "line": line,
                        "declared_path": declared,
                        "resolved_path": make_portable_path(resolved_path, root),
                        "message": "declared source path is missing; explicit alias resolves it",
                    }
                    warnings.append(record)
                    alias_key = (declared, record["resolved_path"])
                    if alias_key not in seen_aliases:
                        alias_records.append(
                            {
                                "declared_path": declared,
                                "resolved_path": record["resolved_path"],
                                "status": "warning",
                            }
                        )
                        seen_aliases.add(alias_key)
                    continue
            warnings.append(
                {
                    "code": "missing_source_reference",
                    "severity": "warning",
                    "document": document["path"],
                    "line": line,
                    "declared_path": declared,
                    "message": "referenced source path does not exist in the indexed project root",
                }
            )

    digest_input = "\n".join(
        "{}:{}".format(document["path"], document["sha256"])
        for document in sorted(documents, key=lambda item: item["path"])
    )
    source_set_digest = sha256_text(digest_input)
    index = {
        "schema_version": SCHEMA_VERSION,
        "kind": "source-index",
        "project_root": root.as_posix(),
        "source_set_digest": source_set_digest,
        "documents": documents,
        "aliases": alias_records,
        "warnings": warnings,
    }
    stable_index = {
        key: value for key, value in index.items() if key not in {"project_root", "index_digest"}
    }
    index["index_digest"] = sha256_text(
        json.dumps(stable_index, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    )
    return index


def write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", nargs="+", help="Markdown files or directories")
    parser.add_argument("--root", required=True, help="Project root for portable source paths")
    parser.add_argument("--output", required=True, help="Destination source-index.json")
    parser.add_argument(
        "--alias",
        action="append",
        default=[],
        type=parse_alias,
        help="Explicit missing-path mapping: declared=resolved",
    )
    args = parser.parse_args(argv)

    try:
        root = Path(args.root).resolve()
        sources = discover_markdown_sources(root, args.sources)
        index = build_source_index(root, sources, args.alias)
        write_json(Path(args.output), index)
    except (OSError, UnicodeError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2

    summary = {
        "ok": True,
        "output": str(Path(args.output).resolve()),
        "documents": len(index["documents"]),
        "sections": sum(document["section_count"] for document in index["documents"]),
        "warnings": len(index["warnings"]),
        "source_set_digest": index["source_set_digest"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
