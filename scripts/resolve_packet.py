#!/usr/bin/env python3
"""Fail closed on source drift, then materialize exact source excerpts for one change."""

import argparse
import base64
import binascii
import copy
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from index_sources import (
    build_document,
    discover_from_descriptors,
    normalize_text,
    resolve_portable_path,
)
from openspec_delta import (
    is_placeholder_purpose,
    normalize_contract_text,
    normalize_markdown_block,
    parse_delta_spec,
    parse_main_spec,
)
from openspec_runtime import OpenSpecExecutionError, run_openspec_json
from validate_roadmap import (
    _canonical_digest,
    load_json,
    operation_target,
    requirement_operation_digest,
    requirement_operation_conflicts,
    requirement_seed_digest,
    revised_expansion_binding,
    validate_roadmap,
)


def _source_set_digest(documents: List[Dict[str, Any]]) -> str:
    value = "\n".join(
        "{}:{}".format(document["path"], document["sha256"])
        for document in sorted(documents, key=lambda item: item["path"])
    )
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _fresh_index(
    root: Path, indexed: Dict[str, Any]
) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    current_by_doc_id: Dict[str, Dict[str, Any]] = {}
    current_documents: List[Dict[str, Any]] = []
    failures: List[Dict[str, Any]] = []
    descriptors = indexed.get("source_inputs")
    if not isinstance(descriptors, list) or not descriptors:
        return current_by_doc_id, [
            {
                "code": "source-input-descriptors-missing",
                "message": (
                    "source-index must preserve the original file, directory, "
                    "or glob discovery inputs"
                ),
            }
        ]
    allow_outside_root = indexed.get("allow_outside_root") is True
    try:
        discovered_paths = discover_from_descriptors(
            root,
            descriptors,
            allow_outside_root=allow_outside_root,
            require_nonempty=False,
        )
    except (OSError, ValueError) as error:
        return current_by_doc_id, [
            {
                "code": "source-discovery-failure",
                "message": str(error),
            }
        ]

    current_by_path: Dict[str, Dict[str, Any]] = {}
    for path in discovered_paths:
        try:
            current = build_document(path, root, allow_outside_root)
        except (OSError, UnicodeError, ValueError) as error:
            failures.append(
                {
                    "code": "unreadable-source-file",
                    "path": str(path),
                    "message": str(error),
                }
            )
            continue
        if Path(current["path"]).is_absolute():
            source_bytes, source_error, source_revision = (
                _read_stable_absolute_file_snapshot(path)
            )
        else:
            source_bytes, source_error, source_revision = (
                _read_safe_project_file_snapshot(
                    root, current["path"]
                )
            )
        if (
            source_error is not None
            or source_bytes is None
            or source_revision is None
        ):
            failures.append(
                {
                    "code": "source-snapshot-unreadable",
                    "path": current["path"],
                    "message": source_error,
                }
            )
            continue
        stable_sha = hashlib.sha256(source_bytes).hexdigest()
        if stable_sha != current["sha256"]:
            failures.append(
                {
                    "code": "source-snapshot-read-race",
                    "path": current["path"],
                    "expected": current["sha256"],
                    "actual": stable_sha,
                    "message": (
                        "source changed between index reconstruction and "
                        "pinned byte capture"
                    ),
                }
            )
            continue
        current["_snapshot_bytes"] = source_bytes
        current["_revision_snapshot"] = source_revision
        current_documents.append(current)
        current_by_path[current["path"]] = current

    indexed_documents = [
        document
        for document in indexed.get("documents", [])
        if isinstance(document, dict) and isinstance(document.get("path"), str)
    ]
    indexed_by_path = {
        document["path"]: document for document in indexed_documents
    }
    indexed_paths = set(indexed_by_path)
    current_paths = set(current_by_path)
    for stored_path in sorted(current_paths - indexed_paths):
        failures.append(
            {
                "code": "source-membership-added",
                "path": stored_path,
                "message": (
                    "source discovery now includes a Markdown file that was "
                    "not present when the roadmap was generated"
                ),
            }
        )
    for stored_path in sorted(indexed_paths - current_paths):
        failures.append(
            {
                "code": "source-membership-removed",
                "path": stored_path,
                "message": (
                    "an indexed Markdown file is no longer returned by the "
                    "original source discovery inputs"
                ),
            }
        )

    for stored_path in sorted(indexed_paths & current_paths):
        document = indexed_by_path[stored_path]
        current = current_by_path[stored_path]
        if current["path"] != stored_path:
            failures.append(
                {
                    "code": "source-path-drift",
                    "path": stored_path,
                    "actual": current["path"],
                    "message": "portable source path changed",
                }
            )
        if current["sha256"] != document.get("sha256"):
            failures.append(
                {
                    "code": "source-digest-drift",
                    "path": stored_path,
                    "expected": document.get("sha256"),
                    "actual": current["sha256"],
                    "message": "source content changed after roadmap generation",
                }
            )
        indexed_sections = {
            section["section_id"]: section for section in document.get("sections", [])
        }
        current_sections = {
            section["section_id"]: section for section in current.get("sections", [])
        }
        for section_id, section in indexed_sections.items():
            actual = current_sections.get(section_id)
            if not actual:
                failures.append(
                    {
                        "code": "unresolved-section",
                        "path": stored_path,
                        "section_id": section_id,
                        "heading_path": section.get("heading_path"),
                        "message": "content-addressed section no longer resolves uniquely",
                    }
                )
                continue
            for field in (
                "heading_path",
                "start_anchor",
                "end_anchor",
                "content_sha256",
            ):
                if actual.get(field) != section.get(field):
                    failures.append(
                        {
                            "code": "section-freshness-drift",
                            "path": stored_path,
                            "section_id": section_id,
                            "field": field,
                            "expected": section.get(field),
                            "actual": actual.get(field),
                            "message": "indexed section identity changed",
                        }
                    )
        doc_id = document.get("doc_id")
        if isinstance(doc_id, str):
            current_by_doc_id[doc_id] = current

    actual_digest = _source_set_digest(current_documents)
    if actual_digest != indexed.get("source_set_digest"):
        failures.append(
            {
                "code": "source-set-digest-drift",
                "expected": indexed.get("source_set_digest"),
                "actual": actual_digest,
                "message": "source set no longer matches the roadmap snapshot",
            }
        )
    return current_by_doc_id, failures


def _read_excerpt(
    root: Path,
    document: Dict[str, Any],
    section: Dict[str, Any],
) -> str:
    raw = document.get("_snapshot_bytes")
    if not isinstance(raw, bytes):
        raise ValueError(
            "source document has no pinned freshness bytes"
        )
    lines = (
        raw.decode("utf-8")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .split("\n")
    )
    return "\n".join(lines[section["line_start"] - 1 : section["line_end"]]).rstrip()


def _requirement_headings(text: str) -> List[str]:
    return [
        match.group(1).strip()
        for match in re.finditer(r"^### Requirement:\s+(.+?)\s*$", text, re.MULTILINE)
    ]


