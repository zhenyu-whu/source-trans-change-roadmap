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
    resolve_portable_path,
)
from openspec_delta import (
    is_placeholder_purpose,
    normalize_contract_text,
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
    path = resolve_portable_path(root, document["path"])
    lines = path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(lines[section["line_start"] - 1 : section["line_end"]]).rstrip()


def _requirement_headings(text: str) -> List[str]:
    return [
        match.group(1).strip()
        for match in re.finditer(r"^### Requirement:\s+(.+?)\s*$", text, re.MULTILINE)
    ]


def _resolve_main_specs(
    root: Path, roadmap: Dict[str, Any], change: Dict[str, Any]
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
    current_order = change.get("order")
    prior_touched_capabilities = {
        prior_impact.get("capability")
        for prior_change in roadmap.get("changes", [])
        if isinstance(prior_change, dict)
        and isinstance(prior_change.get("order"), int)
        and isinstance(current_order, int)
        and prior_change["order"] < current_order
        for prior_impact in prior_change.get("capability_impacts", [])
        if isinstance(prior_impact, dict)
        and isinstance(prior_impact.get("capability"), str)
    }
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
        headings: List[str] = []
        requirements: List[Dict[str, Any]] = []
        purpose: Optional[str] = None
        if exists:
            try:
                raw = path.read_bytes()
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
        first_brownfield_touch = (
            capability_records.get(capability_id, {}).get("lifecycle")
            == "existing"
            and capability_id not in prior_touched_capabilities
        )
        if first_brownfield_touch and actual_state == "present":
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
        resolved.append(
            {
                "doc_id": ref["doc_id"],
                "section_id": section_id,
                "path": indexed_document["path"],
                "heading_path": current_section["heading_path"],
                "line_start": current_section["line_start"],
                "line_end": current_section["line_end"],
                "content_sha256": current_section["content_sha256"],
                "rationale": ref["rationale"],
                "excerpt": _read_excerpt(root, current_document, current_section),
            }
        )
    return resolved


def _resolve_source_contract(
    contract: Dict[str, Any],
    root: Path,
    indexed_documents: Dict[str, Dict[str, Any]],
    indexed_sections: Dict[str, Tuple[Dict[str, Any], Dict[str, Any]]],
    current_documents: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    return {
        "must_read": _resolve_refs(
            contract["must_read"],
            root,
            indexed_documents,
            indexed_sections,
            current_documents,
        ),
        "related_read": _resolve_refs(
            contract["related_read"],
            root,
            indexed_documents,
            indexed_sections,
            current_documents,
        ),
        "negative_and_deferred_read": _resolve_refs(
            contract["negative_and_deferred_read"],
            root,
            indexed_documents,
            indexed_sections,
            current_documents,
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
    if (
        not isinstance(relative_path, str)
        or not relative_path
        or Path(relative_path).is_absolute()
        or ".." in Path(relative_path).parts
    ):
        return None, "path must be project-relative without '..'"
    root_fd: Optional[int] = None
    current_fd: Optional[int] = None
    file_fd: Optional[int] = None
    flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    try:
        root_fd = os.open(root, flags)
        current_fd = root_fd
        parts = Path(relative_path).parts
        for part in parts[:-1]:
            next_fd = os.open(part, flags, dir_fd=current_fd)
            if current_fd != root_fd:
                os.close(current_fd)
            current_fd = next_fd
        file_fd = os.open(
            parts[-1],
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=current_fd,
        )
        opened = os.fstat(file_fd)
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
            return None, "target must be a single-link regular file"
        lexical = os.stat(
            parts[-1], dir_fd=current_fd, follow_symlinks=False
        )
        if (
            lexical.st_dev != opened.st_dev
            or lexical.st_ino != opened.st_ino
            or not stat.S_ISREG(lexical.st_mode)
            or lexical.st_nlink != 1
        ):
            return None, "target changed or is not a regular file"
        chunks = []
        while True:
            chunk = os.read(file_fd, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks), None
    except OSError as error:
        return None, str(error)
    finally:
        if file_fd is not None:
            os.close(file_fd)
        if current_fd is not None and current_fd != root_fd:
            os.close(current_fd)
        if root_fd is not None:
            os.close(root_fd)


def _safe_directory_digest(
    root: Path, directory: Path
) -> Tuple[Optional[str], List[Dict[str, Any]]]:
    records = []
    failures: List[Dict[str, Any]] = []
    try:
        entries = sorted(directory.rglob("*"))
    except OSError as error:
        return None, [
            {
                "code": "archive-tree-unreadable",
                "path": str(directory),
                "message": str(error),
            }
        ]
    for entry in entries:
        relative = str(entry.relative_to(root))
        try:
            metadata = entry.lstat()
        except OSError as error:
            failures.append(
                {
                    "code": "archive-tree-unreadable",
                    "path": relative,
                    "message": str(error),
                }
            )
            continue
        if stat.S_ISLNK(metadata.st_mode):
            failures.append(
                {
                    "code": "unsafe-archive-tree-entry",
                    "path": relative,
                    "message": "archive trees cannot contain symlinks",
                }
            )
        elif stat.S_ISDIR(metadata.st_mode):
            records.append(
                {"path": relative, "kind": "directory"}
            )
        elif stat.S_ISREG(metadata.st_mode) and metadata.st_nlink == 1:
            raw, error = _read_safe_project_file(root, relative)
            if error is not None or raw is None:
                failures.append(
                    {
                        "code": "archive-tree-unreadable",
                        "path": relative,
                        "message": error,
                    }
                )
            else:
                records.append(
                    {
                        "path": relative,
                        "kind": "file",
                        "sha256": hashlib.sha256(raw).hexdigest(),
                    }
                )
        else:
            failures.append(
                {
                    "code": "unsafe-archive-tree-entry",
                    "path": relative,
                    "message": "archive entries must be directories or single-link regular files",
                }
            )
    return (
        _canonical_digest(records) if not failures else None,
        failures,
    )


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


def _verify_archived_delta(
    root: Path,
    roadmap_change: Dict[str, Any],
    archive_directory: Path,
) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    failures: List[Dict[str, Any]] = []
    parsed_by_capability: Dict[str, Dict[str, Any]] = {}
    impact_by_capability = {
        impact["capability"]: impact
        for impact in roadmap_change.get("capability_impacts", [])
    }
    delta_root = archive_directory / "specs"
    try:
        delta_entries = list(delta_root.iterdir())
    except OSError as error:
        return {}, [
            {
                "code": "archived-delta-root-unreadable",
                "change": roadmap_change["name"],
                "message": str(error),
            }
        ]
    actual_capabilities = set()
    for capability_directory in delta_entries:
        try:
            metadata = capability_directory.lstat()
        except OSError as error:
            failures.append(
                {
                    "code": "archived-delta-directory-unreadable",
                    "change": roadmap_change["name"],
                    "path": str(capability_directory.relative_to(root)),
                    "message": str(error),
                }
            )
            continue
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(
            metadata.st_mode
        ):
            failures.append(
                {
                    "code": "unsafe-archived-delta-directory",
                    "path": str(capability_directory.relative_to(root)),
                    "message": "delta capability path must be a real directory",
                }
            )
            continue
        capability = capability_directory.name
        actual_capabilities.add(capability)
        impact = impact_by_capability.get(capability)
        if impact is None:
            continue
        delta_relative = str(
            (capability_directory / "spec.md").relative_to(root)
        )
        delta_bytes, error = _read_safe_project_file(
            root, delta_relative
        )
        if error is not None or delta_bytes is None:
            failures.append(
                {
                    "code": "archived-delta-unreadable",
                    "capability": capability,
                    "path": delta_relative,
                    "message": error,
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
    if actual_capabilities != set(impact_by_capability):
        failures.append(
            {
                "code": "archived-delta-capability-closure",
                "change": roadmap_change["name"],
                "expected": sorted(impact_by_capability),
                "actual": sorted(actual_capabilities),
                "message": "archived delta capabilities must exactly match roadmap impacts",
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


def _cumulative_initial_requirement_states(
    roadmap: Dict[str, Any],
    touched_capabilities: Set[str],
) -> Tuple[
    Dict[str, Dict[str, Dict[str, Any]]],
    Set[str],
    List[Dict[str, Any]],
]:
    states: Dict[str, Dict[str, Dict[str, Any]]] = {}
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
        bound_capabilities.add(capability)
    return states, bound_capabilities, failures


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
        main_by_name = {
            requirement["name"]: requirement
            for requirement in parsed_main["requirements"]
        }
        exact_names_in_order = [
            requirement
            for requirement, expectation in expected.items()
            if expectation.get("state") == "exact"
        ]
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
            parsed_delta, sync_failures = _verify_archived_delta(
                root, roadmap_change, archived
            )
            for failure in sync_failures:
                failure["stage_gate_id"] = gate_id
            failures.extend(sync_failures)
            parsed_archives[archived_change] = (
                roadmap_change,
                parsed_delta,
            )
            tree_sha, tree_failures = _safe_directory_digest(
                root, archived
            )
            for failure in tree_failures:
                failure["stage_gate_id"] = gate_id
                failure["change"] = archived_change
            failures.extend(tree_failures)
            if tree_sha is not None:
                archive_records.append(
                    {
                        "change": archived_change,
                        "archive_path": str(archived.relative_to(root)),
                        "tree_sha256": tree_sha,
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

    current_documents, failures = _fresh_index(root.resolve(), source_index)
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
            root.resolve(), change_name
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
            root.resolve(),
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

    main_specs_snapshot, main_specs_failures = _resolve_main_specs(
        root.resolve(), roadmap, change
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

    indexed_documents = {
        document["doc_id"]: document for document in source_index["documents"]
    }
    indexed_sections: Dict[str, Tuple[Dict[str, Any], Dict[str, Any]]] = {}
    for document in source_index["documents"]:
        for section in document["sections"]:
            indexed_sections[section["section_id"]] = (document, section)

    brief = change["artifact_brief"]
    proposal = {
        "directives": brief["proposal"].get("must_state", []),
        "source_contract": _resolve_source_contract(
            brief["proposal"]["source_contract"],
            root,
            indexed_documents,
            indexed_sections,
            current_documents,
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
        ),
    }
    if bootstrap_forward_test:
        return {
            "ok": True,
            "kind": "forward-test-bootstrap-workspace",
            "mode": "forward-test-bootstrap",
            "propose_eligible": False,
            "change": change_name,
            "intent": change["intent"],
            "source_set_digest": source_index["source_set_digest"],
            "warnings": source_index.get("warnings", []),
            "main_specs_snapshot": main_specs_snapshot,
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
        for snapshot in main_specs_snapshot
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
        "change": change_name,
        "intent": change["intent"],
        "source_set_digest": source_index["source_set_digest"],
        "warnings": source_index.get("warnings", []),
        "main_specs_snapshot": main_specs_snapshot,
        "phase_gate_snapshot": phase_gate_snapshot,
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
        is_source_freshness = error_type == "freshness_failure"
        is_phase_gate = error_type == "phase_gate_precondition_failure"
        lines = [
            "# {}".format(
                "Phase Gate Precondition Failure"
                if is_phase_gate
                else "Freshness Failure"
                if is_source_freshness
                else "Main Specs Precondition Failure"
            ),
            "",
            (
                "The delivery-stage milestone lacks authoritative archive/outcome receipts. Stop before propose and refresh every required archived-change receipt."
                if is_phase_gate
                else "The packet is stale. Stop and regenerate the source index and roadmap."
                if is_source_freshness
                else "The live main specs do not match this capability impact. Stop and replan before propose."
            ),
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
            "## Capability operation inputs",
            "",
        ]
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
    lines.extend(["", "## 4. Task source contract", ""])
    lines.extend(_source_contract_markdown(tasks["source_contract"]))
    lines.extend(
        [
            "## Next action",
            "",
            "Invoke `$openspec-propose` using the exact change and capability mapping above.",
            "After generation, run strict OpenSpec validation and compare every artifact with these sources.",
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