def _resolve_main_specs(
    root: Path,
    roadmap: Dict[str, Any],
    change: Dict[str, Any],
    verified_lineage_capabilities: Optional[Set[str]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    baseline = roadmap["main_specs_baseline"]
    mode = baseline["mode"]
    snapshots: List[Dict[str, Any]] = []
    failures: List[Dict[str, Any]] = []
    capability_records = {
        capability.get("id"): capability
        for capability in roadmap.get("capabilities", [])
        if isinstance(capability, dict)
        and isinstance(capability.get("id"), str)
    }
    baseline_snapshots = {
        snapshot.get("capability"): snapshot
        for snapshot in baseline.get("snapshots", [])
        if isinstance(snapshot, dict)
        and isinstance(snapshot.get("capability"), str)
    }
    lineage_capabilities = verified_lineage_capabilities or set()
    seeds_by_capability = {
        spec.get("capability"): {
            seed.get("name"): seed
            for seed in spec.get("requirement_seeds", [])
            if isinstance(seed, dict)
            and isinstance(seed.get("name"), str)
        }
        for spec in change.get("artifact_brief", {}).get("specs", [])
        if isinstance(spec, dict)
        and isinstance(spec.get("capability"), str)
    }
    for impact in change["capability_impacts"]:
        capability_id = impact["capability"]
        expected = impact["expected_base"]
        relative_path = expected["spec_path"]
        path = resolve_portable_path(root, relative_path)
        exists = path.is_file()
        actual_state = "present" if exists else "absent"
        actual_sha: Optional[str] = None
        revision_snapshot: Optional[Dict[str, Any]] = None
        headings: List[str] = []
        requirements: List[Dict[str, Any]] = []
        purpose: Optional[str] = None
        if exists:
            try:
                (
                    raw,
                    safe_error,
                    revision_snapshot,
                ) = _read_safe_project_file_snapshot(
                    root, relative_path
                )
                if safe_error is not None or raw is None:
                    raise OSError(
                        safe_error
                        or "main spec safe snapshot is unavailable"
                    )
                actual_sha = hashlib.sha256(raw).hexdigest()
                parsed_main = parse_main_spec(raw.decode("utf-8"))
                headings = [
                    requirement["name"]
                    for requirement in parsed_main["requirements"]
                ]
                requirements = parsed_main["requirements"]
                purpose = parsed_main["purpose"]
                if parsed_main["errors"]:
                    failures.append(
                        {
                            "code": "invalid-main-spec",
                            "capability": capability_id,
                            "path": relative_path,
                            "message": "; ".join(parsed_main["errors"]),
                        }
                    )
                elif is_placeholder_purpose(purpose):
                    failures.append(
                        {
                            "code": "placeholder-main-spec-purpose",
                            "capability": capability_id,
                            "path": relative_path,
                            "message": (
                                "live main spec Purpose is empty, abbreviated, "
                                "or still a placeholder"
                            ),
                        }
                    )
            except (OSError, UnicodeError) as error:
                failures.append(
                    {
                        "code": "unreadable-main-spec",
                        "capability": capability_id,
                        "path": relative_path,
                        "message": str(error),
                    }
                )
                continue
        snapshot = {
            "capability": capability_id,
            "mode": mode,
            "path": relative_path,
            "expected_state": expected["state"],
            "actual_state": actual_state,
            "sha256": actual_sha,
            "purpose": purpose,
            "requirement_headings": headings,
            "requirements": requirements,
            "_revision_snapshot": revision_snapshot,
        }
        snapshots.append(snapshot)
        if actual_state != expected["state"]:
            failures.append(
                {
                    "code": "main-spec-state-mismatch",
                    "capability": capability_id,
                    "path": relative_path,
                    "expected": expected["state"],
                    "actual": actual_state,
                    "message": "live main spec state differs from the roadmap impact baseline",
                }
            )
            continue
        if (
            mode == "snapshot"
            and actual_state == "present"
            and actual_sha != expected.get("sha256")
        ):
            failures.append(
                {
                    "code": "main-spec-digest-drift",
                    "capability": capability_id,
                    "path": relative_path,
                    "expected": expected.get("sha256"),
                    "actual": actual_sha,
                    "message": "live main spec changed after the snapshot",
                }
            )
            continue
        initial_brownfield_authority_required = (
            capability_records.get(capability_id, {}).get("lifecycle")
            == "existing"
            and capability_id not in lineage_capabilities
        )
        if (
            initial_brownfield_authority_required
            and actual_state == "present"
        ):
            initial_snapshot = baseline_snapshots.get(capability_id)
            expected_initial_sha = (
                initial_snapshot.get("sha256")
                if isinstance(initial_snapshot, dict)
                else None
            )
            if not isinstance(expected_initial_sha, str):
                failures.append(
                    {
                        "code": "main-spec-initial-baseline-unbound",
                        "capability": capability_id,
                        "path": relative_path,
                        "message": (
                            "first brownfield touch requires content-addressed "
                            "initial main-spec bytes"
                        ),
                    }
                )
                continue
            if actual_sha != expected_initial_sha:
                failures.append(
                    {
                        "code": "main-spec-initial-baseline-drift",
                        "capability": capability_id,
                        "path": relative_path,
                        "expected": expected_initial_sha,
                        "actual": actual_sha,
                        "message": (
                            "live first-touch main spec differs from the "
                            "roadmap baseline; stop and replan"
                        ),
                    }
                )
                continue
        operation_conflicts = requirement_operation_conflicts(
            impact.get("requirement_ops")
        )
        if operation_conflicts:
            for conflict in operation_conflicts:
                failures.append(
                    {
                        **conflict,
                        "capability": capability_id,
                        "path": relative_path,
                    }
                )
            continue
        heading_set = set(headings)
        rename_sources_by_target = {
            operation["to"]: operation["from"]
            for operation in impact["requirement_ops"]
            if operation.get("op") == "RENAMED"
        }
        modified_targets = {
            operation.get("requirement")
            for operation in impact["requirement_ops"]
            if operation.get("op") == "MODIFIED"
        }
        for operation in impact["requirement_ops"]:
            op = operation["op"]
            if op == "RENAMED":
                source_name = operation["from"]
                target_name = operation["to"]
                if source_name not in heading_set or target_name in heading_set:
                    failures.append(
                        {
                            "code": "requirement-rename-precondition",
                            "capability": capability_id,
                            "path": relative_path,
                            "message": "RENAMED requires an existing 'from' and absent 'to' requirement",
                        }
                    )
                elif target_name not in modified_targets:
                    current_requirement = next(
                        (
                            requirement
                            for requirement in requirements
                            if requirement["name"] == source_name
                        ),
                        None,
                    )
                    target_seed = seeds_by_capability.get(
                        capability_id, {}
                    ).get(target_name)
                    if (
                        not isinstance(current_requirement, dict)
                        or not isinstance(target_seed, dict)
                        or normalize_contract_text(
                            str(current_requirement.get("body", ""))
                        )
                        != normalize_contract_text(
                            str(target_seed.get("behavior", ""))
                        )
                        or current_requirement.get("scenarios")
                        != target_seed.get("scenario_obligations")
                    ):
                        failures.append(
                            {
                                "code": "requirement-pure-rename-seed-drift",
                                "capability": capability_id,
                                "path": relative_path,
                                "requirement": source_name,
                                "message": (
                                    "pure RENAMED must preserve the live body "
                                    "and exact Scenario titles; use adjacent "
                                    "MODIFIED(new) for behavioral changes"
                                ),
                            }
                        )
            else:
                requirement = operation["requirement"]
                if op == "ADDED" and requirement in heading_set:
                    failures.append(
                        {
                            "code": "requirement-already-exists",
                            "capability": capability_id,
                            "path": relative_path,
                            "requirement": requirement,
                            "message": "ADDED targets must not already exist in live main specs",
                        }
                    )
                base_requirement = (
                    rename_sources_by_target.get(requirement, requirement)
                    if op == "MODIFIED"
                    else requirement
                )
                if (
                    op in {"MODIFIED", "REMOVED"}
                    and base_requirement not in heading_set
                ):
                    failures.append(
                        {
                            "code": "requirement-base-missing",
                            "capability": capability_id,
                            "path": relative_path,
                            "requirement": base_requirement,
                            "message": "{} baseline '{}' must exist in live main specs".format(
                                op, base_requirement
                            ),
                        }
                    )
    return snapshots, failures


def _resolve_refs(
    refs: Any,
    root: Path,
    indexed_documents: Dict[str, Dict[str, Any]],
    indexed_sections: Dict[str, Tuple[Dict[str, Any], Dict[str, Any]]],
    current_documents: Dict[str, Dict[str, Any]],
    failures: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    resolved: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for ref in refs if isinstance(refs, list) else []:
        section_id = ref["section_id"]
        if section_id in seen:
            continue
        seen.add(section_id)
        indexed_document, indexed_section = indexed_sections[section_id]
        current_document = current_documents[ref["doc_id"]]
        current_section = next(
            section
            for section in current_document["sections"]
            if section["section_id"] == section_id
        )
        try:
            excerpt = _read_excerpt(
                root, current_document, current_section
            )
        except (UnicodeError, ValueError) as error:
            if failures is not None:
                failures.append(
                    {
                        "code": "source-excerpt-unreadable",
                        "doc_id": ref["doc_id"],
                        "section_id": section_id,
                        "path": indexed_document["path"],
                        "message": str(error),
                    }
                )
            continue
        excerpt_sha = hashlib.sha256(
            normalize_text(excerpt).encode("utf-8")
        ).hexdigest()
        if excerpt_sha != current_section["content_sha256"]:
            if failures is not None:
                failures.append(
                    {
                        "code": "source-excerpt-digest-mismatch",
                        "doc_id": ref["doc_id"],
                        "section_id": section_id,
                        "path": indexed_document["path"],
                        "expected": current_section[
                            "content_sha256"
                        ],
                        "actual": excerpt_sha,
                        "message": (
                            "emitted excerpt differs from its pinned "
                            "freshness-stage section digest"
                        ),
                    }
                )
            continue
        resolved.append(
            {
                "doc_id": ref["doc_id"],
                "section_id": section_id,
                "path": indexed_document["path"],
                "heading_path": current_section["heading_path"],
                "line_start": current_section["line_start"],
                "line_end": current_section["line_end"],
                "content_sha256": current_section["content_sha256"],
                "excerpt_sha256": excerpt_sha,
                "rationale": ref["rationale"],
                "excerpt": excerpt,
            }
        )
    return resolved


def _resolve_source_contract(
    contract: Dict[str, Any],
    root: Path,
    indexed_documents: Dict[str, Dict[str, Any]],
    indexed_sections: Dict[str, Tuple[Dict[str, Any], Dict[str, Any]]],
    current_documents: Dict[str, Dict[str, Any]],
    failures: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    return {
        "must_read": _resolve_refs(
            contract["must_read"],
            root,
            indexed_documents,
            indexed_sections,
            current_documents,
            failures,
        ),
        "related_read": _resolve_refs(
            contract["related_read"],
            root,
            indexed_documents,
            indexed_sections,
            current_documents,
            failures,
        ),
        "negative_and_deferred_read": _resolve_refs(
            contract["negative_and_deferred_read"],
            root,
            indexed_documents,
            indexed_sections,
            current_documents,
            failures,
        ),
        "resolution_notes": contract["resolution_notes"],
    }


def _gate_state_digest(state: Dict[str, Any]) -> str:
    return _canonical_digest(
        {
            key: value
            for key, value in state.items()
            if key != "gate_state_sha256"
        }
    )


def _attestation_digest(attestation: Dict[str, Any]) -> str:
    return _canonical_digest(
        {
            key: value
            for key, value in attestation.items()
            if key != "attestation_sha256"
        }
    )


def _outcome_receipt_digest(receipt: Dict[str, Any]) -> str:
    return _canonical_digest(
        {
            key: value
            for key, value in receipt.items()
            if key != "receipt_sha256"
        }
    )


def _read_safe_project_file(
    root: Path, relative_path: Any
) -> Tuple[Optional[bytes], Optional[str]]:
    raw, error, _ = _read_safe_project_file_snapshot(
        root, relative_path
    )
    return raw, error


def _stat_fingerprint(metadata: os.stat_result) -> Tuple[int, ...]:
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_nlink,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _read_stable_absolute_file_snapshot(
    path: Path,
) -> Tuple[Optional[bytes], Optional[str], Optional[Dict[str, Any]]]:
    if not path.is_absolute():
        return None, "path must be absolute", None
    file_fd: Optional[int] = None
    try:
        lexical_before = path.lstat()
        file_fd = os.open(
            path,
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
        )
        opened = os.fstat(file_fd)
        fingerprint = _stat_fingerprint(opened)
        if (
            not stat.S_ISREG(lexical_before.st_mode)
            or lexical_before.st_nlink != 1
            or not stat.S_ISREG(opened.st_mode)
            or opened.st_nlink != 1
            or _stat_fingerprint(lexical_before) != fingerprint
        ):
            return (
                None,
                "source changed or is not a single-link regular file",
                None,
            )
        chunks: List[bytes] = []
        while True:
            chunk = os.read(file_fd, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        raw = b"".join(chunks)
        if (
            _stat_fingerprint(os.fstat(file_fd)) != fingerprint
            or _stat_fingerprint(path.lstat()) != fingerprint
            or len(raw) != opened.st_size
        ):
            return None, "source changed while it was being read", None
        return (
            raw,
            None,
            {
                "path": str(path),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "stat": list(fingerprint),
            },
        )
    except OSError as error:
        return None, str(error), None
    finally:
        if file_fd is not None:
            os.close(file_fd)


def _read_safe_project_file_snapshot(
    root: Path, relative_path: Any
) -> Tuple[Optional[bytes], Optional[str], Optional[Dict[str, Any]]]:
    if (
        not isinstance(relative_path, str)
        or not relative_path
        or Path(relative_path).is_absolute()
        or ".." in Path(relative_path).parts
    ):
        return None, "path must be project-relative without '..'", None
    opened_fds: List[int] = []
    directory_chain: List[
        Tuple[int, str, int, Tuple[int, ...]]
    ] = []
    file_fd: Optional[int] = None
    flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    try:
        root_fd = os.open(root, flags)
        opened_fds.append(root_fd)
        current_fd = root_fd
        parts = Path(relative_path).parts
        for part in parts[:-1]:
            lexical_before = os.stat(
                part, dir_fd=current_fd, follow_symlinks=False
            )
            next_fd = os.open(part, flags, dir_fd=current_fd)
            opened_fds.append(next_fd)
            opened = os.fstat(next_fd)
            if (
                not stat.S_ISDIR(lexical_before.st_mode)
                or not stat.S_ISDIR(opened.st_mode)
                or _stat_fingerprint(lexical_before)
                != _stat_fingerprint(opened)
            ):
                return (
                    None,
                    "directory component changed or is not a real directory",
                    None,
                )
            directory_chain.append(
                (
                    current_fd,
                    part,
                    next_fd,
                    _stat_fingerprint(opened),
                )
            )
            current_fd = next_fd
        lexical_before = os.stat(
            parts[-1], dir_fd=current_fd, follow_symlinks=False
        )
        file_fd = os.open(
            parts[-1],
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=current_fd,
        )
        opened = os.fstat(file_fd)
        if (
            not stat.S_ISREG(lexical_before.st_mode)
            or lexical_before.st_nlink != 1
            or not stat.S_ISREG(opened.st_mode)
            or opened.st_nlink != 1
            or _stat_fingerprint(lexical_before)
            != _stat_fingerprint(opened)
        ):
            return (
                None,
                "target changed or is not a single-link regular file",
                None,
            )
        chunks = []
        while True:
            chunk = os.read(file_fd, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        raw = b"".join(chunks)
        opened_after = os.fstat(file_fd)
        lexical_after = os.stat(
            parts[-1], dir_fd=current_fd, follow_symlinks=False
        )
        opened_fingerprint = _stat_fingerprint(opened)
        if (
            _stat_fingerprint(opened_after) != opened_fingerprint
            or _stat_fingerprint(lexical_after) != opened_fingerprint
            or len(raw) != opened.st_size
        ):
            return None, "target changed while it was being read", None
        for (
            parent_fd,
            part,
            child_fd,
            expected_fingerprint,
        ) in directory_chain:
            lexical_after = os.stat(
                part, dir_fd=parent_fd, follow_symlinks=False
            )
            if (
                _stat_fingerprint(os.fstat(child_fd))
                != expected_fingerprint
                or _stat_fingerprint(lexical_after)
                != expected_fingerprint
            ):
                return (
                    None,
                    "directory component changed while target was read",
                    None,
                )
        return (
            raw,
            None,
            {
                "path": relative_path,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "stat": list(opened_fingerprint),
                "directory_stats": [
                    {
                        "name": part,
                        "stat": list(expected_fingerprint),
                    }
                    for _, part, _, expected_fingerprint in directory_chain
                ],
            },
        )
    except OSError as error:
        return None, str(error), None
    finally:
        if file_fd is not None:
            os.close(file_fd)
        for descriptor in reversed(opened_fds):
            os.close(descriptor)


def _safe_directory_snapshot(
    root: Path, directory: Path
) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    failures: List[Dict[str, Any]] = []
    try:
        relative_directory = directory.relative_to(root)
    except ValueError:
        return None, [
            {
                "code": "unsafe-archive-tree-path",
                "path": str(directory),
                "message": "archive directory must be inside project root",
            }
        ]
    if not relative_directory.parts:
        return None, [
            {
                "code": "unsafe-archive-tree-path",
                "path": str(directory),
                "message": "project root cannot be used as an archive tree",
            }
        ]

    directory_flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    root_fd: Optional[int] = None
    path_fds: List[int] = []
    path_chain: List[
        Tuple[int, str, int, Tuple[int, ...]]
    ] = []
    records: List[Dict[str, Any]] = []
    revision_records: List[Dict[str, Any]] = []
    file_bytes: Dict[str, bytes] = {}

    def failure(code: str, path: str, message: str) -> None:
        failures.append(
            {"code": code, "path": path, "message": message}
        )

    def visit(
        directory_fd: int,
        relative_parts: Tuple[str, ...],
    ) -> None:
        directory_before = os.fstat(directory_fd)
        directory_fingerprint = _stat_fingerprint(directory_before)
        try:
            names_before = sorted(os.listdir(directory_fd))
        except OSError as error:
            failure(
                "archive-tree-unreadable",
                "/".join(relative_parts),
                str(error),
            )
            return
        for name in names_before:
            entry_parts = relative_parts + (name,)
            entry_relative = "/".join(entry_parts)
            try:
                lexical_before = os.stat(
                    name,
                    dir_fd=directory_fd,
                    follow_symlinks=False,
                )
            except OSError as error:
                failure(
                    "archive-tree-unreadable",
                    entry_relative,
                    str(error),
                )
                continue
            entry_fingerprint = _stat_fingerprint(lexical_before)
            if stat.S_ISDIR(lexical_before.st_mode):
                child_fd: Optional[int] = None
                try:
                    child_fd = os.open(
                        name, directory_flags, dir_fd=directory_fd
                    )
                    child_opened = os.fstat(child_fd)
                    if (
                        not stat.S_ISDIR(child_opened.st_mode)
                        or _stat_fingerprint(child_opened)
                        != entry_fingerprint
                    ):
                        failure(
                            "unsafe-archive-tree-entry",
                            entry_relative,
                            "directory changed while it was opened",
                        )
                        continue
                    records.append(
                        {
                            "path": entry_relative,
                            "kind": "directory",
                        }
                    )
                    revision_records.append(
                        {
                            "path": entry_relative,
                            "kind": "directory",
                            "stat": list(entry_fingerprint),
                        }
                    )
                    visit(child_fd, entry_parts)
                    lexical_after = os.stat(
                        name,
                        dir_fd=directory_fd,
                        follow_symlinks=False,
                    )
                    if (
                        _stat_fingerprint(os.fstat(child_fd))
                        != entry_fingerprint
                        or _stat_fingerprint(lexical_after)
                        != entry_fingerprint
                    ):
                        failure(
                            "archive-tree-revision-drift",
                            entry_relative,
                            "directory changed during snapshot capture",
                        )
                except OSError as error:
                    failure(
                        "archive-tree-unreadable",
                        entry_relative,
                        str(error),
                    )
                finally:
                    if child_fd is not None:
                        os.close(child_fd)
                continue
            if not stat.S_ISREG(lexical_before.st_mode):
                failure(
                    "unsafe-archive-tree-entry",
                    entry_relative,
                    (
                        "archive entries must be directories or "
                        "single-link regular files"
                    ),
                )
                continue
            if lexical_before.st_nlink != 1:
                failure(
                    "unsafe-archive-tree-entry",
                    entry_relative,
                    "archive files must have exactly one hard link",
                )
                continue
            file_fd: Optional[int] = None
            try:
                file_fd = os.open(
                    name,
                    os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
                    dir_fd=directory_fd,
                )
                file_opened = os.fstat(file_fd)
                if (
                    not stat.S_ISREG(file_opened.st_mode)
                    or file_opened.st_nlink != 1
                    or _stat_fingerprint(file_opened)
                    != entry_fingerprint
                ):
                    failure(
                        "unsafe-archive-tree-entry",
                        entry_relative,
                        "file changed while it was opened",
                    )
                    continue
                chunks: List[bytes] = []
                while True:
                    chunk = os.read(file_fd, 1024 * 1024)
                    if not chunk:
                        break
                    chunks.append(chunk)
                raw = b"".join(chunks)
                file_after = os.fstat(file_fd)
                lexical_after = os.stat(
                    name,
                    dir_fd=directory_fd,
                    follow_symlinks=False,
                )
                if (
                    _stat_fingerprint(file_after) != entry_fingerprint
                    or _stat_fingerprint(lexical_after)
                    != entry_fingerprint
                    or len(raw) != file_opened.st_size
                ):
                    failure(
                        "archive-tree-revision-drift",
                        entry_relative,
                        "file changed during snapshot capture",
                    )
                    continue
                digest = hashlib.sha256(raw).hexdigest()
                records.append(
                    {
                        "path": entry_relative,
                        "kind": "file",
                        "sha256": digest,
                    }
                )
                revision_records.append(
                    {
                        "path": entry_relative,
                        "kind": "file",
                        "sha256": digest,
                        "stat": list(entry_fingerprint),
                    }
                )
                file_bytes[entry_relative] = raw
            except OSError as error:
                failure(
                    "archive-tree-unreadable",
                    entry_relative,
                    str(error),
                )
            finally:
                if file_fd is not None:
                    os.close(file_fd)
        try:
            names_after = sorted(os.listdir(directory_fd))
            directory_after = os.fstat(directory_fd)
        except OSError as error:
            failure(
                "archive-tree-unreadable",
                "/".join(relative_parts),
                str(error),
            )
            return
        if (
            names_after != names_before
            or _stat_fingerprint(directory_after)
            != directory_fingerprint
        ):
            failure(
                "archive-tree-membership-drift",
                "/".join(relative_parts),
                "directory membership changed during snapshot capture",
            )

    try:
        root_fd = os.open(root, directory_flags)
        current_fd = root_fd
        for part in relative_directory.parts:
            lexical_before = os.stat(
                part, dir_fd=current_fd, follow_symlinks=False
            )
            next_fd = os.open(part, directory_flags, dir_fd=current_fd)
            path_fds.append(next_fd)
            opened = os.fstat(next_fd)
            if (
                not stat.S_ISDIR(lexical_before.st_mode)
                or not stat.S_ISDIR(opened.st_mode)
                or _stat_fingerprint(lexical_before)
                != _stat_fingerprint(opened)
            ):
                failure(
                    "unsafe-archive-tree-entry",
                    str(relative_directory),
                    "archive path changed or contains a symlink",
                )
                break
            path_chain.append(
                (
                    current_fd,
                    part,
                    next_fd,
                    _stat_fingerprint(opened),
                )
            )
            current_fd = next_fd
        else:
            visit(
                current_fd,
                tuple(relative_directory.as_posix().split("/")),
            )
            for (
                parent_fd,
                part,
                child_fd,
                expected_fingerprint,
            ) in path_chain:
                lexical_after = os.stat(
                    part,
                    dir_fd=parent_fd,
                    follow_symlinks=False,
                )
                if (
                    _stat_fingerprint(os.fstat(child_fd))
                    != expected_fingerprint
                    or _stat_fingerprint(lexical_after)
                    != expected_fingerprint
                ):
                    failure(
                        "archive-tree-revision-drift",
                        str(relative_directory),
                        "archive path changed during snapshot capture",
                    )
    except OSError as error:
        failure(
            "archive-tree-unreadable",
            str(relative_directory),
            str(error),
        )
    finally:
        for descriptor in reversed(path_fds):
            os.close(descriptor)
        if root_fd is not None:
            os.close(root_fd)

    if failures:
        return None, failures
    records.sort(key=lambda item: (item["path"], item["kind"]))
    revision_records.sort(
        key=lambda item: (item["path"], item["kind"])
    )
    return (
        {
            "directory": relative_directory.as_posix(),
            "tree_sha256": _canonical_digest(records),
            "revision_sha256": _canonical_digest(revision_records),
            "files": file_bytes,
            "manifest": records,
        },
        [],
    )


def _safe_directory_digest(
    root: Path, directory: Path
) -> Tuple[Optional[str], List[Dict[str, Any]]]:
    snapshot, failures = _safe_directory_snapshot(root, directory)
    return (
        snapshot.get("tree_sha256")
        if isinstance(snapshot, dict)
        else None,
        failures,
    )


def _terminal_source_snapshot_failures(
    root: Path,
    source_index: Dict[str, Any],
    current_documents: Dict[str, Dict[str, Any]],
) -> List[Dict[str, Any]]:
    failures: List[Dict[str, Any]] = []
    descriptors = source_index.get("source_inputs", [])
    allow_outside_root = (
        source_index.get("allow_outside_root") is True
    )
    try:
        discovered = discover_from_descriptors(
            root,
            descriptors,
            allow_outside_root=allow_outside_root,
            require_nonempty=False,
        )
    except (OSError, ValueError) as error:
        return [
            {
                "code": "source-terminal-discovery-failure",
                "message": str(error),
            }
        ]
    expected_paths = {
        str(resolve_portable_path(root, document["path"]).resolve())
        for document in current_documents.values()
    }
    actual_paths = {str(path.resolve()) for path in discovered}
    if actual_paths != expected_paths:
        failures.append(
            {
                "code": "source-terminal-membership-drift",
                "expected": sorted(expected_paths),
                "actual": sorted(actual_paths),
                "message": (
                    "source discovery membership changed during packet "
                    "resolution"
                ),
            }
        )
    for document in current_documents.values():
        stored_path = document["path"]
        if Path(stored_path).is_absolute():
            raw, error, revision = (
                _read_stable_absolute_file_snapshot(
                    Path(stored_path)
                )
            )
        else:
            raw, error, revision = (
                _read_safe_project_file_snapshot(root, stored_path)
            )
        captured_revision = document.get("_revision_snapshot")
        if (
            error is not None
            or raw is None
            or revision is None
            or not isinstance(captured_revision, dict)
        ):
            failures.append(
                {
                    "code": "source-terminal-unreadable",
                    "path": stored_path,
                    "message": error,
                }
            )
            continue
        if (
            revision.get("sha256")
            != captured_revision.get("sha256")
            or revision.get("stat") != captured_revision.get("stat")
        ):
            failures.append(
                {
                    "code": "source-terminal-revision-drift",
                    "path": stored_path,
                    "expected": captured_revision.get("sha256"),
                    "actual": revision.get("sha256"),
                    "message": (
                        "source changed after freshness validation or "
                        "excerpt materialization"
                    ),
                }
            )
    try:
        final_discovered = discover_from_descriptors(
            root,
            descriptors,
            allow_outside_root=allow_outside_root,
            require_nonempty=False,
        )
    except (OSError, ValueError) as error:
        failures.append(
            {
                "code": "source-terminal-discovery-failure",
                "message": str(error),
            }
        )
    else:
        final_paths = {
            str(path.resolve()) for path in final_discovered
        }
        if final_paths != actual_paths:
            failures.append(
                {
                    "code": "source-terminal-membership-race",
                    "expected": sorted(actual_paths),
                    "actual": sorted(final_paths),
                    "message": (
                        "source membership changed during terminal "
                        "revision fencing"
                    ),
                }
            )
    return failures


def _terminal_archive_snapshot_failures(
    root: Path,
    captured: Sequence[Tuple[Path, Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    failures: List[Dict[str, Any]] = []
    for directory, expected in captured:
        actual, snapshot_failures = _safe_directory_snapshot(
            root, directory
        )
        failures.extend(snapshot_failures)
        if (
            actual is not None
            and (
                actual.get("tree_sha256")
                != expected.get("tree_sha256")
                or actual.get("revision_sha256")
                != expected.get("revision_sha256")
            )
        ):
            failures.append(
                {
                    "code": "archive-terminal-revision-drift",
                    "path": str(directory.relative_to(root)),
                    "expected_tree_sha256": expected.get(
                        "tree_sha256"
                    ),
                    "actual_tree_sha256": actual.get("tree_sha256"),
                    "message": (
                        "archive changed after authoritative dependency "
                        "materialization"
                    ),
                }
            )
    return failures


def _terminal_main_spec_snapshot_failures(
    root: Path,
    snapshots: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    failures: List[Dict[str, Any]] = []
    for snapshot in snapshots:
        path = snapshot.get("path")
        expected_state = snapshot.get("actual_state")
        if not isinstance(path, str):
            continue
        if expected_state == "absent":
            try:
                resolve_portable_path(root, path).lstat()
            except FileNotFoundError:
                continue
            except OSError as error:
                failures.append(
                    {
                        "code": "main-spec-terminal-unreadable",
                        "path": path,
                        "message": str(error),
                    }
                )
            else:
                failures.append(
                    {
                        "code": "main-spec-terminal-state-drift",
                        "path": path,
                        "expected": "absent",
                        "actual": "present",
                        "message": (
                            "main spec appeared after its precondition "
                            "snapshot"
                        ),
                    }
                )
            continue
        raw, error, revision = _read_safe_project_file_snapshot(
            root, path
        )
        captured_revision = snapshot.get("_revision_snapshot")
        if (
            error is not None
            or raw is None
            or revision is None
            or not isinstance(captured_revision, dict)
        ):
            failures.append(
                {
                    "code": "main-spec-terminal-unreadable",
                    "path": path,
                    "message": error,
                }
            )
            continue
        if (
            revision.get("sha256")
            != captured_revision.get("sha256")
            or revision.get("stat") != captured_revision.get("stat")
        ):
            failures.append(
                {
                    "code": "main-spec-terminal-revision-drift",
                    "capability": snapshot.get("capability"),
                    "path": path,
                    "expected": captured_revision.get("sha256"),
                    "actual": revision.get("sha256"),
                    "message": (
                        "main spec changed after its propose "
                        "precondition snapshot"
                    ),
                }
            )
    return failures


def _read_external_trust_policy(
    root: Path, policy_path: Optional[Path]
) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    if policy_path is None:
        return None, [
            {
                "code": "gate-trust-policy-missing",
                "message": "supplemental outcome checks require an explicit external trust policy",
            }
        ]
    if not Path(policy_path).is_absolute():
        return None, [
            {
                "code": "gate-trust-policy-not-absolute",
                "path": str(policy_path),
                "message": (
                    "gate trust policy path must be explicitly absolute; "
                    "relative paths are never resolved into trust roots"
                ),
            }
        ]
    lexical_absolute = Path(os.path.abspath(os.fspath(policy_path)))
    absolute = Path(os.path.realpath(str(lexical_absolute)))
    root_absolute = Path(os.path.realpath(os.fspath(root)))
    try:
        if os.path.commonpath(
            [str(root_absolute), str(absolute)]
        ) == str(root_absolute):
            return None, [
                {
                    "code": "gate-trust-policy-inside-project",
                    "path": str(absolute),
                    "message": "gate trust policy must be selected from outside the project root",
                }
            ]
    except ValueError:
        pass
    try:
        lexical_metadata = lexical_absolute.lstat()
        if stat.S_ISLNK(lexical_metadata.st_mode):
            raise ValueError("policy path itself cannot be a symlink")
        metadata = absolute.lstat()
        if (
            stat.S_ISLNK(metadata.st_mode)
            or not stat.S_ISREG(metadata.st_mode)
            or metadata.st_nlink != 1
        ):
            raise ValueError(
                "policy must be a non-symlink single-link regular file"
            )
        file_fd = os.open(
            absolute,
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
        )
        try:
            opened = os.fstat(file_fd)
            if (
                opened.st_dev != metadata.st_dev
                or opened.st_ino != metadata.st_ino
                or opened.st_nlink != 1
            ):
                raise ValueError("policy changed while opening")
            chunks = []
            while True:
                chunk = os.read(file_fd, 1024 * 1024)
                if not chunk:
                    break
                chunks.append(chunk)
        finally:
            os.close(file_fd)
        policy = json.loads(b"".join(chunks).decode("utf-8"))
    except (OSError, ValueError, UnicodeError, json.JSONDecodeError) as error:
        return None, [
            {
                "code": "gate-trust-policy-unreadable",
                "path": str(absolute),
                "message": str(error),
            }
        ]
    if (
        not isinstance(policy, dict)
        or set(policy) != {"schema_version", "kind", "verifiers"}
        or policy.get("schema_version") != "1.0"
        or policy.get("kind") != "openspec-gate-trust-policy"
        or not isinstance(policy.get("verifiers"), list)
    ):
        return None, [
            {
                "code": "gate-trust-policy-schema",
                "path": str(absolute),
                "message": "trust policy must exactly match schema 1.0",
            }
        ]
    return policy, []


def _external_executable_sha256(path: Path) -> str:
    if not path.is_absolute():
        raise ValueError("verifier executable path must be absolute")
    metadata = path.lstat()
    if (
        stat.S_ISLNK(metadata.st_mode)
        or not stat.S_ISREG(metadata.st_mode)
        or metadata.st_nlink != 1
    ):
        raise ValueError(
            "verifier executable must be a non-symlink single-link regular file"
        )
    file_fd = os.open(
        path,
        os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
    )
    digest = hashlib.sha256()
    try:
        opened = os.fstat(file_fd)
        if (
            opened.st_dev != metadata.st_dev
            or opened.st_ino != metadata.st_ino
            or opened.st_nlink != 1
        ):
            raise ValueError("verifier executable changed while opening")
        while True:
            chunk = os.read(file_fd, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    finally:
        os.close(file_fd)
    return digest.hexdigest()


def _run_gate_verifier(
    root: Path,
    gate: Dict[str, Any],
    check: Any,
    verifier: Any,
    archive_set_sha256: str,
) -> Optional[str]:
    expected_verifier_fields = {
        "id",
        "check_id",
        "executable",
        "executable_sha256",
        "command",
        "timeout_seconds",
    }
    if (
        not isinstance(verifier, dict)
        or set(verifier) != expected_verifier_fields
    ):
        return "verifier policy fields are invalid"
    if (
        not isinstance(verifier.get("id"), str)
        or not verifier["id"]
        or not isinstance(verifier.get("check_id"), str)
        or not verifier["check_id"]
        or not isinstance(verifier.get("executable"), str)
        or not verifier["executable"]
        or not isinstance(verifier.get("executable_sha256"), str)
        or re.fullmatch(
            r"[0-9a-f]{64}", verifier["executable_sha256"]
        )
        is None
        or not isinstance(verifier.get("command"), str)
        or not verifier["command"]
        or isinstance(verifier.get("timeout_seconds"), bool)
        or not isinstance(verifier.get("timeout_seconds"), int)
        or not 1 <= verifier["timeout_seconds"] <= 120
    ):
        return "verifier policy field types or values are invalid"
    expected_check_fields = {
        "id",
        "verifier",
        "evidence_path",
        "evidence_sha256",
        "subject",
        "producer",
        "command",
        "observed_at",
        "commit",
    }
    if not isinstance(check, dict) or set(check) != expected_check_fields:
        return "outcome check fields are invalid"
    string_fields = expected_check_fields
    if any(
        not isinstance(check.get(field), str) or not check[field]
        for field in string_fields
    ):
        return "outcome check fields must be non-empty strings"
    evidence_path = check["evidence_path"]
    portable_path = PurePosixPath(evidence_path)
    if (
        "\\" in evidence_path
        or portable_path.is_absolute()
        or any(part in {"", ".", ".."} for part in evidence_path.split("/"))
        or str(portable_path) != evidence_path
    ):
        return "evidence_path must be a normalized portable project-relative path"
    if re.fullmatch(r"[0-9a-f]{64}", check["evidence_sha256"]) is None:
        return "evidence_sha256 must be a lowercase SHA-256 digest"
    if (
        check["id"] != verifier["check_id"]
        or check["verifier"] != verifier["id"]
        or check["producer"] != verifier["id"]
        or check["command"] != verifier["command"]
        or check["subject"] != gate.get("milestone")
        or re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z",
            check["observed_at"],
        )
        is None
        or re.fullmatch(
            r"(?:[0-9a-f]{40}|[0-9a-f]{64})", check["commit"]
        )
        is None
    ):
        return "outcome check metadata does not match the trusted verifier/gate"
    executable = Path(verifier["executable"])
    try:
        actual_executable_sha = _external_executable_sha256(executable)
    except (OSError, ValueError) as error:
        return str(error)
    if actual_executable_sha != verifier["executable_sha256"]:
        return "verifier executable digest differs from external trust policy"
    evidence_bytes, error = _read_safe_project_file(
        root, evidence_path
    )
    if error is not None or evidence_bytes is None:
        return "evidence artifact is unreadable: {}".format(error)
    evidence_sha = hashlib.sha256(evidence_bytes).hexdigest()
    if evidence_sha != check["evidence_sha256"]:
        return "evidence artifact digest differs from the receipt"
    try:
        evidence = json.loads(evidence_bytes.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        return "evidence artifact is not canonical JSON: {}".format(error)
    expected_evidence_fields = {
        "schema_version",
        "kind",
        "check_id",
        "gate",
        "subject",
        "archive_set_sha256",
        "producer",
        "command",
        "observed_at",
        "commit",
        "outcome",
    }
    if (
        not isinstance(evidence, dict)
        or set(evidence) != expected_evidence_fields
    ):
        return "evidence artifact fields do not match the canonical gate envelope"
    evidence_bindings = {
        "schema_version": "1.0",
        "kind": "openspec-gate-outcome-evidence",
        "check_id": check["id"],
        "gate": gate.get("id"),
        "subject": gate.get("milestone"),
        "archive_set_sha256": archive_set_sha256,
        "producer": verifier["id"],
        "command": verifier["command"],
        "observed_at": check["observed_at"],
        "commit": check["commit"],
    }
    if any(
        evidence.get(field) != expected
        for field, expected in evidence_bindings.items()
    ):
        return (
            "evidence envelope does not bind the receipt revision, "
            "verifier, gate, milestone, and archive set"
        )
    outcome = evidence.get("outcome")
    if not (
        isinstance(outcome, str)
        and bool(outcome.strip())
        or isinstance(outcome, (dict, list))
        and bool(outcome)
    ):
        return "evidence envelope outcome must be non-empty text/object/array"
    timeout = verifier["timeout_seconds"]
    arguments = [
        str(executable),
        "--root",
        str(root),
        "--evidence",
        str(root / evidence_path),
        "--check-id",
        check["id"],
        "--gate",
        gate["id"],
        "--milestone",
        gate["milestone"],
        "--archive-set-sha256",
        archive_set_sha256,
        "--evidence-sha256",
        evidence_sha,
        "--revision",
        check["commit"],
    ]
    try:
        process = subprocess.run(
            arguments,
            cwd=str(root),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
            env={**os.environ, "NO_COLOR": "1"},
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return "trusted verifier execution failed: {}".format(error)
    try:
        after_executable_sha = _external_executable_sha256(executable)
    except (OSError, ValueError) as error:
        return "verifier executable cannot be rechecked: {}".format(error)
    if after_executable_sha != actual_executable_sha:
        return "verifier executable changed during execution"
    if process.returncode != 0 or process.stderr:
        return "trusted verifier returned nonzero or stderr"
    try:
        result = json.loads(process.stdout.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        return "trusted verifier output is invalid JSON: {}".format(error)
    expected_result = {
        "valid": True,
        "verifier_id": verifier["id"],
        "check_id": check["id"],
        "subject": gate["milestone"],
        "evidence_sha256": evidence_sha,
        "archive_set_sha256": archive_set_sha256,
        "revision": check["commit"],
    }
    if result != expected_result:
        return (
            "trusted verifier output does not bind the exact evidence, "
            "archive set, and revision"
        )
    return None


def _archived_change_directory(
    root: Path, change_name: str, *, required: bool = True
) -> Tuple[Optional[Path], List[Dict[str, Any]]]:
    failures: List[Dict[str, Any]] = []
    archive_parent = root / "openspec" / "changes" / "archive"
    current = root
    for part in ("openspec", "changes", "archive"):
        current = current / part
        try:
            metadata = current.lstat()
        except FileNotFoundError:
            if not required:
                return None, []
            return None, [
                {
                    "code": "archive-root-unreadable",
                    "change": change_name,
                    "path": str(current.relative_to(root)),
                    "message": "required archive path does not exist",
                }
            ]
        except OSError as error:
            return None, [
                {
                    "code": "archive-root-unreadable",
                    "change": change_name,
                    "path": str(current.relative_to(root)),
                    "message": str(error),
                }
            ]
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(
            metadata.st_mode
        ):
            return None, [
                {
                    "code": "unsafe-archive-root",
                    "change": change_name,
                    "path": str(current.relative_to(root)),
                    "message": "archive path components must be real directories, never symlinks",
                }
            ]
    pattern = re.compile(
        r"^\d{{4}}-\d{{2}}-\d{{2}}-{}$".format(
            re.escape(change_name)
        )
    )
    matches = []
    try:
        entries = list(archive_parent.iterdir())
    except OSError as error:
        return None, [
            {
                "code": "archive-root-unreadable",
                "change": change_name,
                "message": str(error),
            }
        ]
    for entry in entries:
        if not pattern.fullmatch(entry.name):
            continue
        try:
            metadata = entry.lstat()
        except OSError as error:
            failures.append(
                {
                    "code": "archive-directory-entry-unreadable",
                    "change": change_name,
                    "path": str(entry.relative_to(root)),
                    "message": str(error),
                }
            )
            continue
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(
            metadata.st_mode
        ):
            failures.append(
                {
                    "code": "unsafe-archive-directory",
                    "change": change_name,
                    "path": str(entry.relative_to(root)),
                    "message": "matching archive target must be a real directory",
                }
            )
            continue
        matches.append(entry)
    if len(matches) == 0 and not required and not failures:
        return None, []
    if len(matches) != 1:
        failures.append(
            {
                "code": "archive-directory-closure",
                "change": change_name,
                "actual": [
                    str(match.relative_to(root)) for match in matches
                ],
                "message": "exactly one YYYY-MM-DD-<change> archive directory is required",
            }
        )
        return None, failures
    active = root / "openspec" / "changes" / change_name
    try:
        active.lstat()
    except FileNotFoundError:
        pass
    except OSError as error:
        failures.append(
            {
                "code": "active-change-state-unreadable",
                "change": change_name,
                "message": str(error),
            }
        )
    else:
        failures.append(
            {
                "code": "active-change-still-present",
                "change": change_name,
                "message": "archived change must not remain active",
            }
        )
    return matches[0], failures


def _target_archive_precondition(
    root: Path, change_name: str
) -> List[Dict[str, Any]]:
    archived, failures = _archived_change_directory(
        root, change_name, required=False
    )
    if archived is not None:
        failures.append(
            {
                "code": "target-change-already-archived",
                "change": change_name,
                "path": str(archived.relative_to(root)),
                "message": (
                    "an ordinary propose target must not already have a "
                    "canonical archive directory"
                ),
            }
        )
    return failures


def _authoritative_spec_validation_failures(
    root: Path,
    roadmap: Dict[str, Any],
) -> List[Dict[str, Any]]:
    try:
        strict_specs = run_openspec_json(
            root,
            ["validate", "--specs", "--strict", "--json"],
            str(roadmap.get("openspec", {}).get("version", "")),
        )
    except OpenSpecExecutionError as error:
        return [
            {
                "code": "authoritative-spec-validation-failed",
                "message": str(error),
            }
        ]
    if strict_specs["report"].get("summary", {}).get(
        "totals", {}
    ).get("failed") != 0:
        return [
            {
                "code": "authoritative-spec-validation-failed",
                "message": (
                    "strict main-spec validation reported failures"
                ),
            }
        ]
    return []


def _has_applicable_stage_gate(
    roadmap: Dict[str, Any], change: Dict[str, Any]
) -> bool:
    positions = {
        stage: index
        for index, stage in enumerate(
            roadmap.get("stage_order", [])
        )
    }
    target_position = positions.get(change.get("stage"), -1)
    return any(
        positions.get(gate.get("to_stage"), 10**9)
        <= target_position
        for gate in roadmap.get("stage_gates", [])
        if isinstance(gate, dict)
    )


def _parsed_operation_keys(parsed: Dict[str, Any]) -> List[Tuple[str, ...]]:
    result: List[Tuple[str, ...]] = []
    for operation in ("ADDED", "MODIFIED", "REMOVED"):
        result.extend(
            (operation, item["name"]) for item in parsed[operation]
        )
    result.extend(
        ("RENAMED", item["from"], item["to"])
        for item in parsed["RENAMED"]
    )
    return result


def _roadmap_operation_keys(impact: Dict[str, Any]) -> List[Tuple[str, ...]]:
    result = []
    for operation in impact.get("requirement_ops", []):
        if operation.get("op") == "RENAMED":
            result.append(
                ("RENAMED", operation.get("from"), operation.get("to"))
            )
        else:
            result.append(
                (operation.get("op"), operation.get("requirement"))
            )
    return result


def _verify_change_artifact_envelope(
    root: Path,
    change_name: str,
    change_directory: Path,
    snapshot: Dict[str, Any],
    expected_schema: str,
    *,
    closure_code: str,
    schema_code: str,
) -> List[Dict[str, Any]]:
    """Verify proposal artifacts from the same pinned directory snapshot."""

    failures: List[Dict[str, Any]] = []
    change_prefix = change_directory.relative_to(root).as_posix()
    manifest_by_path = {
        record.get("path"): record
        for record in snapshot.get("manifest", [])
        if isinstance(record, dict)
        and isinstance(record.get("path"), str)
    }
    required_files = {
        "{}/.openspec.yaml".format(change_prefix),
        "{}/proposal.md".format(change_prefix),
        "{}/design.md".format(change_prefix),
        "{}/tasks.md".format(change_prefix),
    }
    missing_or_empty = [
        path
        for path in sorted(required_files)
        if manifest_by_path.get(path, {}).get("kind") != "file"
        or not isinstance(snapshot.get("files", {}).get(path), bytes)
        or not snapshot["files"][path].strip()
    ]
    if missing_or_empty:
        failures.append(
            {
                "code": closure_code,
                "change": change_name,
                "expected_nonempty_files": sorted(required_files),
                "missing_or_empty": missing_or_empty,
                "message": (
                    "artifact authority requires non-empty config, "
                    "proposal, design, and tasks bytes from the same "
                    "pinned directory snapshot"
                ),
            }
        )

    config_path = "{}/.openspec.yaml".format(change_prefix)
    config_bytes = snapshot.get("files", {}).get(config_path)
    try:
        config_text = (
            config_bytes.decode("utf-8")
            if isinstance(config_bytes, bytes)
            else ""
        )
    except UnicodeDecodeError:
        config_text = ""
    schema_values = [
        match.group(1)
        for line in config_text.splitlines()
        for match in [
            re.fullmatch(r"schema:[ \t]*(\S+)[ \t]*", line)
        ]
        if match is not None
    ]
    if schema_values != [expected_schema]:
        failures.append(
            {
                "code": schema_code,
                "change": change_name,
                "path": config_path,
                "expected": expected_schema,
                "actual": schema_values,
                "message": (
                    ".openspec.yaml must contain exactly one "
                    "column-zero schema binding equal to the canonical "
                    "roadmap schema"
                ),
            }
        )
    return failures


def _verify_archived_delta(
    root: Path,
    roadmap_change: Dict[str, Any],
    archive_directory: Path,
    archive_snapshot: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    failures: List[Dict[str, Any]] = []
    parsed_by_capability: Dict[str, Dict[str, Any]] = {}
    impact_by_capability = {
        impact["capability"]: impact
        for impact in roadmap_change.get("capability_impacts", [])
    }
    snapshot = archive_snapshot
    if snapshot is None:
        snapshot, snapshot_failures = _safe_directory_snapshot(
            root, archive_directory
        )
        failures.extend(snapshot_failures)
    if not isinstance(snapshot, dict):
        return {}, [
            *failures,
            *(
                []
                if failures
                else [
                    {
                        "code": "archived-delta-root-unreadable",
                        "change": roadmap_change["name"],
                        "message": (
                            "archive snapshot could not be captured"
                        ),
                    }
                ]
            ),
        ]
    archive_relative = archive_directory.relative_to(root).as_posix()
    delta_root_relative = "{}/specs".format(archive_relative)
    manifest = snapshot.get("manifest", [])
    manifest_by_path = {
        record.get("path"): record
        for record in manifest
        if isinstance(record, dict)
        and isinstance(record.get("path"), str)
    }
    if manifest_by_path.get(delta_root_relative, {}).get(
        "kind"
    ) != "directory":
        failures.append(
            {
                "code": "archived-delta-root-unreadable",
                "change": roadmap_change["name"],
                "path": delta_root_relative,
                "message": "archive snapshot has no real specs directory",
            }
        )
    expected_delta_paths: Set[str] = {delta_root_relative}
    actual_capabilities: Set[str] = set()
    for capability in sorted(impact_by_capability):
        capability_relative = "{}/{}".format(
            delta_root_relative, capability
        )
        delta_relative = "{}/spec.md".format(capability_relative)
        expected_delta_paths.update(
            {capability_relative, delta_relative}
        )
        if manifest_by_path.get(capability_relative, {}).get(
            "kind"
        ) == "directory":
            actual_capabilities.add(capability)
        else:
            failures.append(
                {
                    "code": "archived-delta-directory-unreadable",
                    "change": roadmap_change["name"],
                    "capability": capability,
                    "path": capability_relative,
                    "message": (
                        "archive snapshot has no real capability directory"
                    ),
                }
            )
            continue
        impact = impact_by_capability.get(capability)
        delta_bytes = snapshot.get("files", {}).get(delta_relative)
        if (
            manifest_by_path.get(delta_relative, {}).get("kind")
            != "file"
            or not isinstance(delta_bytes, bytes)
        ):
            failures.append(
                {
                    "code": "archived-delta-unreadable",
                    "capability": capability,
                    "path": delta_relative,
                    "message": (
                        "delta spec is absent from the pinned archive "
                        "byte manifest"
                    ),
                }
            )
            continue
        try:
            delta_text = delta_bytes.decode("utf-8")
        except UnicodeDecodeError as error:
            failures.append(
                {
                    "code": "archived-delta-invalid-utf8",
                    "change": roadmap_change["name"],
                    "capability": capability,
                    "path": delta_relative,
                    "message": str(error),
                }
            )
            continue
        parsed_delta = parse_delta_spec(delta_text)
        if parsed_delta["errors"]:
            failures.append(
                {
                    "code": "archived-delta-invalid",
                    "capability": capability,
                    "message": "; ".join(parsed_delta["errors"]),
                }
            )
            continue
        parsed_by_capability[capability] = parsed_delta
        if sorted(_parsed_operation_keys(parsed_delta)) != sorted(
            _roadmap_operation_keys(impact)
        ):
            failures.append(
                {
                    "code": "archived-delta-operation-mismatch",
                    "capability": capability,
                    "message": "archived delta operations differ from the canonical roadmap",
                }
            )
        roadmap_removed = {
            operation.get("requirement"): operation
            for operation in impact.get("requirement_ops", [])
            if isinstance(operation, dict)
            and operation.get("op") == "REMOVED"
            and isinstance(operation.get("requirement"), str)
        }
        archived_removed = {
            operation.get("name"): operation
            for operation in parsed_delta.get("REMOVED", [])
            if isinstance(operation, dict)
            and isinstance(operation.get("name"), str)
        }
        for requirement in sorted(
            set(roadmap_removed) & set(archived_removed)
        ):
            for field in ("reason", "migration"):
                expected = roadmap_removed[requirement].get(field)
                actual = archived_removed[requirement].get(field)
                if actual == expected:
                    continue
                failures.append(
                    {
                        "code": "archived-removed-metadata-mismatch",
                        "change": roadmap_change["name"],
                        "capability": capability,
                        "requirement": requirement,
                        "field": field,
                        "expected": expected,
                        "actual": actual,
                        "message": (
                            "archived REMOVED {} must exactly match the "
                            "canonical roadmap operation"
                        ).format(field),
                    }
                )
        conflicts = requirement_operation_conflicts(
            impact.get("requirement_ops", [])
        )
        for conflict in conflicts:
            failures.append(
                {
                    "code": conflict["code"],
                    "change": roadmap_change["name"],
                    "capability": capability,
                    "message": conflict["message"],
                }
            )
    actual_delta_paths = {
        path
        for path in manifest_by_path
        if path == delta_root_relative
        or path.startswith(delta_root_relative + "/")
    }
    actual_direct_capabilities = {
        PurePosixPath(path).name
        for path, record in manifest_by_path.items()
        if PurePosixPath(path).parent.as_posix()
        == delta_root_relative
        and record.get("kind") == "directory"
    }
    if actual_direct_capabilities != set(impact_by_capability):
        failures.append(
            {
                "code": "archived-delta-capability-closure",
                "change": roadmap_change["name"],
                "expected": sorted(impact_by_capability),
                "actual": sorted(actual_direct_capabilities),
                "message": "archived delta capabilities must exactly match roadmap impacts",
            }
        )
    if actual_delta_paths != expected_delta_paths:
        failures.append(
            {
                "code": "archived-delta-file-closure",
                "change": roadmap_change["name"],
                "expected": sorted(expected_delta_paths),
                "actual": sorted(actual_delta_paths),
                "message": (
                    "archive specs tree must contain exactly one spec.md "
                    "for every roadmap capability impact"
                ),
            }
        )
    return parsed_by_capability, failures


def _rename_requirement_raw(
    raw: str, old_name: str, new_name: str
) -> Optional[str]:
    old_heading = "### Requirement: {}".format(old_name)
    new_heading = "### Requirement: {}".format(new_name)
    lines = raw.splitlines()
    if not lines or lines[0] != old_heading:
        return None
    lines[0] = new_heading
    return "\n".join(lines).rstrip() + "\n"


def _openspec_16_rebuilt_requirement_raw(raw: str) -> str:
    """Mirror the whitespace rewrite performed by OpenSpec 1.6 apply."""

    return re.sub(r"\n{3,}", "\n\n", raw).rstrip() + "\n"


def _parsed_spec_shell(
    parsed: Dict[str, Any],
    content: str,
    *,
    rebuilt: bool,
) -> Dict[str, Any]:
    purpose = str(parsed.get("purpose", ""))
    if rebuilt:
        purpose = re.sub(r"\n{3,}", "\n\n", purpose)
    sections = list(parsed.get("sections", []))

    def rebuilt_fragment(value: str) -> str:
        normalized = normalize_markdown_block(value)
        if rebuilt:
            normalized = re.sub(r"\n{3,}", "\n\n", normalized)
        return normalized

    def section_contract(section: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "title": section["title"],
            "raw": (
                _openspec_16_rebuilt_requirement_raw(section["raw"])
                if rebuilt
                else section["raw"]
            ),
        }

    content_lines = (
        content.replace("\r\n", "\n")
        .replace("\r", "\n")
        .split("\n")
    )
    spans = parsed.get("spans", {})
    section_spans = spans.get("sections", [])
    first_section_start = (
        section_spans[0].get("start_line")
        if section_spans
        and isinstance(section_spans[0], dict)
        and isinstance(
            section_spans[0].get("start_line"), int
        )
        else None
    )
    document_prefix = rebuilt_fragment(
        "\n".join(
            content_lines[:first_section_start]
            if first_section_start is not None
            else content_lines
        )
    )
    requirement_sections = [
        section
        for section in sections
        if section.get("title") == "Requirements"
    ]
    requirement_prefix = ""
    requirement_suffix = ""
    requirement_interstitials: List[str] = []
    if len(requirement_sections) == 1:
        requirement_section_span = next(
            (
                section_span
                for section_span in section_spans
                if isinstance(section_span, dict)
                and section_span.get("title") == "Requirements"
            ),
            None,
        )
        requirement_spans = [
            item
            for item in spans.get("requirements", [])
            if isinstance(item, dict)
            and isinstance(item.get("start_line"), int)
            and isinstance(item.get("end_line"), int)
        ]
        if (
            isinstance(requirement_section_span, dict)
            and requirement_spans
        ):
            requirement_prefix = rebuilt_fragment(
                "\n".join(
                    content_lines[
                        requirement_section_span["start_line"] :
                        requirement_spans[0]["start_line"]
                    ]
                )
            )
            requirement_interstitials = [
                rebuilt_fragment(
                    "\n".join(
                        content_lines[
                            requirement_spans[index]["end_line"] :
                            requirement_spans[index + 1][
                                "start_line"
                            ]
                        ]
                    )
                )
                for index in range(len(requirement_spans) - 1)
            ]
            requirement_suffix = rebuilt_fragment(
                "\n".join(
                    content_lines[
                        requirement_spans[-1]["end_line"] :
                        requirement_section_span["end_line"]
                    ]
                )
            )
        elif isinstance(requirement_section_span, dict):
            requirement_prefix = rebuilt_fragment(
                "\n".join(
                    content_lines[
                        requirement_section_span["start_line"] :
                        requirement_section_span["end_line"]
                    ]
                )
            )

    return {
        "title": parsed.get("title"),
        "purpose": purpose,
        "document_prefix": document_prefix,
        "section_order": [
            section["title"] for section in sections
        ],
        "non_requirement_sections": [
            section_contract(section)
            for section in sections
            if section.get("title") != "Requirements"
        ],
        "extra_sections": [
            section_contract(section)
            for section in sections
            if section.get("title") not in {"Purpose", "Requirements"}
        ],
        "requirements_prefix": requirement_prefix,
        "requirements_suffix": requirement_suffix,
        "requirements_interstitials": requirement_interstitials,
    }


def _cumulative_initial_requirement_states(
    roadmap: Dict[str, Any],
    touched_capabilities: Set[str],
) -> Tuple[
    Dict[str, Dict[str, Dict[str, Any]]],
    Dict[str, Dict[str, Any]],
    Set[str],
    List[Dict[str, Any]],
]:
    states: Dict[str, Dict[str, Dict[str, Any]]] = {}
    spec_shells: Dict[str, Dict[str, Any]] = {}
    bound_capabilities: Set[str] = set()
    failures: List[Dict[str, Any]] = []
    capability_by_id = {
        capability.get("id"): capability
        for capability in roadmap.get("capabilities", [])
        if isinstance(capability, dict)
        and isinstance(capability.get("id"), str)
    }
    snapshots_by_capability: Dict[str, Dict[str, Any]] = {}
    duplicate_snapshot_capabilities: Set[str] = set()
    snapshots = roadmap.get("main_specs_baseline", {}).get(
        "snapshots", []
    )
    if not isinstance(snapshots, list):
        snapshots = []
    for snapshot in snapshots:
        if not isinstance(snapshot, dict):
            continue
        capability = snapshot.get("capability")
        if not isinstance(capability, str):
            continue
        if capability in snapshots_by_capability:
            duplicate_snapshot_capabilities.add(capability)
            continue
        snapshots_by_capability[capability] = snapshot

    spec_root = roadmap.get("main_specs_baseline", {}).get(
        "spec_root", "openspec/specs"
    )
    if not isinstance(spec_root, str) or not spec_root:
        spec_root = "openspec/specs"

    for capability in sorted(touched_capabilities):
        capability_record = capability_by_id.get(capability)
        if (
            isinstance(capability_record, dict)
            and capability_record.get("lifecycle") == "new"
        ):
            states[capability] = {}
            seed_content = (
                "# {capability} Specification\n\n"
                "## Purpose\n\n"
                "{purpose}\n\n"
                "## Requirements\n"
            ).format(
                capability=capability,
                purpose=str(
                    capability_record.get("purpose", "")
                ).strip(),
            )
            spec_shells[capability] = _parsed_spec_shell(
                parse_main_spec(seed_content),
                seed_content,
                rebuilt=True,
            )
            bound_capabilities.add(capability)
            continue
        if (
            not isinstance(capability_record, dict)
            or capability_record.get("lifecycle") != "existing"
        ):
            failures.append(
                {
                    "code": "cumulative-archive-baseline-invalid",
                    "capability": capability,
                    "message": (
                        "touched capability must declare lifecycle new or "
                        "existing before archived state can be folded"
                    ),
                }
            )
            continue
        if capability in duplicate_snapshot_capabilities:
            failures.append(
                {
                    "code": "cumulative-archive-baseline-invalid",
                    "capability": capability,
                    "message": (
                        "initial main-spec snapshots contain duplicate "
                        "bindings for this capability"
                    ),
                }
            )
            continue
        snapshot = snapshots_by_capability.get(capability)
        if snapshot is None:
            failures.append(
                {
                    "code": "cumulative-archive-baseline-unbound",
                    "capability": capability,
                    "message": (
                        "the first archived touch of a brownfield capability "
                        "requires content-addressed initial main-spec bytes"
                    ),
                }
            )
            continue
        expected_fields = {
            "capability",
            "spec_path",
            "sha256",
            "content_base64",
        }
        expected_path = "{}/{}/spec.md".format(
            spec_root.rstrip("/"), capability
        )
        if (
            set(snapshot) != expected_fields
            or snapshot.get("spec_path") != expected_path
            or not isinstance(snapshot.get("sha256"), str)
            or re.fullmatch(
                r"[0-9a-f]{64}", snapshot.get("sha256", "")
            )
            is None
            or not isinstance(snapshot.get("content_base64"), str)
        ):
            failures.append(
                {
                    "code": "cumulative-archive-baseline-invalid",
                    "capability": capability,
                    "path": snapshot.get("spec_path"),
                    "message": "initial main-spec snapshot fields are invalid",
                }
            )
            continue
        try:
            raw = base64.b64decode(
                snapshot["content_base64"].encode("ascii"),
                validate=True,
            )
        except (UnicodeEncodeError, ValueError, binascii.Error) as error:
            failures.append(
                {
                    "code": "cumulative-archive-baseline-invalid",
                    "capability": capability,
                    "path": snapshot["spec_path"],
                    "message": str(error),
                }
            )
            continue
        actual_sha = hashlib.sha256(raw).hexdigest()
        if actual_sha != snapshot["sha256"]:
            failures.append(
                {
                    "code": "cumulative-archive-baseline-digest-mismatch",
                    "capability": capability,
                    "path": snapshot["spec_path"],
                    "expected": snapshot["sha256"],
                    "actual": actual_sha,
                    "message": "initial main-spec snapshot bytes drifted",
                }
            )
            continue
        try:
            snapshot_text = raw.decode("utf-8")
        except UnicodeDecodeError as error:
            failures.append(
                {
                    "code": "cumulative-archive-baseline-invalid-utf8",
                    "capability": capability,
                    "path": snapshot["spec_path"],
                    "message": str(error),
                }
            )
            continue
        parsed = parse_main_spec(snapshot_text)
        if parsed["errors"]:
            failures.append(
                {
                    "code": "cumulative-archive-baseline-invalid",
                    "capability": capability,
                    "path": snapshot["spec_path"],
                    "message": "; ".join(parsed["errors"]),
                }
            )
            continue
        if is_placeholder_purpose(parsed["purpose"]):
            failures.append(
                {
                    "code": "cumulative-archive-baseline-placeholder-purpose",
                    "capability": capability,
                    "path": snapshot["spec_path"],
                    "message": "initial main-spec Purpose is a placeholder",
                }
            )
        if not parsed["requirements"]:
            failures.append(
                {
                    "code": "cumulative-archive-baseline-empty",
                    "capability": capability,
                    "path": snapshot["spec_path"],
                    "message": (
                        "an existing OpenSpec 1.6 capability baseline must "
                        "contain at least one requirement"
                    ),
                }
            )
        states[capability] = {
            requirement["name"]: {
                "state": "exact",
                "raw": _openspec_16_rebuilt_requirement_raw(
                    requirement["raw"]
                ),
                "last_change": None,
                "origin": "initial-baseline",
            }
            for requirement in parsed["requirements"]
        }
        spec_shells[capability] = _parsed_spec_shell(
            parsed, snapshot_text, rebuilt=True
        )
        bound_capabilities.add(capability)
    return states, spec_shells, bound_capabilities, failures


def _verify_cumulative_archived_sync(
    root: Path,
    roadmap: Dict[str, Any],
    ordered_archives: Sequence[
        Tuple[Dict[str, Any], Dict[str, Dict[str, Any]]]
    ],
) -> List[Dict[str, Any]]:
    """Fold archived deltas by roadmap/operation order, then close current main.

    Historical archive blocks are not compared independently with the final
    main spec: a later legitimate overlay may supersede them.  Instead this
    derives the last-touch state for every affected requirement identity.
    """

    failures: List[Dict[str, Any]] = []
    touched_capabilities = {
        impact.get("capability")
        for roadmap_change, _ in ordered_archives
        for impact in roadmap_change.get("capability_impacts", [])
        if isinstance(impact, dict)
        and isinstance(impact.get("capability"), str)
    }
    (
        states,
        spec_shells,
        bound_capabilities,
        baseline_failures,
    ) = _cumulative_initial_requirement_states(
        roadmap, touched_capabilities
    )
    failures.extend(baseline_failures)
    last_change_by_capability: Dict[str, str] = {}

    def fail(
        code: str,
        change_name: Optional[str],
        capability: str,
        requirement: str,
        message: str,
    ) -> None:
        failures.append(
            {
                "code": code,
                "change": change_name,
                "capability": capability,
                "requirement": requirement,
                "message": message,
            }
        )

    for roadmap_change, parsed_by_capability in ordered_archives:
        change_name = roadmap_change["name"]
        for impact in roadmap_change.get("capability_impacts", []):
            capability = impact["capability"]
            last_change_by_capability[capability] = change_name
            if capability not in bound_capabilities:
                continue
            capability_state = states[capability]
            parsed = parsed_by_capability.get(capability)
            if parsed is None:
                continue
            parsed_lookup: Dict[Tuple[str, ...], Dict[str, Any]] = {}
            for operation in ("ADDED", "MODIFIED", "REMOVED"):
                parsed_lookup.update(
                    {
                        (operation, item["name"]): item
                        for item in parsed[operation]
                    }
                )
            parsed_lookup.update(
                {
                    ("RENAMED", item["from"], item["to"]): item
                    for item in parsed["RENAMED"]
                }
            )
            apply_priority = {
                "RENAMED": 0,
                "REMOVED": 1,
                "MODIFIED": 2,
                "ADDED": 3,
            }
            ordered_operations = sorted(
                enumerate(impact.get("requirement_ops", [])),
                key=lambda indexed: (
                    apply_priority.get(
                        indexed[1].get("op")
                        if isinstance(indexed[1], dict)
                        else "",
                        10**9,
                    ),
                    indexed[0],
                ),
            )
            for _, operation in ordered_operations:
                operation_name = operation.get("op")
                if operation_name == "RENAMED":
                    old_name = operation.get("from")
                    new_name = operation.get("to")
                    key = ("RENAMED", old_name, new_name)
                    if key not in parsed_lookup:
                        continue
                    old_state = capability_state.get(old_name)
                    new_state = capability_state.get(new_name)
                    if (
                        old_state is None
                        or old_state.get("state") != "exact"
                    ):
                        fail(
                            "cumulative-archive-rename-source-unbound",
                            change_name,
                            capability,
                            str(old_name),
                            (
                                "RENAMED source is not exactly bound by the "
                                "initial baseline or an earlier archived change"
                            ),
                        )
                        continue
                    if new_state is not None and new_state["state"] != "absent":
                        fail(
                            "cumulative-archive-rename-target-collision",
                            change_name,
                            capability,
                            str(new_name),
                            "RENAMED target is already present after an earlier archived change",
                        )
                        continue
                    renamed_raw = _rename_requirement_raw(
                        old_state["raw"], old_name, new_name
                    )
                    if renamed_raw is None:
                        fail(
                            "cumulative-archive-rename-raw-invalid",
                            change_name,
                            capability,
                            str(old_name),
                            "known RENAMED source block has a non-canonical heading",
                        )
                        continue
                    capability_state[old_name] = {
                        "state": "absent",
                        "last_change": change_name,
                        "origin": "archive",
                    }
                    if (
                        new_state is not None
                        and new_state.get("state") == "absent"
                    ):
                        del capability_state[new_name]
                    capability_state[new_name] = {
                        "state": "exact",
                        "raw": renamed_raw,
                        "last_change": change_name,
                        "origin": "archive",
                    }
                    continue

                requirement = operation.get("requirement")
                parsed_item = parsed_lookup.get(
                    (operation_name, requirement)
                )
                if parsed_item is None:
                    continue
                previous = capability_state.get(requirement)
                if operation_name == "ADDED":
                    if previous is not None and previous["state"] != "absent":
                        fail(
                            "cumulative-archive-add-collision",
                            change_name,
                            capability,
                            str(requirement),
                            "ADDED requirement is already present after an earlier archived change",
                        )
                        continue
                    if previous is not None:
                        del capability_state[requirement]
                    capability_state[requirement] = {
                        "state": "exact",
                        "raw": _openspec_16_rebuilt_requirement_raw(
                            parsed_item["raw"]
                        ),
                        "last_change": change_name,
                        "origin": "archive",
                    }
                elif operation_name == "MODIFIED":
                    if (
                        previous is None
                        or previous.get("state") != "exact"
                    ):
                        fail(
                            "cumulative-archive-modify-source-unbound",
                            change_name,
                            capability,
                            str(requirement),
                            (
                                "MODIFIED requirement is not exactly bound by "
                                "the initial baseline or an earlier archive"
                            ),
                        )
                        continue
                    capability_state[requirement] = {
                        "state": "exact",
                        "raw": _openspec_16_rebuilt_requirement_raw(
                            parsed_item["raw"]
                        ),
                        "last_change": change_name,
                        "origin": "archive",
                    }
                elif operation_name == "REMOVED":
                    if (
                        previous is None
                        or previous.get("state") != "exact"
                    ):
                        fail(
                            "cumulative-archive-remove-source-unbound",
                            change_name,
                            capability,
                            str(requirement),
                            (
                                "REMOVED requirement is not exactly bound by "
                                "the initial baseline or an earlier archive"
                            ),
                        )
                        continue
                    capability_state[requirement] = {
                        "state": "absent",
                        "last_change": change_name,
                        "origin": "archive",
                    }

    for capability in sorted(touched_capabilities):
        if capability not in bound_capabilities:
            continue
        expected = states.get(capability, {})
        spec_root = roadmap.get("main_specs_baseline", {}).get(
            "spec_root", "openspec/specs"
        )
        if not isinstance(spec_root, str) or not spec_root:
            spec_root = "openspec/specs"
        main_relative = "{}/{}/spec.md".format(
            spec_root.rstrip("/"), capability
        )
        main_bytes, error = _read_safe_project_file(root, main_relative)
        if error is not None or main_bytes is None:
            failures.append(
                {
                    "code": "synced-main-spec-unreadable",
                    "capability": capability,
                    "path": main_relative,
                    "message": (
                        error
                        or "every touched capability must retain a canonical main spec"
                    ),
                }
            )
            continue
        try:
            main_text = main_bytes.decode("utf-8")
        except UnicodeDecodeError as error:
            failures.append(
                {
                    "code": "synced-main-spec-invalid-utf8",
                    "change": last_change_by_capability.get(capability),
                    "capability": capability,
                    "path": main_relative,
                    "message": str(error),
                }
            )
            continue
        parsed_main = parse_main_spec(main_text)
        if parsed_main["errors"]:
            failures.append(
                {
                    "code": "synced-main-spec-invalid",
                    "capability": capability,
                    "message": "; ".join(parsed_main["errors"]),
                }
            )
            continue
        if is_placeholder_purpose(parsed_main["purpose"]):
            failures.append(
                {
                    "code": "synced-main-spec-placeholder-purpose",
                    "capability": capability,
                    "path": main_relative,
                    "message": (
                        "synced main spec Purpose is empty, abbreviated, "
                        "or still a placeholder directive"
                    ),
                }
            )
        exact_names_in_order = [
            requirement
            for requirement, expectation in expected.items()
            if expectation.get("state") == "exact"
        ]
        actual_shell = _parsed_spec_shell(
            parsed_main, main_text, rebuilt=True
        )
        expected_shell = copy.deepcopy(
            spec_shells.get(capability, {})
        )
        expected_shell["requirements_interstitials"] = [
            "\n"
            for _ in range(max(0, len(exact_names_in_order) - 1))
        ]
        if exact_names_in_order and not expected_shell.get(
            "requirements_suffix"
        ):
            expected_shell["requirements_suffix"] = "\n"
        for field, code in (
            ("title", "cumulative-main-spec-title-drift"),
            ("purpose", "cumulative-main-spec-purpose-drift"),
            (
                "document_prefix",
                "cumulative-main-spec-document-prefix-drift",
            ),
            (
                "section_order",
                "cumulative-main-spec-section-order-drift",
            ),
            (
                "non_requirement_sections",
                "cumulative-main-spec-extra-sections-drift",
            ),
            (
                "requirements_prefix",
                "cumulative-main-spec-requirements-prefix-drift",
            ),
            (
                "requirements_suffix",
                "cumulative-main-spec-requirements-suffix-drift",
            ),
            (
                "requirements_interstitials",
                "cumulative-main-spec-requirements-envelope-drift",
            ),
        ):
            if actual_shell.get(field) == expected_shell.get(field):
                continue
            failures.append(
                {
                    "code": code,
                    "change": last_change_by_capability.get(capability),
                    "capability": capability,
                    "path": main_relative,
                    "field": field,
                    "expected": expected_shell.get(field),
                    "actual": actual_shell.get(field),
                    "message": (
                        "current main spec {} differs from the complete "
                        "initial-shell plus archived-operation fold"
                    ).format(field),
                }
            )
        main_by_name = {
            requirement["name"]: requirement
            for requirement in parsed_main["requirements"]
        }
        exact_names = set(exact_names_in_order)
        absent_names = {
            requirement
            for requirement, expectation in expected.items()
            if expectation.get("state") == "absent"
        }
        for requirement, expectation in sorted(expected.items()):
            actual = main_by_name.get(requirement)
            state = expectation["state"]
            if state == "absent" and actual is not None:
                fail(
                    "cumulative-archive-requirement-still-present",
                    expectation["last_change"],
                    capability,
                    requirement,
                    "last-touch archive state requires the requirement to be absent",
                )
            elif state == "exact" and (
                actual is None or actual["raw"] != expectation["raw"]
            ):
                untouched = (
                    expectation.get("origin") == "initial-baseline"
                    and expectation.get("last_change") is None
                )
                fail(
                    (
                        "cumulative-archive-untouched-requirement-drift"
                        if untouched
                        else "cumulative-archive-requirement-drift"
                    ),
                    expectation["last_change"],
                    capability,
                    requirement,
                    (
                        "current main requirement differs from the "
                        "content-addressed untouched baseline block"
                        if untouched
                        else (
                            "current main requirement differs from the "
                            "cumulative last-touch archive block"
                        )
                    ),
                )
        for requirement in sorted(
            set(main_by_name) - exact_names - absent_names
        ):
            fail(
                "cumulative-archive-unexpected-requirement",
                last_change_by_capability.get(capability),
                capability,
                requirement,
                (
                    "current main spec contains a requirement outside the "
                    "complete initial-baseline plus archived-operation fold"
                ),
            )
        actual_names_in_order = [
            requirement["name"]
            for requirement in parsed_main["requirements"]
        ]
        if (
            set(actual_names_in_order) == exact_names
            and actual_names_in_order != exact_names_in_order
        ):
            failures.append(
                {
                    "code": "cumulative-archive-requirement-order-mismatch",
                    "change": last_change_by_capability.get(capability),
                    "capability": capability,
                    "expected": exact_names_in_order,
                    "actual": actual_names_in_order,
                    "message": (
                        "current main requirement order differs from the "
                        "OpenSpec 1.6 RENAMED→REMOVED→MODIFIED→ADDED fold"
                    ),
                }
            )
    return failures


def _ordinary_dependency_scope(
    dependency: Dict[str, Any],
) -> str:
    if dependency.get("type") == "behavior-baseline":
        return "propose-time"
    if dependency.get("gate") == "implemented":
        return "apply-time"
    return "propose-time"


def _apply_time_preconditions(
    change: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Surface implementation outcomes without attempting to self-certify them."""
    return [
        {
            "change": dependency.get("change"),
            "type": dependency.get("type"),
            "gate": dependency.get("gate"),
            "scope": "apply-time",
            "status": "UNVERIFIED",
            "rationale": dependency.get("rationale"),
            "message": (
                "implementation outcomes require external execution "
                "evidence at apply time and are not self-certified by "
                "this propose resolver"
            ),
        }
        for dependency in change.get("depends_on", [])
        if isinstance(dependency, dict)
        and dependency.get("type") != "phase-gate"
        and _ordinary_dependency_scope(dependency) == "apply-time"
    ]


def _resolve_authoritative_ordinary_dependencies(
    root: Path,
    roadmap: Dict[str, Any],
    change: Dict[str, Any],
) -> Tuple[
    Dict[str, Any],
    List[Dict[str, Any]],
    Set[str],
    List[Tuple[Path, Dict[str, Any]]],
    List[Dict[str, Any]],
]:
    """Materialize propose-time dependencies from real archive state.

    A behavior baseline is satisfied by the stronger archived state and a
    cumulative full-main fold.  ``artifacts-complete`` may instead bind one
    stable active tree whose schema, required files, delta closure, and pinned
    OpenSpec strict validation all pass.  Implementation outcomes remain
    explicit apply-time preconditions; this resolver does not turn
    repository-local assertions into implementation proof.
    """

    failures: List[Dict[str, Any]] = []
    change_by_name = {
        item.get("name"): item
        for item in roadmap.get("changes", [])
        if isinstance(item, dict)
        and isinstance(item.get("name"), str)
    }
    direct_dependencies = [
        dependency
        for dependency in change.get("depends_on", [])
        if isinstance(dependency, dict)
        and dependency.get("type") != "phase-gate"
    ]
    propose_direct = [
        dependency
        for dependency in direct_dependencies
        if _ordinary_dependency_scope(dependency) == "propose-time"
    ]
    apply_preconditions = _apply_time_preconditions(change)

    required_archives: Set[str] = set()
    required_artifact_states: Set[str] = set()
    visited_requirements: Set[Tuple[str, str]] = set()
    pending = [
        (dependency.get("change"), dependency.get("gate"))
        for dependency in propose_direct
        if isinstance(dependency.get("change"), str)
    ]
    while pending:
        required_name, required_gate = pending.pop()
        authority = (
            "artifacts-complete"
            if required_gate == "artifacts-complete"
            else "archived"
        )
        requirement_key = (required_name, authority)
        if requirement_key in visited_requirements:
            continue
        visited_requirements.add(requirement_key)
        required_artifact_states.add(required_name)
        if authority == "archived":
            required_archives.add(required_name)
        required_change = change_by_name.get(required_name)
        if not isinstance(required_change, dict):
            failures.append(
                {
                    "code": "ordinary-dependency-change-missing",
                    "change": change.get("name"),
                    "dependency": required_name,
                    "message": (
                        "ordinary dependency is absent from the "
                        "canonical roadmap"
                    ),
                }
            )
            continue
        for dependency in required_change.get("depends_on", []):
            if (
                isinstance(dependency, dict)
                and dependency.get("type") != "phase-gate"
                and _ordinary_dependency_scope(dependency)
                == "propose-time"
                and isinstance(dependency.get("change"), str)
            ):
                pending.append(
                    (
                        dependency["change"],
                        dependency.get("gate"),
                    )
                )

    ordered_changes = sorted(
        (
            (index, item)
            for index, item in enumerate(roadmap.get("changes", []))
            if isinstance(item, dict)
            and item.get("name") != change.get("name")
        ),
        key=lambda pair: (
            pair[1].get("order", 10**9),
            pair[0],
            pair[1].get("name", ""),
        ),
    )
    archived_paths: Dict[str, Path] = {}
    captured_archives: Dict[str, Dict[str, Any]] = {}
    parsed_archives: Dict[
        str, Tuple[Dict[str, Any], Dict[str, Dict[str, Any]]]
    ] = {}
    archive_records: List[Dict[str, Any]] = []
    active_artifact_paths: Dict[str, Path] = {}
    captured_active_artifacts: Dict[str, Dict[str, Any]] = {}
    active_artifact_records: List[Dict[str, Any]] = []
    for _, roadmap_change in ordered_changes:
        archived_name = roadmap_change.get("name")
        if not isinstance(archived_name, str):
            continue
        archived, archive_failures = _archived_change_directory(
            root,
            archived_name,
            required=archived_name in required_archives,
        )
        for failure in archive_failures:
            failure["dependency_scope"] = "ordinary"
        failures.extend(archive_failures)
        if (
            archived is None
            and archived_name in required_artifact_states
            and archived_name not in required_archives
        ):
            active = (
                root
                / "openspec"
                / "changes"
                / archived_name
            )
            active_snapshot, active_failures = (
                _safe_directory_snapshot(root, active)
            )
            for failure in active_failures:
                failure["dependency_scope"] = "ordinary"
                failure["change"] = archived_name
            failures.extend(active_failures)
            if active_snapshot is None:
                continue
            active_prefix = active.relative_to(root).as_posix()
            failures.extend(
                _verify_change_artifact_envelope(
                    root,
                    archived_name,
                    active,
                    active_snapshot,
                    str(
                        roadmap.get("openspec", {}).get(
                            "schema", ""
                        )
                    ),
                    closure_code=(
                        "ordinary-artifacts-complete-closure"
                    ),
                    schema_code=(
                        "ordinary-artifacts-schema-mismatch"
                    ),
                )
            )
            _, active_delta_failures = _verify_archived_delta(
                root,
                roadmap_change,
                active,
                archive_snapshot=active_snapshot,
            )
            for failure in active_delta_failures:
                failure["dependency_scope"] = "ordinary"
                failure["change"] = archived_name
            failures.extend(active_delta_failures)
            try:
                active_validation = run_openspec_json(
                    root,
                    [
                        "validate",
                        archived_name,
                        "--strict",
                        "--json",
                    ],
                    str(
                        roadmap.get("openspec", {}).get(
                            "version", ""
                        )
                    ),
                )
            except OpenSpecExecutionError as error:
                failures.append(
                    {
                        "code": (
                            "ordinary-artifacts-strict-validation-failed"
                        ),
                        "change": archived_name,
                        "message": str(error),
                    }
                )
            else:
                if active_validation["report"].get(
                    "summary", {}
                ).get("totals", {}).get("failed") != 0:
                    failures.append(
                        {
                            "code": (
                                "ordinary-artifacts-strict-validation-failed"
                            ),
                            "change": archived_name,
                            "message": (
                                "pinned OpenSpec strict validation "
                                "rejected active dependency artifacts"
                            ),
                        }
                    )
            active_artifact_paths[archived_name] = active
            captured_active_artifacts[
                archived_name
            ] = active_snapshot
            active_artifact_records.append(
                {
                    "change": archived_name,
                    "active_path": active_prefix,
                    "tree_sha256": active_snapshot[
                        "tree_sha256"
                    ],
                    "authority": "artifacts-complete",
                }
            )
            continue
        if archived is None:
            continue
        archive_snapshot, snapshot_failures = (
            _safe_directory_snapshot(root, archived)
        )
        for failure in snapshot_failures:
            failure["dependency_scope"] = "ordinary"
            failure["change"] = archived_name
        failures.extend(snapshot_failures)
        if archive_snapshot is None:
            continue
        envelope_failures = _verify_change_artifact_envelope(
            root,
            archived_name,
            archived,
            archive_snapshot,
            str(roadmap.get("openspec", {}).get("schema", "")),
            closure_code="archived-artifact-closure",
            schema_code="archived-artifact-schema-mismatch",
        )
        for failure in envelope_failures:
            failure["dependency_scope"] = "ordinary"
        failures.extend(envelope_failures)
        parsed_delta, delta_failures = _verify_archived_delta(
            root,
            roadmap_change,
            archived,
            archive_snapshot=archive_snapshot,
        )
        for failure in delta_failures:
            failure["dependency_scope"] = "ordinary"
            failure["change"] = archived_name
        failures.extend(delta_failures)
        archived_paths[archived_name] = archived
        captured_archives[archived_name] = archive_snapshot
        parsed_archives[archived_name] = (
            roadmap_change,
            parsed_delta,
        )
        archive_records.append(
            {
                "change": archived_name,
                "archive_path": str(archived.relative_to(root)),
                "tree_sha256": archive_snapshot["tree_sha256"],
                "required_by_target": (
                    archived_name in required_archives
                ),
            }
        )

    archived_names = set(archived_paths)
    authoritative_names = archived_names | set(
        active_artifact_paths
    )
    for missing in sorted(required_archives - archived_names):
        if not any(
            failure.get("change") == missing
            and failure.get("code") == "archive-directory-closure"
            for failure in failures
        ):
            failures.append(
                {
                    "code": "ordinary-dependency-archive-missing",
                    "change": change.get("name"),
                    "dependency": missing,
                    "message": (
                        "propose-time ordinary dependency requires one "
                        "authoritative dated archive"
                    ),
                }
            )
    for missing in sorted(
        required_artifact_states - authoritative_names
    ):
        failures.append(
            {
                "code": "ordinary-dependency-authority-missing",
                "change": change.get("name"),
                "dependency": missing,
                "message": (
                    "propose-time ordinary dependency has neither "
                    "content-addressed active artifacts nor a stronger "
                    "archive"
                ),
            }
        )
    for archived_name, (
        archived_change,
        _,
    ) in parsed_archives.items():
        for dependency in archived_change.get("depends_on", []):
            dependency_name = dependency.get("change")
            if (
                isinstance(dependency_name, str)
                and (
                    dependency.get("type") == "phase-gate"
                    or _ordinary_dependency_scope(dependency)
                    == "propose-time"
                )
                and dependency_name not in authoritative_names
            ):
                failures.append(
                    {
                        "code": (
                            "ordinary-archive-dependency-closure"
                        ),
                        "change": archived_name,
                        "dependency": dependency_name,
                        "message": (
                            "every dependency of a materialized archive "
                            "must also have authoritative archived state"
                        ),
                    }
                )

    if parsed_archives:
        cumulative_failures = _verify_cumulative_archived_sync(
            root,
            roadmap,
            [
                parsed_archives[roadmap_change["name"]]
                for _, roadmap_change in ordered_changes
                if roadmap_change.get("name") in parsed_archives
            ],
        )
        for failure in cumulative_failures:
            failure["dependency_scope"] = "ordinary"
        failures.extend(cumulative_failures)

    verified_lineage_capabilities: Set[str] = set()
    target_order = change.get("order")
    for impact in change.get("capability_impacts", []):
        capability = impact.get("capability")
        if not isinstance(capability, str):
            continue
        prior_touch_names = {
            prior_change.get("name")
            for prior_change in roadmap.get("changes", [])
            if isinstance(prior_change, dict)
            and isinstance(prior_change.get("order"), int)
            and isinstance(target_order, int)
            and prior_change["order"] < target_order
            and any(
                isinstance(prior_impact, dict)
                and prior_impact.get("capability") == capability
                for prior_impact in prior_change.get(
                    "capability_impacts", []
                )
            )
        }
        if prior_touch_names and prior_touch_names.issubset(
            archived_names
        ):
            verified_lineage_capabilities.add(capability)

    direct_snapshot = []
    archive_by_name = {
        item["change"]: item for item in archive_records
    }
    active_by_name = {
        item["change"]: item
        for item in active_artifact_records
    }
    for dependency in direct_dependencies:
        dependency_name = dependency.get("change")
        scope = _ordinary_dependency_scope(dependency)
        direct_snapshot.append(
            {
                "change": dependency_name,
                "type": dependency.get("type"),
                "gate": dependency.get("gate"),
                "scope": scope,
                "status": (
                    "PASS"
                    if scope == "propose-time"
                    and dependency_name in authoritative_names
                    else "DEFERRED_TO_APPLY"
                    if scope == "apply-time"
                    else "FAIL"
                ),
                "archive": archive_by_name.get(dependency_name),
                "active_artifacts": active_by_name.get(
                    dependency_name
                ),
            }
        )
    snapshot = {
        "direct_dependencies": direct_snapshot,
        "authoritative_archives": archive_records,
        "authoritative_active_artifacts": (
            active_artifact_records
        ),
        "verified_lineage_capabilities": sorted(
            verified_lineage_capabilities
        ),
    }
    revision_snapshots = [
        (archived_paths[name], captured_archives[name])
        for name in sorted(captured_archives)
    ] + [
        (
            active_artifact_paths[name],
            captured_active_artifacts[name],
        )
        for name in sorted(captured_active_artifacts)
    ]
    return (
        snapshot,
        apply_preconditions,
        verified_lineage_capabilities,
        revision_snapshots,
        failures,
    )


def _resolve_authoritative_phase_gates(
    root: Path,
    roadmap: Dict[str, Any],
    change: Dict[str, Any],
    gate_states: Optional[List[Dict[str, Any]]],
    gate_trust_policy_path: Optional[Path],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    stage_positions = {
        stage: index
        for index, stage in enumerate(roadmap.get("stage_order", []))
    }
    target_position = stage_positions.get(change.get("stage"), -1)
    applicable = [
        gate
        for gate in roadmap.get("stage_gates", [])
        if stage_positions.get(gate.get("to_stage"), 10**9)
        <= target_position
    ]
    if not applicable:
        return [], []
    failures: List[Dict[str, Any]] = []
    strict_spec_failure: Optional[str] = None
    try:
        strict_specs = run_openspec_json(
            root,
            ["validate", "--specs", "--strict", "--json"],
            str(roadmap.get("openspec", {}).get("version", "")),
        )
    except OpenSpecExecutionError as error:
        strict_spec_failure = str(error)
    else:
        if strict_specs["report"].get("summary", {}).get(
            "totals", {}
        ).get("failed") != 0:
            strict_spec_failure = (
                "strict main-spec validation reported failures"
            )
    trust_policy, trust_failures = _read_external_trust_policy(
        root, gate_trust_policy_path
    )
    verifier_entries = (
        trust_policy.get("verifiers", [])
        if isinstance(trust_policy, dict)
        else []
    )
    trusted_verifiers = {
        verifier.get("check_id"): verifier
        for verifier in verifier_entries
        if isinstance(verifier, dict)
        and isinstance(verifier.get("check_id"), str)
    }
    applicable_ids = {gate["id"] for gate in applicable}
    states_by_gate: Dict[str, Dict[str, Any]] = {}
    for state_index, state in enumerate(gate_states or []):
        if not isinstance(state, dict) or not isinstance(
            state.get("stage_gate_id"), str
        ):
            failures.append(
                {
                    "code": "invalid-gate-state",
                    "message": "gate state {} must be an object with stage_gate_id".format(
                        state_index
                    ),
                }
            )
            continue
        gate_id = state["stage_gate_id"]
        if gate_id not in applicable_ids:
            failures.append(
                {
                    "code": "unexpected-gate-state",
                    "stage_gate_id": gate_id,
                    "message": "gate state is not applicable to the target change",
                }
            )
            continue
        if gate_id in states_by_gate:
            failures.append(
                {
                    "code": "duplicate-gate-state",
                    "stage_gate_id": gate_id,
                    "message": "each applicable stage gate accepts exactly one state",
                }
            )
            continue
        states_by_gate[gate_id] = state
    snapshots: List[Dict[str, Any]] = []
    roadmap_digest = _canonical_digest(roadmap)
    for gate in applicable:
        gate_id = gate["id"]
        gate_failures_before = len(failures)
        if strict_spec_failure is not None:
            failures.append(
                {
                    "code": "authoritative-spec-validation-failed",
                    "stage_gate_id": gate_id,
                    "message": strict_spec_failure,
                }
            )
        for trust_failure in trust_failures:
            failures.append(
                {**trust_failure, "stage_gate_id": gate_id}
            )
        if len(trusted_verifiers) != len(verifier_entries):
            failures.append(
                {
                    "code": "gate-trust-policy-verifier-closure",
                    "stage_gate_id": gate_id,
                    "message": "trust policy verifier check IDs must be unique non-empty strings",
                }
            )
        state = states_by_gate.get(gate_id)
        if state is None:
            failures.append(
                {
                    "code": "missing-gate-state",
                    "stage_gate_id": gate_id,
                    "message": "an applicable stage gate requires one bound state",
                }
            )
            snapshots.append(
                {"stage_gate_id": gate_id, "status": "FAIL"}
            )
            continue
        expected_state_fields = {
            "schema_version",
            "kind",
            "roadmap_sha256",
            "source_set_digest",
            "stage_gate_id",
            "milestone",
            "after_change",
            "requirements_sha256",
            "archive_set_sha256",
            "outcome_receipts",
            "gate_state_sha256",
        }
        if set(state) != expected_state_fields:
            failures.append(
                {
                    "code": "gate-state-fields",
                    "stage_gate_id": gate_id,
                    "message": "gate state fields must exactly match schema 1.2",
                }
            )
        bindings = {
            "schema_version": "1.2",
            "kind": "openspec-roadmap-gate-state",
            "roadmap_sha256": roadmap_digest,
            "source_set_digest": roadmap["source_set_digest"],
            "stage_gate_id": gate_id,
            "milestone": gate["milestone"],
            "after_change": gate["after_change"],
            "requirements_sha256": _canonical_digest(
                gate["requirements"]
            ),
        }
        for key, expected in bindings.items():
            if state.get(key) != expected:
                failures.append(
                    {
                        "code": "gate-state-binding-mismatch",
                        "stage_gate_id": gate_id,
                        "field": key,
                        "expected": expected,
                        "actual": state.get(key),
                        "message": "gate state does not bind current roadmap/source/gate",
                    }
                )
        if state.get("gate_state_sha256") != _gate_state_digest(state):
            failures.append(
                {
                    "code": "gate-state-digest-mismatch",
                    "stage_gate_id": gate_id,
                    "message": "gate state digest does not match",
                }
            )
        receipt_refs = state.get("outcome_receipts")
        if not isinstance(receipt_refs, list):
            receipt_refs = []
            failures.append(
                {
                    "code": "gate-receipts-missing",
                    "stage_gate_id": gate_id,
                    "message": "outcome_receipts must be an array",
                }
            )
        refs_by_change = {
            item.get("change"): item
            for item in receipt_refs
            if isinstance(item, dict)
            and isinstance(item.get("change"), str)
        }
        required_changes = {
            requirement["change"]
            for requirement in gate["requirements"]
        }
        if (
            set(refs_by_change) != required_changes
            or len(refs_by_change) != len(receipt_refs)
        ):
            failures.append(
                {
                    "code": "gate-receipt-closure",
                    "stage_gate_id": gate_id,
                    "message": "receipts must exactly cover every archived requirement change",
                }
            )
        roadmap_changes = sorted(
            (
                (index, item)
                for index, item in enumerate(
                    roadmap.get("changes", [])
                )
                if item.get("name") != change.get("name")
            ),
            key=lambda pair: (
                pair[1].get("order", 10**9),
                pair[0],
                pair[1].get("name", ""),
            ),
        )
        archived_by_change: Dict[str, Path] = {}
        parsed_archives: Dict[
            str, Tuple[Dict[str, Any], Dict[str, Dict[str, Any]]]
        ] = {}
        archive_snapshots: Dict[
            str, Tuple[Path, Dict[str, Any]]
        ] = {}
        archive_records = []
        for _, roadmap_change in roadmap_changes:
            archived_change = roadmap_change["name"]
            archived, archive_failures = _archived_change_directory(
                root,
                archived_change,
                required=archived_change in required_changes,
            )
            for failure in archive_failures:
                failure["stage_gate_id"] = gate_id
            failures.extend(archive_failures)
            if archived is None:
                continue
            archived_by_change[archived_change] = archived
            archive_snapshot, tree_failures = (
                _safe_directory_snapshot(root, archived)
            )
            for failure in tree_failures:
                failure["stage_gate_id"] = gate_id
                failure["change"] = archived_change
            failures.extend(tree_failures)
            if archive_snapshot is None:
                continue
            archive_snapshots[archived_change] = (
                archived,
                archive_snapshot,
            )
            envelope_failures = _verify_change_artifact_envelope(
                root,
                archived_change,
                archived,
                archive_snapshot,
                str(
                    roadmap.get("openspec", {}).get("schema", "")
                ),
                closure_code="archived-artifact-closure",
                schema_code="archived-artifact-schema-mismatch",
            )
            for failure in envelope_failures:
                failure["stage_gate_id"] = gate_id
            failures.extend(envelope_failures)
            parsed_delta, sync_failures = _verify_archived_delta(
                root,
                roadmap_change,
                archived,
                archive_snapshot=archive_snapshot,
            )
            for failure in sync_failures:
                failure["stage_gate_id"] = gate_id
            failures.extend(sync_failures)
            parsed_archives[archived_change] = (
                roadmap_change,
                parsed_delta,
            )
            archive_records.append(
                {
                    "change": archived_change,
                    "archive_path": str(archived.relative_to(root)),
                    "tree_sha256": archive_snapshot["tree_sha256"],
                }
            )

        archived_names = set(archived_by_change)
        for archived_change, (
            roadmap_change,
            _,
        ) in parsed_archives.items():
            for dependency in roadmap_change.get("depends_on", []):
                dependency_name = dependency.get("change")
                if dependency_name not in archived_names:
                    failures.append(
                        {
                            "code": "archived-overlay-dependency-unmet",
                            "stage_gate_id": gate_id,
                            "change": archived_change,
                            "dependency": dependency_name,
                            "message": (
                                "an archived roadmap overlay requires every "
                                "declared predecessor to be archived"
                            ),
                        }
                    )
                if dependency.get("type") != "phase-gate":
                    continue
                matching_gates = [
                    declared_gate
                    for declared_gate in roadmap.get("stage_gates", [])
                    if declared_gate.get("to_stage")
                    == roadmap_change.get("stage")
                    and declared_gate.get("gate")
                    == dependency.get("gate")
                    and declared_gate.get("after_change")
                    == dependency_name
                ]
                if not matching_gates:
                    failures.append(
                        {
                            "code": "archived-overlay-declared-gate-unresolved",
                            "stage_gate_id": gate_id,
                            "change": archived_change,
                            "dependency": dependency_name,
                            "message": (
                                "archived phase-gated overlay has no matching "
                                "canonical stage gate"
                            ),
                        }
                    )
                elif any(
                    declared_gate["id"] not in applicable_ids
                    for declared_gate in matching_gates
                ):
                    failures.append(
                        {
                            "code": "archived-overlay-declared-gate-not-reached",
                            "stage_gate_id": gate_id,
                            "change": archived_change,
                            "dependency": dependency_name,
                            "message": (
                                "archived overlay crossed a stage gate that is "
                                "not applicable to the current propose target"
                            ),
                        }
                    )

        cumulative_failures = _verify_cumulative_archived_sync(
            root,
            roadmap,
            [
                parsed_archives[roadmap_change["name"]]
                for _, roadmap_change in roadmap_changes
                if roadmap_change["name"] in parsed_archives
            ],
        )
        for failure in cumulative_failures:
            failure["stage_gate_id"] = gate_id
        failures.extend(cumulative_failures)

        archive_set_sha256 = _canonical_digest(archive_records)
        if (
            not required_changes.issubset(archived_by_change)
            or state.get("archive_set_sha256")
            != archive_set_sha256
        ):
            failures.append(
                {
                    "code": "gate-archive-set-binding-mismatch",
                    "stage_gate_id": gate_id,
                    "expected": archive_set_sha256,
                    "actual": state.get("archive_set_sha256"),
                    "message": "gate state must bind the complete recomputed archive set",
                }
            )
        expected_checks = gate["required_evidence"]
        if set(expected_checks) - set(trusted_verifiers):
            failures.append(
                {
                    "code": "gate-trusted-verifier-missing",
                    "stage_gate_id": gate_id,
                    "message": "external trust policy lacks verifiers for {}".format(
                        sorted(set(expected_checks) - set(trusted_verifiers))
                    ),
                }
            )

        receipt_snapshots = []
        for required_change in sorted(required_changes):
            archived = archived_by_change.get(required_change)
            reference = refs_by_change.get(required_change)
            if not isinstance(reference, dict) or set(reference) != {
                "change",
                "path",
                "sha256",
            }:
                failures.append(
                    {
                        "code": "gate-receipt-reference",
                        "stage_gate_id": gate_id,
                        "change": required_change,
                        "message": "receipt reference requires exactly change/path/sha256",
                    }
                )
                continue
            receipt_bytes, error = _read_safe_project_file(
                root, reference.get("path")
            )
            if error is not None or receipt_bytes is None:
                failures.append(
                    {
                        "code": "gate-receipt-unreadable",
                        "stage_gate_id": gate_id,
                        "change": required_change,
                        "message": error,
                    }
                )
                continue
            actual_sha = hashlib.sha256(receipt_bytes).hexdigest()
            if actual_sha != reference.get("sha256"):
                failures.append(
                    {
                        "code": "gate-receipt-byte-drift",
                        "stage_gate_id": gate_id,
                        "change": required_change,
                        "expected": reference.get("sha256"),
                        "actual": actual_sha,
                        "message": "receipt bytes differ from the gate-state reference",
                    }
                )
            try:
                receipt = json.loads(receipt_bytes.decode("utf-8"))
            except (UnicodeError, json.JSONDecodeError) as error_value:
                failures.append(
                    {
                        "code": "gate-receipt-json",
                        "stage_gate_id": gate_id,
                        "change": required_change,
                        "message": str(error_value),
                    }
                )
                continue
            expected_receipt_fields = {
                "schema_version",
                "kind",
                "roadmap_sha256",
                "source_set_digest",
                "stage_gate_id",
                "milestone",
                "change",
                "archive_path",
                "archive_set_sha256",
                "checks",
                "receipt_sha256",
            }
            if not isinstance(receipt, dict) or set(
                receipt
            ) != expected_receipt_fields:
                failures.append(
                    {
                        "code": "gate-receipt-fields",
                        "stage_gate_id": gate_id,
                        "change": required_change,
                        "message": "receipt fields must exactly match verifier-backed schema 1.1",
                    }
                )
                continue
            expected_archive_path = (
                str(archived.relative_to(root))
                if archived is not None
                else None
            )
            receipt_bindings = {
                "schema_version": "1.1",
                "kind": "openspec-outcome-receipt",
                "roadmap_sha256": roadmap_digest,
                "source_set_digest": roadmap["source_set_digest"],
                "stage_gate_id": gate_id,
                "milestone": gate["milestone"],
                "change": required_change,
                "archive_path": expected_archive_path,
                "archive_set_sha256": archive_set_sha256,
            }
            for key, expected in receipt_bindings.items():
                if receipt.get(key) != expected:
                    failures.append(
                        {
                            "code": "gate-receipt-binding-mismatch",
                            "stage_gate_id": gate_id,
                            "change": required_change,
                            "field": key,
                            "expected": expected,
                            "actual": receipt.get(key),
                            "message": "receipt target is stale or wrong",
                        }
                    )
            if receipt.get("receipt_sha256") != _outcome_receipt_digest(
                receipt
            ):
                failures.append(
                    {
                        "code": "gate-receipt-digest-mismatch",
                        "stage_gate_id": gate_id,
                        "change": required_change,
                        "message": "receipt semantic digest does not match",
                    }
                )
            checks = receipt.get("checks")
            if not isinstance(checks, list):
                checks = []
            check_ids = [
                check.get("id")
                for check in checks
                if isinstance(check, dict)
            ]
            if (
                check_ids != expected_checks
                or len(check_ids) != len(set(check_ids))
            ):
                failures.append(
                    {
                        "code": "gate-receipt-check-closure",
                        "stage_gate_id": gate_id,
                        "change": required_change,
                        "message": "receipt checks must exactly match required supplemental outcomes",
                    }
                )
            for check in checks:
                verifier = (
                    trusted_verifiers.get(check.get("id"))
                    if isinstance(check, dict)
                    else None
                )
                if not isinstance(verifier, dict):
                    failures.append(
                        {
                            "code": "gate-receipt-check-untrusted",
                            "stage_gate_id": gate_id,
                            "change": required_change,
                            "message": "supplemental outcome check has no externally trusted verifier",
                        }
                    )
                    continue
                verifier_error = _run_gate_verifier(
                    root,
                    gate,
                    check,
                    verifier,
                    archive_set_sha256,
                )
                if verifier_error is not None:
                    failures.append(
                        {
                            "code": "gate-receipt-check-failed",
                            "stage_gate_id": gate_id,
                            "change": required_change,
                            "message": verifier_error,
                        }
                    )
            receipt_snapshots.append(
                {
                    "change": required_change,
                    "archive_path": expected_archive_path,
                    "receipt_sha256": reference.get("sha256"),
                    "archive_set_sha256": archive_set_sha256,
                    "verified_checks": check_ids,
                }
            )
        for archived_change, (
            archived,
            captured_snapshot,
        ) in archive_snapshots.items():
            terminal_snapshot, terminal_failures = (
                _safe_directory_snapshot(root, archived)
            )
            for failure in terminal_failures:
                failure["stage_gate_id"] = gate_id
                failure["change"] = archived_change
            failures.extend(terminal_failures)
            if (
                terminal_snapshot is not None
                and (
                    terminal_snapshot.get("tree_sha256")
                    != captured_snapshot.get("tree_sha256")
                    or terminal_snapshot.get("revision_sha256")
                    != captured_snapshot.get("revision_sha256")
                )
            ):
                failures.append(
                    {
                        "code": "archive-terminal-revision-drift",
                        "stage_gate_id": gate_id,
                        "change": archived_change,
                        "path": str(archived.relative_to(root)),
                        "expected_tree_sha256": captured_snapshot.get(
                            "tree_sha256"
                        ),
                        "actual_tree_sha256": terminal_snapshot.get(
                            "tree_sha256"
                        ),
                        "message": (
                            "archive tree changed after its authoritative "
                            "byte snapshot was verified"
                        ),
                    }
                )
        snapshots.append(
            {
                "stage_gate_id": gate_id,
                "milestone": gate["milestone"],
                "after_change": gate["after_change"],
                "requirements": copy.deepcopy(gate["requirements"]),
                "archive_set_sha256": archive_set_sha256,
                "status": (
                    "PASS"
                    if len(failures) == gate_failures_before
                    else "FAIL"
                ),
                "outcome_receipts": receipt_snapshots,
            }
        )
    return snapshots, failures


def _disabled_legacy_phase_gates(
    root: Path,
    roadmap: Dict[str, Any],
    change: Dict[str, Any],
    gate_states: Optional[List[Dict[str, Any]]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Legacy schema-1.0 parser, permanently isolated from resolution.

    This body remains temporarily readable only to explain migrations from the
    rejected self-attestation format.  Any accidental call fails before reading
    state; production resolution exclusively calls
    ``_resolve_authoritative_phase_gates``.
    """
    raise RuntimeError(
        "legacy self-attestation gate resolution is disabled; "
        "use authoritative archive receipts"
    )
    stage_order = roadmap.get("stage_order", [])
    positions = {
        stage: index for index, stage in enumerate(stage_order)
    }
    change_position = positions.get(change.get("stage"), -1)
    applicable = [
        gate
        for gate in roadmap.get("stage_gates", [])
        if isinstance(gate, dict)
        and positions.get(gate.get("to_stage"), 10 ** 9)
        <= change_position
    ]
    if not applicable:
        return [], []
    states = gate_states or []
    states_by_gate: Dict[str, Dict[str, Any]] = {}
    failures: List[Dict[str, Any]] = []
    for state_index, state in enumerate(states):
        if not isinstance(state, dict):
            failures.append(
                {
                    "code": "invalid-gate-state",
                    "message": "gate state {} must be an object".format(
                        state_index
                    ),
                }
            )
            continue
        gate_id = state.get("stage_gate_id")
        if not isinstance(gate_id, str):
            failures.append(
                {
                    "code": "gate-state-id-missing",
                    "message": "every gate state must name stage_gate_id",
                }
            )
            continue
        if gate_id in states_by_gate:
            failures.append(
                {
                    "code": "duplicate-gate-state",
                    "stage_gate_id": gate_id,
                    "message": "only one current state is allowed per stage gate",
                }
            )
        states_by_gate[gate_id] = state

    applicable_ids = {
        gate.get("id") for gate in applicable if isinstance(gate.get("id"), str)
    }
    for supplied_id in set(states_by_gate) - applicable_ids:
        failures.append(
            {
                "code": "unexpected-gate-state",
                "stage_gate_id": supplied_id,
                "message": "state does not apply to the requested change stage",
            }
        )

    roadmap_digest = _canonical_digest(roadmap)
    snapshots: List[Dict[str, Any]] = []
    root_resolved = root.resolve()
    for gate in applicable:
        gate_id = gate["id"]
        state = states_by_gate.get(gate_id)
        if state is None:
            failures.append(
                {
                    "code": "missing-gate-state",
                    "stage_gate_id": gate_id,
                    "message": (
                        "this change is stage-gated; provide --gate-state "
                        "with complete milestone attestations"
                    ),
                }
            )
            continue
        expected_fields = {
            "schema_version",
            "kind",
            "roadmap_sha256",
            "source_set_digest",
            "stage_gate_id",
            "milestone",
            "after_change",
            "gate",
            "status",
            "requirements_sha256",
            "attestations",
            "gate_state_sha256",
        }
        unknown_fields = set(state) - expected_fields
        if unknown_fields:
            failures.append(
                {
                    "code": "unknown-gate-state-field",
                    "stage_gate_id": gate_id,
                    "message": "unsupported fields: {}".format(
                        ", ".join(sorted(unknown_fields))
                    ),
                }
            )
        expected_values = {
            "schema_version": "1.0",
            "kind": "openspec-roadmap-gate-state",
            "roadmap_sha256": roadmap_digest,
            "source_set_digest": roadmap.get("source_set_digest"),
            "stage_gate_id": gate_id,
            "milestone": gate.get("milestone"),
            "after_change": gate.get("after_change"),
            "gate": "outcome-verified",
            "status": "PASS",
            "requirements_sha256": _canonical_digest(
                gate.get("requirements", [])
            ),
        }
        for field, expected in expected_values.items():
            if state.get(field) != expected:
                failures.append(
                    {
                        "code": "gate-state-binding-mismatch",
                        "stage_gate_id": gate_id,
                        "field": field,
                        "expected": expected,
                        "actual": state.get(field),
                        "message": "gate state is stale or does not bind the declared stage gate",
                    }
                )
        if state.get("gate_state_sha256") != _gate_state_digest(state):
            failures.append(
                {
                    "code": "gate-state-digest-mismatch",
                    "stage_gate_id": gate_id,
                    "message": "gate state content digest does not match",
                }
            )

        requirements = {
            requirement.get("change"): requirement.get("gate")
            for requirement in gate.get("requirements", [])
            if isinstance(requirement, dict)
        }
        attestations = state.get("attestations")
        if not isinstance(attestations, list):
            failures.append(
                {
                    "code": "gate-attestations-missing",
                    "stage_gate_id": gate_id,
                    "message": "attestations must be an array",
                }
            )
            attestations = []
        attestations_by_change: Dict[str, Dict[str, Any]] = {}
        for attestation_index, attestation in enumerate(attestations):
            if not isinstance(attestation, dict):
                failures.append(
                    {
                        "code": "invalid-gate-attestation",
                        "stage_gate_id": gate_id,
                        "message": "attestation {} must be an object".format(
                            attestation_index
                        ),
                    }
                )
                continue
            unknown_attestation = set(attestation) - {
                "change",
                "gate",
                "status",
                "evidence",
                "attestation_sha256",
            }
            if unknown_attestation:
                failures.append(
                    {
                        "code": "unknown-gate-attestation-field",
                        "stage_gate_id": gate_id,
                        "message": "unsupported attestation fields: {}".format(
                            ", ".join(sorted(unknown_attestation))
                        ),
                    }
                )
            attested_change = attestation.get("change")
            if attested_change in attestations_by_change:
                failures.append(
                    {
                        "code": "duplicate-gate-attestation",
                        "stage_gate_id": gate_id,
                        "change": attested_change,
                        "message": "each required change needs exactly one attestation",
                    }
                )
            if isinstance(attested_change, str):
                attestations_by_change[attested_change] = attestation
            expected_gate = requirements.get(attested_change)
            if expected_gate is None:
                failures.append(
                    {
                        "code": "unexpected-gate-attestation",
                        "stage_gate_id": gate_id,
                        "change": attested_change,
                        "message": "attestation does not belong to gate requirements",
                    }
                )
            elif attestation.get("gate") != expected_gate:
                failures.append(
                    {
                        "code": "gate-attestation-level-mismatch",
                        "stage_gate_id": gate_id,
                        "change": attested_change,
                        "message": "attestation gate does not match the roadmap requirement",
                    }
                )
            if attestation.get("status") != "PASS":
                failures.append(
                    {
                        "code": "gate-attestation-status",
                        "stage_gate_id": gate_id,
                        "change": attested_change,
                        "message": "every milestone requirement must have PASS status",
                    }
                )
            if attestation.get("attestation_sha256") != _attestation_digest(
                attestation
            ):
                failures.append(
                    {
                        "code": "gate-attestation-digest-mismatch",
                        "stage_gate_id": gate_id,
                        "change": attested_change,
                        "message": "attestation content digest does not match",
                    }
                )
            evidence = attestation.get("evidence")
            if not isinstance(evidence, list):
                failures.append(
                    {
                        "code": "gate-evidence-missing",
                        "stage_gate_id": gate_id,
                        "change": attested_change,
                        "message": "evidence must be an array",
                    }
                )
                evidence = []
            evidence_kinds: List[str] = []
            for evidence_index, evidence_item in enumerate(evidence):
                if not isinstance(evidence_item, dict):
                    failures.append(
                        {
                            "code": "invalid-gate-evidence",
                            "stage_gate_id": gate_id,
                            "change": attested_change,
                            "message": "evidence {} must be an object".format(
                                evidence_index
                            ),
                        }
                    )
                    continue
                if set(evidence_item) != {"kind", "path", "sha256"}:
                    failures.append(
                        {
                            "code": "invalid-gate-evidence-fields",
                            "stage_gate_id": gate_id,
                            "change": attested_change,
                            "message": "evidence requires exactly kind, path, and sha256",
                        }
                    )
                evidence_kind = evidence_item.get("kind")
                if (
                    not isinstance(evidence_kind, str)
                    or not re.fullmatch(
                        r"[a-z0-9]+(?:-[a-z0-9]+)*",
                        evidence_kind,
                    )
                ):
                    failures.append(
                        {
                            "code": "invalid-gate-evidence-kind",
                            "stage_gate_id": gate_id,
                            "change": attested_change,
                            "message": "evidence kind must be lowercase kebab-case",
                        }
                    )
                else:
                    evidence_kinds.append(evidence_kind)
                relative_path = evidence_item.get("path")
                if (
                    not isinstance(relative_path, str)
                    or not relative_path
                    or relative_path.startswith("/")
                    or ".." in Path(relative_path).parts
                ):
                    failures.append(
                        {
                            "code": "unsafe-gate-evidence-path",
                            "stage_gate_id": gate_id,
                            "change": attested_change,
                            "message": "evidence path must be project-relative without '..'",
                        }
                    )
                    continue
                evidence_path = (root_resolved / relative_path).resolve()
                try:
                    evidence_path.relative_to(root_resolved)
                except ValueError:
                    failures.append(
                        {
                            "code": "unsafe-gate-evidence-path",
                            "stage_gate_id": gate_id,
                            "change": attested_change,
                            "message": "evidence path escapes the project root",
                        }
                    )
                    continue
                try:
                    actual_digest = hashlib.sha256(
                        evidence_path.read_bytes()
                    ).hexdigest()
                except OSError as error:
                    failures.append(
                        {
                            "code": "unreadable-gate-evidence",
                            "stage_gate_id": gate_id,
                            "change": attested_change,
                            "path": relative_path,
                            "message": str(error),
                        }
                    )
                    continue
                if actual_digest != evidence_item.get("sha256"):
                    failures.append(
                        {
                            "code": "gate-evidence-digest-drift",
                            "stage_gate_id": gate_id,
                            "change": attested_change,
                            "path": relative_path,
                            "expected": evidence_item.get("sha256"),
                            "actual": actual_digest,
                            "message": "current evidence bytes do not match the attestation",
                        }
                    )
            expected_kinds = set(gate.get("required_evidence", []))
            if (
                set(evidence_kinds) != expected_kinds
                or len(evidence_kinds) != len(set(evidence_kinds))
            ):
                failures.append(
                    {
                        "code": "gate-evidence-kind-closure",
                        "stage_gate_id": gate_id,
                        "change": attested_change,
                        "message": "each attestation must provide every required evidence kind exactly once",
                    }
                )
        if set(attestations_by_change) != set(requirements):
            failures.append(
                {
                    "code": "gate-attestation-closure",
                    "stage_gate_id": gate_id,
                    "message": "attestations must exactly cover every milestone requirement",
                }
            )
        snapshots.append(
            {
                "stage_gate_id": gate_id,
                "milestone": gate.get("milestone"),
                "after_change": gate.get("after_change"),
                "requirements": gate.get("requirements", []),
                "status": "PASS" if not any(
                    failure.get("stage_gate_id") == gate_id
                    for failure in failures
                ) else "FAIL",
                "gate_state_sha256": state.get("gate_state_sha256"),
            }
        )
    return snapshots, failures


def _bootstrap_forward_validation(
    roadmap: Dict[str, Any],
    source_index: Dict[str, Any],
    change: Dict[str, Any],
) -> Dict[str, Any]:
    """Validate all canonical fields except the evidence closure being bootstrapped."""

    roles = {"root", "middle", "high-risk"}
    target_roles = [
        role
        for role in change.get("forward_test_roles", [])
        if role in roles
    ]
    eligibility_issues: List[Dict[str, Any]] = []
    if not target_roles:
        eligibility_issues.append(
            {
                "level": "error",
                "code": "forward-bootstrap-non-target",
                "path": "changes.{}.forward_test_roles".format(
                    change.get("name")
                ),
                "message": "bootstrap is limited to declared revised root/middle/high-risk targets",
            }
        )
    for role in target_roles:
        owners = [
            item.get("name")
            for item in roadmap.get("changes", [])
            if role in item.get("forward_test_roles", [])
        ]
        if owners != [change.get("name")]:
            eligibility_issues.append(
                {
                    "level": "error",
                    "code": "forward-bootstrap-role-closure",
                    "path": "changes.{}.forward_test_roles".format(
                        change.get("name")
                    ),
                    "message": "role '{}' must identify this unique roadmap target".format(
                        role
                    ),
                }
            )
    report = validate_roadmap(
        roadmap,
        source_index,
        strict=False,
        replay_forward=False,
    )

    def evidence_issue(issue: Dict[str, Any]) -> bool:
        path = str(issue.get("path", ""))
        code = str(issue.get("code", ""))
        return (
            path == "selection_evidence"
            or path.startswith("selection_evidence.")
            or "refinement" in code
            or code.startswith("winner-")
            or code.startswith("legacy-")
            or code.startswith("preserved-legacy-")
            or code.startswith("unused-winner-source-slot")
        )

    blocking = [
        issue for issue in report["issues"] if not evidence_issue(issue)
    ] + eligibility_issues
    errors = sum(issue["level"] == "error" for issue in blocking)
    warnings = sum(issue["level"] == "warning" for issue in blocking)
    return {
        "valid": errors == 0 and warnings == 0,
        "strict": True,
        "mode": "forward-test-bootstrap",
        "summary": {"errors": errors, "warnings": warnings},
        "issues": blocking,
        "deferred_evidence_issues": [
            issue for issue in report["issues"] if evidence_issue(issue)
        ],
    }


def resolve(
    root: Path,
    roadmap: Dict[str, Any],
    source_index: Dict[str, Any],
    change_name: str,
    gate_states: Optional[List[Dict[str, Any]]] = None,
    bootstrap_forward_test: bool = False,
    gate_trust_policy_path: Optional[Path] = None,
) -> Dict[str, Any]:
    root = root.resolve()
    change = next(
        (
            item
            for item in roadmap.get("changes", [])
            if item.get("name") == change_name
        ),
        None,
    )
    if not change:
        raise ValueError("unknown change '{}'".format(change_name))
    validation = (
        _bootstrap_forward_validation(roadmap, source_index, change)
        if bootstrap_forward_test
        else validate_roadmap(roadmap, source_index, strict=True)
    )
    if not validation["valid"]:
        return {
            "ok": False,
            "error_type": "roadmap_validation_failure",
            "change": change_name,
            "validation": validation,
            "warnings": source_index.get("warnings", []),
        }

    current_documents, failures = _fresh_index(root, source_index)
    if failures:
        return {
            "ok": False,
            "error_type": "freshness_failure",
            "change": change_name,
            "failures": failures,
            "warnings": source_index.get("warnings", []),
        }

    target_state_failures = (
        []
        if bootstrap_forward_test
        else _target_archive_precondition(
            root, change_name
        )
    )
    if target_state_failures:
        return {
            "ok": False,
            "error_type": "target_state_precondition_failure",
            "change": change_name,
            "failures": target_state_failures,
            "warnings": source_index.get("warnings", []),
        }

    phase_gate_snapshot, phase_gate_failures = (
        ([], [])
        if bootstrap_forward_test
        else _resolve_authoritative_phase_gates(
            root,
            roadmap,
            change,
            gate_states,
            gate_trust_policy_path,
        )
    )
    if phase_gate_failures:
        return {
            "ok": False,
            "error_type": "phase_gate_precondition_failure",
            "change": change_name,
            "failures": phase_gate_failures,
            "phase_gate_snapshot": phase_gate_snapshot,
            "warnings": source_index.get("warnings", []),
        }

    (
        ordinary_dependency_snapshot,
        apply_preconditions,
        verified_lineage_capabilities,
        ordinary_archive_revisions,
        ordinary_dependency_failures,
    ) = (
        (
            {
                "direct_dependencies": [],
                "authoritative_archives": [],
                "verified_lineage_capabilities": [],
            },
            _apply_time_preconditions(change),
            set(),
            [],
            [],
        )
        if bootstrap_forward_test
        else _resolve_authoritative_ordinary_dependencies(
            root, roadmap, change
        )
    )
    if ordinary_dependency_failures:
        return {
            "ok": False,
            "error_type": (
                "ordinary_dependency_precondition_failure"
            ),
            "change": change_name,
            "failures": ordinary_dependency_failures,
            "ordinary_dependency_snapshot": (
                ordinary_dependency_snapshot
            ),
            "phase_gate_snapshot": phase_gate_snapshot,
            "warnings": source_index.get("warnings", []),
        }

    main_specs_snapshot, main_specs_failures = _resolve_main_specs(
        root,
        roadmap,
        change,
        verified_lineage_capabilities,
    )
    if main_specs_failures:
        return {
            "ok": False,
            "error_type": "main_specs_precondition_failure",
            "change": change_name,
            "failures": main_specs_failures,
            "main_specs_snapshot": main_specs_snapshot,
            "phase_gate_snapshot": phase_gate_snapshot,
            "warnings": source_index.get("warnings", []),
        }
    root_spec_failures = (
        []
        if bootstrap_forward_test
        or _has_applicable_stage_gate(roadmap, change)
        else _authoritative_spec_validation_failures(
            root, roadmap
        )
    )
    if root_spec_failures:
        return {
            "ok": False,
            "error_type": (
                "authoritative_spec_validation_failure"
            ),
            "change": change_name,
            "failures": root_spec_failures,
            "main_specs_snapshot": main_specs_snapshot,
            "ordinary_dependency_snapshot": (
                ordinary_dependency_snapshot
            ),
            "warnings": source_index.get("warnings", []),
        }

    indexed_documents = {
        document["doc_id"]: document for document in source_index["documents"]
    }
    indexed_sections: Dict[str, Tuple[Dict[str, Any], Dict[str, Any]]] = {}
    for document in source_index["documents"]:
        for section in document["sections"]:
            indexed_sections[section["section_id"]] = (document, section)

    brief = change["artifact_brief"]
    packet_resolution_failures: List[Dict[str, Any]] = []
    proposal = {
        "directives": brief["proposal"].get("must_state", []),
        "source_contract": _resolve_source_contract(
            brief["proposal"]["source_contract"],
            root,
            indexed_documents,
            indexed_sections,
            current_documents,
            packet_resolution_failures,
        ),
    }
    specs: List[Dict[str, Any]] = []
    for spec in brief["specs"]:
        seeds: List[Dict[str, Any]] = []
        for seed in spec["requirement_seeds"]:
            seed_copy = dict(seed)
            seed_copy["sources"] = _resolve_refs(
                seed["source_refs"],
                root,
                indexed_documents,
                indexed_sections,
                current_documents,
                packet_resolution_failures,
            )
            seed_copy.pop("source_refs", None)
            seeds.append(seed_copy)
        specs.append(
            {
                "capability": spec["capability"],
                "requirement_seeds": seeds,
                "source_contract": _resolve_source_contract(
                    spec["source_contract"],
                    root,
                    indexed_documents,
                    indexed_sections,
                    current_documents,
                    packet_resolution_failures,
                ),
            }
        )
    design = {
        "directives": brief["design"].get("decisions", []),
        "source_contract": _resolve_source_contract(
            brief["design"]["source_contract"],
            root,
            indexed_documents,
            indexed_sections,
            current_documents,
            packet_resolution_failures,
        ),
    }
    tasks = {
        "directives": brief["tasks"].get("acceptance", []),
        "source_contract": _resolve_source_contract(
            brief["tasks"]["source_contract"],
            root,
            indexed_documents,
            indexed_sections,
            current_documents,
            packet_resolution_failures,
        ),
        "apply_preconditions": copy.deepcopy(apply_preconditions),
    }
    if packet_resolution_failures:
        return {
            "ok": False,
            "error_type": "source_materialization_failure",
            "change": change_name,
            "failures": packet_resolution_failures,
            "warnings": source_index.get("warnings", []),
        }
    terminal_failures: List[Dict[str, Any]] = []
    if not bootstrap_forward_test:
        if not _has_applicable_stage_gate(roadmap, change):
            terminal_failures.extend(
                _authoritative_spec_validation_failures(
                    root, roadmap
                )
            )
    if (
        not bootstrap_forward_test
        and (
            ordinary_dependency_snapshot.get(
                "authoritative_archives"
            )
            or ordinary_dependency_snapshot.get(
                "authoritative_active_artifacts"
            )
        )
    ):
        (
            terminal_ordinary_snapshot,
            _,
            _,
            _,
            terminal_ordinary_failures,
        ) = _resolve_authoritative_ordinary_dependencies(
            root, roadmap, change
        )
        terminal_failures.extend(terminal_ordinary_failures)
        if (
            not terminal_ordinary_failures
            and terminal_ordinary_snapshot
            != ordinary_dependency_snapshot
        ):
            terminal_failures.append(
                {
                    "code": (
                        "ordinary-dependency-terminal-state-drift"
                    ),
                    "message": (
                        "ordinary dependency authority changed during "
                        "packet resolution"
                    ),
                }
            )
    if not bootstrap_forward_test and phase_gate_snapshot:
        (
            terminal_phase_snapshot,
            terminal_phase_failures,
        ) = _resolve_authoritative_phase_gates(
            root,
            roadmap,
            change,
            gate_states,
            gate_trust_policy_path,
        )
        terminal_failures.extend(terminal_phase_failures)
        if (
            not terminal_phase_failures
            and terminal_phase_snapshot != phase_gate_snapshot
        ):
            terminal_failures.append(
                {
                    "code": "phase-gate-terminal-state-drift",
                    "message": (
                        "phase-gate archive/receipt authority changed "
                        "during packet resolution"
                    ),
                }
            )
    terminal_failures.extend(
        _terminal_archive_snapshot_failures(
            root, ordinary_archive_revisions
        )
    )
    terminal_failures.extend(
        _terminal_main_spec_snapshot_failures(
            root, main_specs_snapshot
        )
    )
    terminal_failures.extend(
        _terminal_source_snapshot_failures(
            root, source_index, current_documents
        )
    )
    if not bootstrap_forward_test:
        for failure in _target_archive_precondition(
            root, change_name
        ):
            terminal_failures.append(
                {
                    **failure,
                    "code": (
                        "target-terminal-archive-state-drift"
                        if failure.get("code")
                        == "target-change-already-archived"
                        else failure.get("code")
                    ),
                }
            )
    if terminal_failures:
        return {
            "ok": False,
            "error_type": "terminal_revision_failure",
            "change": change_name,
            "failures": terminal_failures,
            "ordinary_dependency_snapshot": (
                ordinary_dependency_snapshot
            ),
            "phase_gate_snapshot": phase_gate_snapshot,
            "warnings": source_index.get("warnings", []),
        }
    public_main_specs_snapshot = [
        {
            key: value
            for key, value in snapshot.items()
            if not key.startswith("_")
        }
        for snapshot in main_specs_snapshot
    ]
    if bootstrap_forward_test:
        return {
            "ok": True,
            "kind": "forward-test-bootstrap-workspace",
            "mode": "forward-test-bootstrap",
            "propose_eligible": False,
            "apply_eligible": not apply_preconditions,
            "apply_preconditions": apply_preconditions,
            "change": change_name,
            "intent": change["intent"],
            "source_set_digest": source_index["source_set_digest"],
            "warnings": source_index.get("warnings", []),
            "main_specs_snapshot": public_main_specs_snapshot,
            "phase_gate_snapshot": [],
            "dependency_gates": change["depends_on"],
            "capability_impacts": change["capability_impacts"],
            "evidence_materialization": {
                "roles": [
                    role
                    for role in change.get("forward_test_roles", [])
                    if role in {"root", "middle", "high-risk"}
                ],
                "expansion_binding": revised_expansion_binding(
                    roadmap, change
                ),
                "purpose_remediation_required": [
                    impact["capability"]
                    for impact in change.get("capability_impacts", [])
                    if impact.get("capability_effect") == "introduce"
                ],
                "source_inputs": {
                    "intent_evidence": proposal,
                    "behavior_evidence": specs,
                    "technical_constraint_evidence": design,
                    "acceptance_evidence": tasks,
                },
                "fixed_replay_commands": [
                    "openspec validate --specs --strict --json",
                    "openspec validate {} --strict --json".format(
                        change_name
                    ),
                    "openspec archive {} -y --json".format(change_name),
                    "openspec validate --specs --strict --json",
                ],
            },
        }
    seeds_by_capability: Dict[str, Dict[str, Dict[str, Any]]] = {
        spec["capability"]: {
            seed["name"]: seed
            for seed in spec.get("requirement_seeds", [])
            if isinstance(seed, dict) and isinstance(seed.get("name"), str)
        }
        for spec in brief.get("specs", [])
        if isinstance(spec, dict)
    }
    refinement_contracts: List[Dict[str, Any]] = []
    for impact in change.get("capability_impacts", []):
        capability_id = impact["capability"]
        summaries = {
            summary.get("summary_sha256"): summary
            for summary in impact.get("requirement_summaries", [])
            if isinstance(summary, dict)
        }
        refinements = {
            refinement.get("operation_sha256"): refinement
            for refinement in impact.get("requirement_refinements", [])
            if isinstance(refinement, dict)
        }
        for operation in impact.get("requirement_ops", []):
            operation_digest = requirement_operation_digest(
                change_name, capability_id, operation
            )
            refinement = refinements.get(operation_digest, {})
            target = operation_target(operation)
            seed = (
                seeds_by_capability.get(capability_id, {}).get(target)
                if target is not None
                else None
            )
            refinement_contracts.append(
                {
                    "capability": capability_id,
                    "summary_sha256": refinement.get("summary_sha256"),
                    "summary": summaries.get(
                        refinement.get("summary_sha256")
                    ),
                    "kind": refinement.get("kind"),
                    "rationale": refinement.get("rationale"),
                    "operation_sha256": operation_digest,
                    "operation": operation,
                    "seed_sha256": (
                        requirement_seed_digest(
                            change_name, capability_id, seed
                        )
                        if isinstance(seed, dict)
                        else None
                    ),
                    "seed": seed,
                }
            )
    snapshots_by_capability = {
        snapshot["capability"]: snapshot
        for snapshot in public_main_specs_snapshot
    }
    purpose_seeds = {
        capability["id"]: capability["purpose"]
        for capability in roadmap.get("capabilities", [])
        if isinstance(capability, dict)
    }
    operation_handoffs: List[Dict[str, Any]] = []
    for impact in change.get("capability_impacts", []):
        capability = impact["capability"]
        snapshot = snapshots_by_capability.get(capability, {})
        current_requirements = {
            requirement["name"]: requirement
            for requirement in snapshot.get("requirements", [])
        }
        rename_sources_by_target = {
            operation["to"]: operation["from"]
            for operation in impact.get("requirement_ops", [])
            if operation.get("op") == "RENAMED"
        }
        for operation in impact.get("requirement_ops", []):
            op_name = operation["op"]
            current_name = (
                operation.get("from")
                if op_name == "RENAMED"
                else rename_sources_by_target.get(
                    operation.get("requirement")
                )
                if op_name == "MODIFIED"
                and operation.get("requirement")
                in rename_sources_by_target
                else operation.get("requirement")
            )
            target_name = operation_target(operation)
            current = current_requirements.get(current_name)
            expected_post_state = {
                "requirement_present": (
                    target_name
                    if target_name is not None
                    else operation.get("to")
                ),
                "requirement_absent": (
                    operation.get("requirement")
                    if op_name == "REMOVED"
                    else operation.get("from")
                    if op_name == "RENAMED"
                    else None
                ),
                "body_source": (
                    "requirement-seed"
                    if op_name in {"ADDED", "MODIFIED"}
                    else "preserve-current-block"
                    if op_name == "RENAMED"
                    else "none"
                ),
            }
            operation_handoffs.append(
                {
                    "capability": capability,
                    "state_before": snapshot.get("actual_state"),
                    "purpose_seed": purpose_seeds.get(capability),
                    "operation": operation,
                    "base_requirement": current_name,
                    "rename_then_modify": (
                        {
                            "from": current_name,
                            "to": operation.get("requirement"),
                        }
                        if op_name == "MODIFIED"
                        and operation.get("requirement")
                        in rename_sources_by_target
                        else None
                    ),
                    "current_requirement_block": (
                        current.get("raw")
                        if op_name in {"MODIFIED", "RENAMED"}
                        and isinstance(current, dict)
                        else None
                    ),
                    "current_scenario_names": (
                        current.get("scenarios")
                        if op_name in {"MODIFIED", "RENAMED"}
                        and isinstance(current, dict)
                        else []
                    ),
                    "removal_reason": (
                        operation.get("reason")
                        if op_name == "REMOVED"
                        else None
                    ),
                    "removal_migration": (
                        operation.get("migration")
                        if op_name == "REMOVED"
                        else None
                    ),
                    "expected_post_state": expected_post_state,
                }
            )
    payload = {
        "ok": True,
        "kind": "resolved-change-packet",
        "mode": "propose",
        "propose_eligible": True,
        "apply_eligible": not apply_preconditions,
        "apply_preconditions": apply_preconditions,
        "change": change_name,
        "intent": change["intent"],
        "source_set_digest": source_index["source_set_digest"],
        "warnings": source_index.get("warnings", []),
        "main_specs_snapshot": public_main_specs_snapshot,
        "phase_gate_snapshot": phase_gate_snapshot,
        "ordinary_dependency_snapshot": (
            ordinary_dependency_snapshot
        ),
        "dependency_gates": change["depends_on"],
        "capability_impacts": change["capability_impacts"],
        "operation_handoffs": operation_handoffs,
        "refinement_contracts": refinement_contracts,
        "artifact_order": ["proposal", "specs", "design", "tasks"],
        "artifacts": {
            "proposal": proposal,
            "specs": specs,
            "design": design,
            "tasks": tasks,
        },
    }
    return payload


def _source_markdown(source: Dict[str, Any]) -> List[str]:
    longest_fence = max(
        (len(match.group(0)) for match in re.finditer(r"`+", source["excerpt"])),
        default=0,
    )
    fence = "`" * max(3, longest_fence + 1)
    return [
        "#### `{}` lines {}-{}".format(
            source["path"], source["line_start"], source["line_end"]
        ),
        "",
        "- Heading: {}".format(" > ".join(source["heading_path"])),
        "- Section: `{}`".format(source["section_id"]),
        "- Digest: `{}`".format(source["content_sha256"]),
        "- Why: {}".format(source["rationale"]),
        "",
        fence + "markdown",
        source["excerpt"],
        fence,
        "",
    ]


def _safe_markdown_block(content: str) -> List[str]:
    longest_fence = max(
        (len(match.group(0)) for match in re.finditer(r"`+", content)),
        default=0,
    )
    fence = "`" * max(3, longest_fence + 1)
    return [fence + "markdown", content, fence]


def _source_contract_markdown(contract: Dict[str, Any]) -> List[str]:
    lines: List[str] = []
    for title, key in (
        ("Must Read", "must_read"),
        ("Related Read", "related_read"),
        (
            "Negative and Deferred Read",
            "negative_and_deferred_read",
        ),
    ):
        lines.extend(["### {}".format(title), ""])
        if contract[key]:
            for source in contract[key]:
                lines.extend(_source_markdown(source))
        else:
            lines.extend(["- None", ""])
    lines.extend(["### Resolution Notes", ""])
    lines.extend(
        ["- {}".format(note) for note in contract["resolution_notes"]]
        or ["- None"]
    )
    lines.append("")
    return lines


def as_markdown(payload: Dict[str, Any]) -> str:
    if not payload.get("ok"):
        error_type = payload.get("error_type")
        failure_contracts = {
            "freshness_failure": (
                "Source Freshness Failure",
                (
                    "The packet is stale. Stop and regenerate the "
                    "source index and roadmap."
                ),
            ),
            "source_materialization_failure": (
                "Source Materialization Failure",
                (
                    "Pinned excerpts do not match their source "
                    "bindings. Stop before propose."
                ),
            ),
            "phase_gate_precondition_failure": (
                "Phase Gate Precondition Failure",
                (
                    "The delivery-stage milestone lacks authoritative "
                    "archive/outcome receipts. Stop before propose."
                ),
            ),
            "ordinary_dependency_precondition_failure": (
                "Ordinary Dependency Precondition Failure",
                (
                    "A propose-time dependency lacks content-addressed "
                    "authority. Materialize the required artifacts or "
                    "archive before propose."
                ),
            ),
            "target_state_precondition_failure": (
                "Target State Precondition Failure",
                (
                    "The target change archive state conflicts with an "
                    "ordinary propose. Stop and select a current target."
                ),
            ),
            "terminal_revision_failure": (
                "Terminal Revision Failure",
                (
                    "Source, main-spec, archive, or target state changed "
                    "during resolution. Discard this packet and rerun."
                ),
            ),
            "authoritative_spec_validation_failure": (
                "Authoritative Spec Validation Failure",
                (
                    "Pinned OpenSpec strict validation rejected current "
                    "main specs. Repair or replan before propose."
                ),
            ),
        }
        heading, guidance = failure_contracts.get(
            error_type,
            (
                "Main Specs Precondition Failure",
                (
                    "The live main specs do not match this capability "
                    "impact. Stop and replan before propose."
                ),
            ),
        )
        lines = [
            "# {}".format(heading),
            "",
            guidance,
            "",
        ]
        for failure in payload.get("failures", []):
            lines.append("- `{}`: {}".format(failure["code"], failure["message"]))
        lines.append("")
        return "\n".join(lines)

    if payload.get("kind") == "forward-test-bootstrap-workspace":
        materialization = payload["evidence_materialization"]
        source_inputs = materialization["source_inputs"]
        lines = [
            "# Forward-test Evidence Bootstrap Workspace: `{}`".format(
                payload["change"]
            ),
            "",
            "- Freshness: **PASS**",
            "- Mode: `forward-test-bootstrap`",
            "- Propose eligible: **false**",
            "- Apply eligible: **{}**".format(
                str(payload.get("apply_eligible", False)).lower()
            ),
            "- Source set: `{}`".format(payload["source_set_digest"]),
            "",
            (
                "This is an evidence-materialization workspace, not a resolved "
                "change packet. It cannot be handed to `$openspec-propose`."
            ),
            "",
            "## Representative binding",
            "",
            "- Roles: {}".format(
                ", ".join(materialization["roles"]) or "None"
            ),
            "- Expansion binding: `{}`".format(
                materialization["expansion_binding"]
            ),
            "- Purpose remediation: {}".format(
                ", ".join(
                    materialization["purpose_remediation_required"]
                )
                or "None"
            ),
            "",
            "## Apply-time preconditions",
            "",
        ]
        if payload.get("apply_preconditions"):
            for dependency in payload["apply_preconditions"]:
                lines.append(
                    "- `{change}` / `{type}` / `{gate}`: **{status}** — "
                    "{message}".format(**dependency)
                )
        else:
            lines.append("- None.")
        lines.extend(
            [
            "",
            "## Capability operation inputs",
            "",
            ]
        )
        for impact in payload["capability_impacts"]:
            operations = []
            for operation in impact.get("requirement_ops", []):
                if operation["op"] == "RENAMED":
                    operations.append(
                        "RENAMED({}→{})".format(
                            operation["from"], operation["to"]
                        )
                    )
                else:
                    operations.append(
                        "{}({})".format(
                            operation["op"],
                            operation.get("requirement", ""),
                        )
                    )
            lines.append(
                "- `{}`: {}".format(
                    impact["capability"], ", ".join(operations)
                )
            )
        lines.extend(["", "## Bound evidence sources", ""])
        intent_evidence = source_inputs["intent_evidence"]
        lines.extend(
            ["### Intent evidence", ""]
            + [
                "- {}".format(directive)
                for directive in intent_evidence["directives"]
            ]
            + [""]
        )
        lines.extend(
            _source_contract_markdown(
                intent_evidence["source_contract"]
            )
        )
        for behavior in source_inputs["behavior_evidence"]:
            lines.extend(
                [
                    "### Behavior evidence for `{}`".format(
                        behavior["capability"]
                    ),
                    "",
                ]
            )
            for seed in behavior["requirement_seeds"]:
                lines.extend(
                    [
                        "- **{}**: {}".format(
                            seed["name"], seed["behavior"]
                        ),
                        "  - Scenarios: {}".format(
                            "; ".join(seed["scenario_obligations"])
                        ),
                        "",
                    ]
                )
                for source in seed["sources"]:
                    lines.extend(_source_markdown(source))
            lines.extend(
                _source_contract_markdown(behavior["source_contract"])
            )
        for title, key in (
            (
                "Technical-constraint evidence",
                "technical_constraint_evidence",
            ),
            ("Acceptance evidence", "acceptance_evidence"),
        ):
            evidence = source_inputs[key]
            lines.extend(["### {}".format(title), ""])
            lines.extend(
                [
                    "- {}".format(directive)
                    for directive in evidence["directives"]
                ]
                or ["- None"]
            )
            lines.append("")
            lines.extend(
                _source_contract_markdown(evidence["source_contract"])
            )
        lines.extend(["## Fixed replay", ""])
        for command in materialization["fixed_replay_commands"]:
            lines.append("- `{}`".format(command))
        lines.extend(
            [
                "",
                "## Next action",
                "",
                (
                    "Materialize only this representative's disposable "
                    "forward-test workspace, run the fixed replay, and seal "
                    "the evidence digests."
                ),
                (
                    "Do not invoke propose from bootstrap mode; rerun ordinary "
                    "resolution after strict roadmap closure."
                ),
                (
                    "The fixed replay does not prove any `implemented` "
                    "dependency; externally verify every apply-time "
                    "precondition before implementation."
                    if payload.get("apply_preconditions")
                    else "No deferred apply-time dependency is declared."
                ),
                "",
            ]
        )
        return "\n".join(lines)

    lines: List[str] = [
        "# Resolved Source Packet: `{}`".format(payload["change"]),
        "",
        "- Freshness: **PASS**",
        "- Mode: `{}`".format(payload["mode"]),
        "- Source set: `{}`".format(payload["source_set_digest"]),
        "- Artifact order: proposal → specs → design → tasks",
        "",
        "## Phase gate snapshot",
        "",
    ]
    if payload["phase_gate_snapshot"]:
        for gate in payload["phase_gate_snapshot"]:
            lines.append(
                "- `{}` / milestone `{}`: **{}**; anchor `{}`; {} required changes".format(
                    gate["stage_gate_id"],
                    gate["milestone"],
                    gate["status"],
                    gate["after_change"],
                    len(gate["requirements"]),
                )
            )
    else:
        lines.append("- No phase gate applies to this change.")
    ordinary = payload.get("ordinary_dependency_snapshot", {})
    direct_dependencies = ordinary.get("direct_dependencies", [])
    lines.extend(
        [
            "",
            "## Ordinary propose-time dependencies",
            "",
        ]
    )
    propose_dependencies = [
        dependency
        for dependency in direct_dependencies
        if dependency.get("scope") == "propose-time"
    ]
    if propose_dependencies:
        for dependency in propose_dependencies:
            authority = (
                dependency.get("archive")
                or dependency.get("active_artifacts")
                or {}
            )
            lines.append(
                "- `{change}` / `{type}` / `{gate}`: **{status}**"
                " (authority `{authority}`)".format(
                    change=dependency.get("change"),
                    type=dependency.get("type"),
                    gate=dependency.get("gate"),
                    status=dependency.get("status"),
                    authority=(
                        authority.get("tree_sha256")
                        or "missing"
                    ),
                )
            )
    else:
        lines.append("- No ordinary propose-time dependency applies.")
    lines.extend(["", "## Apply-time preconditions", ""])
    lines.append(
        "- Apply eligible: **{}**".format(
            str(payload.get("apply_eligible", False)).lower()
        )
    )
    if payload.get("apply_preconditions"):
        for dependency in payload["apply_preconditions"]:
            lines.append(
                "- `{change}` / `{type}` / `{gate}`: **{status}** — "
                "{message}".format(**dependency)
            )
    else:
        lines.append("- None.")
    lines.extend(
        [
        "",
        "## Live main specs precondition",
        "",
        ]
    )
    for snapshot in payload["main_specs_snapshot"]:
        lines.append(
            "- `{}`: expected `{}`, observed `{}` at `{}` (sha256: `{}`)".format(
                snapshot["capability"],
                snapshot["expected_state"],
                snapshot["actual_state"],
                snapshot["path"],
                snapshot["sha256"] or "absent",
            )
        )
    lines.append("")
    lines.extend(["## Winner refinement contracts", ""])
    for contract in payload.get("refinement_contracts", []):
        summary = contract.get("summary") or {}
        operation = contract.get("operation") or {}
        seed = contract.get("seed") or {}
        lines.extend(
            [
                "- `{}`: `{}` → `{}` → `{}`".format(
                    contract.get("capability"),
                    contract.get("summary_sha256") or "legacy-slot",
                    contract.get("operation_sha256") or "missing-operation",
                    contract.get("seed_sha256") or "no-seed",
                ),
                "  - Mapping: `{}` — {}".format(
                    contract.get("kind") or "unknown",
                    contract.get("rationale") or "",
                ),
                "  - Summary: {}".format(
                    summary.get("summary") or "preserved legacy operation slot"
                ),
                "  - Operation: `{}` {}".format(
                    operation.get("op", "?"),
                    operation_target(operation) or operation.get("requirement", ""),
                ),
                "  - Seed: {}".format(seed.get("name") or "None"),
            ]
        )
    if not payload.get("refinement_contracts"):
        lines.append("- None")
    lines.append("")
    lines.extend(["## Exact operation handoffs", ""])
    for handoff in payload.get("operation_handoffs", []):
        operation = handoff["operation"]
        op_name = operation["op"]
        identity = (
            "{} → {}".format(operation["from"], operation["to"])
            if op_name == "RENAMED"
            else operation.get("requirement", "")
        )
        post = handoff["expected_post_state"]
        lines.extend(
            [
                "### `{}` — `{}` {}".format(
                    handoff["capability"], op_name, identity
                ),
                "",
                "- State before: `{}`".format(
                    handoff.get("state_before") or "unknown"
                ),
                "- Live base requirement: `{}`".format(
                    handoff.get("base_requirement") or "None"
                ),
                "- Capability Purpose seed: {}".format(
                    handoff.get("purpose_seed") or "None"
                ),
                "- Expected present: `{}`".format(
                    post.get("requirement_present") or "None"
                ),
                "- Expected absent: `{}`".format(
                    post.get("requirement_absent") or "None"
                ),
                "- Final body source: `{}`".format(
                    post.get("body_source") or "none"
                ),
            ]
        )
        if handoff.get("rename_then_modify"):
            chain = handoff["rename_then_modify"]
            lines.append(
                "- Ordered chain: `RENAMED({}→{})` then `MODIFIED({})`".format(
                    chain["from"], chain["to"], chain["to"]
                )
            )
        if op_name == "REMOVED":
            lines.extend(
                [
                    "- Reason: {}".format(
                        handoff.get("removal_reason") or "missing"
                    ),
                    "- Migration: {}".format(
                        handoff.get("removal_migration") or "missing"
                    ),
                ]
            )
        if handoff.get("current_scenario_names"):
            lines.append(
                "- Current Scenario names: {}".format(
                    "; ".join(handoff["current_scenario_names"])
                )
            )
        current_block = handoff.get("current_requirement_block")
        if isinstance(current_block, str) and current_block:
            lines.extend(["", "Current full requirement block:", ""])
            lines.extend(_safe_markdown_block(current_block))
        lines.append("")
    if not payload.get("operation_handoffs"):
        lines.extend(["- None", ""])
    if payload["warnings"]:
        lines.extend(["## Non-blocking source warnings", ""])
        for warning in payload["warnings"]:
            lines.append(
                "- `{}` in `{}`:{} — {}".format(
                    warning["code"],
                    warning.get("document", "?"),
                    warning.get("line", "?"),
                    warning["message"],
                )
            )
        lines.append("")

    proposal = payload["artifacts"]["proposal"]
    lines.extend(["## 1. Proposal directives", ""])
    lines.extend(["- {}".format(item) for item in proposal["directives"]] or ["- None"])
    lines.extend(["", "## 1. Proposal source contract", ""])
    lines.extend(_source_contract_markdown(proposal["source_contract"]))

    lines.extend(["## 2. Specs", ""])
    for spec in payload["artifacts"]["specs"]:
        lines.extend(["### Capability `{}`".format(spec["capability"]), ""])
        for seed in spec["requirement_seeds"]:
            lines.extend(
                [
                    "- **{}**: {}".format(seed["name"], seed["behavior"]),
                    "  - Scenarios: {}".format(
                        "; ".join(seed["scenario_obligations"])
                    ),
                ]
            )
            lines.extend(["", "#### Direct seed evidence", ""])
            for source in seed["sources"]:
                lines.extend(_source_markdown(source))
        lines.extend(["", "#### Capability source contract", ""])
        lines.extend(_source_contract_markdown(spec["source_contract"]))

    design = payload["artifacts"]["design"]
    lines.extend(["## 3. Design directives", ""])
    lines.extend(["- {}".format(item) for item in design["directives"]] or ["- None"])
    lines.extend(["", "## 3. Design source contract", ""])
    lines.extend(_source_contract_markdown(design["source_contract"]))

    tasks = payload["artifacts"]["tasks"]
    lines.extend(["## 4. Task directives", ""])
    lines.extend(["- {}".format(item) for item in tasks["directives"]] or ["- None"])
    lines.extend(["", "### Apply blockers", ""])
    if tasks.get("apply_preconditions"):
        for dependency in tasks["apply_preconditions"]:
            lines.append(
                "- [ ] Verify `{change}` reaches `{gate}` through "
                "external apply-time evidence ({type}).".format(
                    **dependency
                )
            )
    else:
        lines.append("- None.")
    lines.extend(["", "## 4. Task source contract", ""])
    lines.extend(_source_contract_markdown(tasks["source_contract"]))
    lines.extend(
        [
            "## Next action",
            "",
            "Invoke `$openspec-propose` using the exact change and capability mapping above.",
            (
                "After generation, run strict OpenSpec validation and "
                "compare every artifact with these sources."
            ),
            (
                "Do not apply the change until every apply-time "
                "precondition above is externally verified."
                if payload.get("apply_preconditions")
                else "No deferred apply-time dependency remains."
            ),
            "",
        ]
    )
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    parser.add_argument("--roadmap", required=True)
    parser.add_argument("--index", required=True)
    parser.add_argument("--change", required=True)
    parser.add_argument(
        "--forward-test-bootstrap",
        action="store_true",
        help=(
            "Resolve only a declared revised root/middle/high-risk target "
            "while selection evidence is still being bootstrapped."
        ),
    )
    parser.add_argument(
        "--gate-state",
        action="append",
        default=[],
        help="Repeat for each applicable stage-gate state JSON file.",
    )
    parser.add_argument(
        "--gate-trust-policy",
        help=(
            "Absolute path outside the project root to the independently "
            "selected verifier trust policy required by stage gates."
        ),
    )
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    parser.add_argument("--output")
    args = parser.parse_args(argv)

    try:
        payload = resolve(
            Path(args.root),
            load_json(Path(args.roadmap)),
            load_json(Path(args.index)),
            args.change,
            [load_json(Path(path)) for path in args.gate_state],
            bootstrap_forward_test=args.forward_test_bootstrap,
            gate_trust_policy_path=(
                Path(args.gate_trust_policy)
                if args.gate_trust_policy
                else None
            ),
        )
        rendered = (
            json.dumps(payload, ensure_ascii=False, indent=2)
            if args.format == "json"
            else as_markdown(payload)
        )
        if args.output:
            output = Path(args.output)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(rendered + ("" if rendered.endswith("\n") else "\n"), encoding="utf-8")
        print(rendered)
        return 0 if payload.get("ok") else 3
    except (OSError, ValueError, json.JSONDecodeError, KeyError, StopIteration) as error:
        print(
            json.dumps(
                {"ok": False, "error_type": "invalid_packet", "error": str(error)},
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
