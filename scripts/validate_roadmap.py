#!/usr/bin/env python3
"""Validate a canonical source-to-OpenSpec change roadmap."""

import argparse
import base64
import binascii
import copy
import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from openspec_delta import (
    is_placeholder_purpose,
    normalize_contract_text,
    parse_delta_spec,
    parse_main_spec,
)
from openspec_runtime import (
    OpenSpecExecutionError,
    expected_forward_post_state_sha256,
    replay_forward_workspace,
    semantic_report,
)

KEBAB_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
ROADMAP_SCHEMA_VERSION = "1.2"
OUTLINE_SCHEMA_VERSION = "1.2"
LEGACY_OUTLINE_SCHEMA_VERSION = "1.0"
SKILL_NAME = "source-trans-change-roadmap"
ALLOWED_GATES = {
    "artifacts-complete",
    "implemented",
    "specs-synced",
    "archived",
    "outcome-verified",
}
ALLOWED_DEPENDENCY_TYPES = {
    "behavior-baseline",
    "implementation",
    "delivery",
    "data-migration",
    "decision",
    "test-fixture",
    "phase-gate",
}
ALLOWED_CAPABILITY_EFFECTS = {"introduce", "evolve", "retire"}
ALLOWED_REQUIREMENT_OPS = {"ADDED", "MODIFIED", "REMOVED", "RENAMED"}
FORWARD_TEST_ROLES = {"root", "middle", "high-risk"}
FORWARD_TEST_ARTIFACT_KINDS = {
    "proposal",
    "design",
    "tasks",
    "change-config",
    "workspace-config",
    "delta-spec",
    "main-spec",
}
FORWARD_TEST_SINGLETON_ARTIFACT_KINDS = {
    "proposal",
    "design",
    "tasks",
    "change-config",
    "workspace-config",
}
LEGACY_OUTLINE_EXTENSIONS = {
    "forward-test-evidence",
    "qa-approved-dependency-corrections",
    "qa-approved-source-evidence-corrections",
    "requirement-refinements",
    "skill-provenance",
    "stage-gates",
}
READ_CLASSES = {
    "must-read",
    "related-read",
    "negative-and-deferred-read",
}
COVERAGE_CLASSES = {"required", "related", "deferred", "unassigned"}
RECOMPUTE_CHECKS = {
    "capability-spec-existence",
    "content-sha256",
    "requirement-headings",
}
ARTIFACT_NAMES = {"proposal", "specs", "design", "tasks"}
SEMVER_RE = re.compile(
    r"(?P<major>0|[1-9][0-9]*)\."
    r"(?P<minor>0|[1-9][0-9]*)\."
    r"(?P<patch>0|[1-9][0-9]*)"
    r"(?:-(?P<prerelease>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+(?P<build>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
)


class Reporter:
    def __init__(self) -> None:
        self.issues: List[Dict[str, Any]] = []

    def add(self, level: str, code: str, path: str, message: str) -> None:
        self.issues.append(
            {"level": level, "code": code, "path": path, "message": message}
        )

    def error(self, code: str, path: str, message: str) -> None:
        self.add("error", code, path, message)

    def warning(self, code: str, path: str, message: str) -> None:
        self.add("warning", code, path, message)

    def report(self, strict: bool) -> Dict[str, Any]:
        errors = sum(issue["level"] == "error" for issue in self.issues)
        warnings = sum(issue["level"] == "warning" for issue in self.issues)
        return {
            "valid": errors == 0 and (not strict or warnings == 0),
            "strict": strict,
            "summary": {"errors": errors, "warnings": warnings},
            "issues": self.issues,
        }


def load_json(path: Path) -> Dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("{} must contain a JSON object".format(path))
    return payload


def parse_canonical_semver(value: Any) -> Optional[Tuple[int, int, int]]:
    if not isinstance(value, str):
        return None
    match = SEMVER_RE.fullmatch(value)
    if match is None:
        return None
    prerelease = match.group("prerelease")
    if prerelease is not None and any(
        identifier.isdigit()
        and len(identifier) > 1
        and identifier.startswith("0")
        for identifier in prerelease.split(".")
    ):
        return None
    return (
        int(match.group("major")),
        int(match.group("minor")),
        int(match.group("patch")),
    )


def write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _as_list(value: Any, reporter: Reporter, path: str) -> List[Any]:
    if not isinstance(value, list):
        reporter.error("type", path, "must be an array")
        return []
    return value


def _list_or_empty(value: Any) -> List[Any]:
    """Narrow untrusted JSON arrays without masking the reporting validator."""
    return value if isinstance(value, list) else []


def _require_text(
    obj: Dict[str, Any], key: str, reporter: Reporter, path: str
) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip():
        reporter.error("required-text", "{}.{}".format(path, key), "must be non-empty text")
        return ""
    return value.strip()


def _require_kebab(value: str, reporter: Reporter, path: str) -> None:
    if value and not KEBAB_RE.match(value):
        reporter.error(
            "invalid-id",
            path,
            "must use lowercase kebab-case with single hyphen separators",
        )


def _recursive_strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, nested in value.items():
            yield str(key)
            yield from _recursive_strings(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from _recursive_strings(nested)


def _reject_unknown(
    obj: Dict[str, Any],
    allowed: Set[str],
    reporter: Reporter,
    path: str,
    code: str = "unknown-field",
) -> bool:
    unknown = set(obj) - allowed
    if unknown:
        reporter.error(
            code,
            path,
            "unsupported fields: {}".format(", ".join(sorted(unknown))),
        )
        return False
    return True


def _index_maps(index: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    documents: Dict[str, Any] = {}
    sections: Dict[str, Any] = {}
    for document in index.get("documents", []):
        if not isinstance(document, dict):
            continue
        doc_id = document.get("doc_id")
        if isinstance(doc_id, str):
            documents[doc_id] = document
        for section in document.get("sections", []):
            if isinstance(section, dict) and isinstance(section.get("section_id"), str):
                sections[section["section_id"]] = (document, section)
    return documents, sections


def validate_refs(
    refs: Any,
    expected_use: str,
    reporter: Reporter,
    path: str,
    documents: Dict[str, Any],
    sections: Dict[str, Any],
    used_sections: Set[str],
    require_nonempty: bool = True,
    expected_read_class: Optional[str] = "must-read",
    read_sections: Optional[Dict[str, Set[str]]] = None,
    registry: Optional[List[Dict[str, str]]] = None,
) -> None:
    items = _as_list(refs, reporter, path)
    if require_nonempty and not items:
        reporter.error("missing-source-ref", path, "must contain at least one source reference")
    for index, ref in enumerate(items):
        ref_path = "{}[{}]".format(path, index)
        if not isinstance(ref, dict):
            reporter.error("type", ref_path, "source reference must be an object")
            continue
        valid_ref = True
        unknown_keys = set(ref) - {
            "doc_id",
            "section_id",
            "content_sha256",
            "use_for",
            "read_class",
            "rationale",
        }
        if unknown_keys:
            valid_ref = False
            reporter.error(
                "unknown-source-ref-field",
                ref_path,
                "unsupported fields: {}".format(", ".join(sorted(unknown_keys))),
            )
        doc_id = _require_text(ref, "doc_id", reporter, ref_path)
        section_id = _require_text(ref, "section_id", reporter, ref_path)
        content_sha = _require_text(ref, "content_sha256", reporter, ref_path)
        use_for = _require_text(ref, "use_for", reporter, ref_path)
        read_class = _require_text(ref, "read_class", reporter, ref_path)
        rationale = _require_text(ref, "rationale", reporter, ref_path)
        if not all((doc_id, section_id, content_sha, use_for, read_class, rationale)):
            valid_ref = False
        if read_class and read_class not in READ_CLASSES:
            valid_ref = False
            reporter.error(
                "invalid-read-class",
                "{}.read_class".format(ref_path),
                "must be one of {}".format(", ".join(sorted(READ_CLASSES))),
            )
        elif (
            read_class
            and expected_read_class is not None
            and read_class != expected_read_class
        ):
            valid_ref = False
            reporter.error(
                "wrong-read-class",
                "{}.read_class".format(ref_path),
                "expected '{}' for this source bucket".format(expected_read_class),
            )
        if use_for and use_for != expected_use:
            valid_ref = False
            reporter.error(
                "wrong-source-use",
                "{}.use_for".format(ref_path),
                "expected '{}' for this source group".format(expected_use),
            )
        document = documents.get(doc_id)
        if not document:
            valid_ref = False
            reporter.error("unknown-document", "{}.doc_id".format(ref_path), doc_id)
        section_entry = sections.get(section_id)
        if not section_entry:
            valid_ref = False
            reporter.error("unknown-section", "{}.section_id".format(ref_path), section_id)
            continue
        indexed_document, indexed_section = section_entry
        if doc_id and indexed_document.get("doc_id") != doc_id:
            valid_ref = False
            reporter.error(
                "section-document-mismatch",
                ref_path,
                "section belongs to {}, not {}".format(
                    indexed_document.get("doc_id"), doc_id
                ),
            )
        if content_sha and indexed_section.get("content_sha256") != content_sha:
            valid_ref = False
            reporter.error(
                "section-digest-mismatch",
                "{}.content_sha256".format(ref_path),
                "does not match source-index",
            )
        if valid_ref:
            used_sections.add(section_id)
            if read_sections is not None:
                read_sections.setdefault(read_class, set()).add(section_id)
            if registry is not None:
                registry.append(
                    {
                        "section_id": section_id,
                        "read_class": read_class,
                        "use_for": use_for,
                        "owner_path": ref_path,
                    }
                )


def validate_source_contract(
    contract: Any,
    expected_use: str,
    reporter: Reporter,
    path: str,
    documents: Dict[str, Any],
    sections: Dict[str, Any],
    used_sections: Set[str],
    read_sections: Dict[str, Set[str]],
    registry: Optional[List[Dict[str, str]]] = None,
) -> None:
    if not isinstance(contract, dict):
        reporter.error("type", path, "must be an object")
        contract = {}
    unknown_keys = set(contract) - {
        "must_read",
        "related_read",
        "negative_and_deferred_read",
        "resolution_notes",
    }
    if unknown_keys:
        reporter.error(
            "unknown-source-contract-field",
            path,
            "unsupported fields: {}".format(", ".join(sorted(unknown_keys))),
        )
    for key, read_class, required in (
        ("must_read", "must-read", True),
        ("related_read", "related-read", False),
        (
            "negative_and_deferred_read",
            "negative-and-deferred-read",
            False,
        ),
    ):
        validate_refs(
            contract.get(key),
            expected_use,
            reporter,
            "{}.{}".format(path, key),
            documents,
            sections,
            used_sections,
            require_nonempty=required,
            expected_read_class=read_class,
            read_sections=read_sections,
            registry=registry,
        )
    notes = _as_list(
        contract.get("resolution_notes"),
        reporter,
        "{}.resolution_notes".format(path),
    )
    if not notes or not all(isinstance(item, str) and item.strip() for item in notes):
        reporter.error(
            "missing-resolution-notes",
            "{}.resolution_notes".format(path),
            "must contain at least one non-empty resolution note",
        )


def _find_cycles(graph: Dict[str, List[str]]) -> List[List[str]]:
    cycles: List[List[str]] = []
    visiting: Set[str] = set()
    visited: Set[str] = set()
    stack: List[str] = []

    def visit(node: str) -> None:
        if node in visited:
            return
        if node in visiting:
            try:
                start = stack.index(node)
            except ValueError:
                start = 0
            cycles.append(stack[start:] + [node])
            return
        visiting.add(node)
        stack.append(node)
        for dependency in graph.get(node, []):
            if dependency in graph:
                visit(dependency)
        stack.pop()
        visiting.remove(node)
        visited.add(node)

    for name in graph:
        visit(name)
    return cycles


def _reachable(graph: Dict[str, List[str]], start: str, target: str) -> bool:
    pending = list(graph.get(start, []))
    seen: Set[str] = set()
    while pending:
        current = pending.pop()
        if current == target:
            return True
        if current in seen:
            continue
        seen.add(current)
        pending.extend(graph.get(current, []))
    return False


def _canonical_digest(value: Any) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _content_sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def compute_skill_tree_sha256(skill_root: Optional[Path] = None) -> str:
    """Hash the deterministic runtime skill tree, excluding VCS/cache state."""
    root = (
        skill_root.resolve()
        if skill_root is not None
        else Path(__file__).resolve().parent.parent
    )
    files: List[Path] = []
    skill_file = root / "SKILL.md"
    if skill_file.is_file():
        files.append(skill_file)
    for directory_name in (
        "agents",
        "assets",
        "references",
        "scripts",
    ):
        directory = root / directory_name
        if not directory.is_dir():
            continue
        files.extend(
            path
            for path in directory.rglob("*")
            if path.is_file()
            and "__pycache__" not in path.parts
            and path.suffix not in {".pyc", ".pyo"}
        )
    digest = hashlib.sha256()
    for path in sorted(files, key=lambda item: item.relative_to(root).as_posix()):
        relative = path.relative_to(root).as_posix()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
        digest.update(b"\n")
    return digest.hexdigest()


def current_skill_nested_commit(
    skill_root: Optional[Path] = None,
) -> Optional[str]:
    root = (
        skill_root.resolve()
        if skill_root is not None
        else Path(__file__).resolve().parent.parent
    )
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    commit = result.stdout.strip()
    return commit if re.fullmatch(r"[0-9a-f]{40}", commit) else None


def requirement_summary_digest(
    change_name: str, capability_id: str, summary: Dict[str, Any]
) -> str:
    return _canonical_digest(
        {
            "change": change_name,
            "capability": capability_id,
            "op": summary.get("op"),
            "summary": summary.get("summary"),
        }
    )


def legacy_outline_slot_digest(
    outline_sha256: str,
    change_name: str,
    capability_id: str,
    op_index: int,
    op_name: str,
) -> str:
    return _canonical_digest(
        {
            "outline_sha256": outline_sha256,
            "change": change_name,
            "capability": capability_id,
            "op_index": op_index,
            "op": op_name,
        }
    )


def requirement_operation_digest(
    change_name: str, capability_id: str, operation: Dict[str, Any]
) -> str:
    return _canonical_digest(
        {
            "change": change_name,
            "capability": capability_id,
            "operation": operation,
        }
    )


def requirement_seed_digest(
    change_name: str, capability_id: str, seed: Dict[str, Any]
) -> str:
    return _canonical_digest(
        {
            "change": change_name,
            "capability": capability_id,
            "seed": seed,
        }
    )


def validate_stage_gates(
    stage_order: List[str],
    stage_gates: Any,
    changes: Dict[str, Dict[str, Any]],
    graph: Dict[str, List[str]],
    contracts: Dict[str, Dict[str, Tuple[str, str]]],
    reporter: Reporter,
    path: str = "stage_gates",
) -> Set[Tuple[str, str]]:
    """Validate explicit cross-stage outcome gates and their direct edges."""
    stage_positions = {
        stage: index for index, stage in enumerate(stage_order)
    }
    entries = _as_list(stage_gates, reporter, path)
    gates_by_id: Dict[str, Dict[str, Any]] = {}
    gates_by_target: Dict[str, List[Dict[str, Any]]] = {}
    for index, entry in enumerate(entries):
        entry_path = "{}[{}]".format(path, index)
        if not isinstance(entry, dict):
            reporter.error("type", entry_path, "must be an object")
            continue
        _reject_unknown(
            entry,
            {
                "id",
                "from_stage",
                "to_stage",
                "after_change",
                "milestone",
                "requirements",
                "dependency_type",
                "gate",
                "rationale",
                "required_evidence",
            },
            reporter,
            entry_path,
        )
        gate_id = _require_text(entry, "id", reporter, entry_path)
        _require_kebab(gate_id, reporter, "{}.id".format(entry_path))
        from_stage = _require_text(
            entry, "from_stage", reporter, entry_path
        )
        to_stage = _require_text(entry, "to_stage", reporter, entry_path)
        after_change = _require_text(
            entry, "after_change", reporter, entry_path
        )
        milestone = _require_text(
            entry, "milestone", reporter, entry_path
        )
        _require_kebab(
            milestone, reporter, "{}.milestone".format(entry_path)
        )
        requirements = _as_list(
            entry.get("requirements"),
            reporter,
            "{}.requirements".format(entry_path),
        )
        requirement_changes: Set[str] = set()
        for requirement_index, requirement in enumerate(requirements):
            requirement_path = "{}.requirements[{}]".format(
                entry_path, requirement_index
            )
            if not isinstance(requirement, dict):
                reporter.error(
                    "type", requirement_path, "must be an object"
                )
                continue
            _reject_unknown(
                requirement,
                {"change", "gate"},
                reporter,
                requirement_path,
            )
            required_change = _require_text(
                requirement, "change", reporter, requirement_path
            )
            required_gate = _require_text(
                requirement, "gate", reporter, requirement_path
            )
            if required_change in requirement_changes:
                reporter.error(
                    "duplicate-stage-gate-requirement",
                    "{}.change".format(requirement_path),
                    required_change,
                )
            requirement_changes.add(required_change)
            if required_gate != "archived":
                reporter.error(
                    "stage-gate-requirement-gate",
                    "{}.gate".format(requirement_path),
                    "must be archived so the resolver can query authoritative OpenSpec state",
                )
            required_change_payload = changes.get(required_change)
            if required_change_payload is None:
                reporter.error(
                    "unknown-stage-gate-requirement",
                    "{}.change".format(requirement_path),
                    required_change,
                )
            elif required_change_payload.get("stage") != from_stage:
                reporter.error(
                    "stage-gate-requirement-stage",
                    "{}.change".format(requirement_path),
                    "required change must belong to from_stage",
                )
        if not requirements:
            reporter.error(
                "missing-stage-gate-requirements",
                "{}.requirements".format(entry_path),
                "must enumerate every change in from_stage",
            )
        dependency_type = _require_text(
            entry, "dependency_type", reporter, entry_path
        )
        gate = _require_text(entry, "gate", reporter, entry_path)
        _require_text(entry, "rationale", reporter, entry_path)
        required_evidence = _as_list(
            entry.get("required_evidence"),
            reporter,
            "{}.required_evidence".format(entry_path),
        )
        if (
            not required_evidence
            or not all(
                isinstance(item, str) and KEBAB_RE.fullmatch(item)
                for item in required_evidence
            )
            or len(required_evidence) != len(set(required_evidence))
        ):
            reporter.error(
                "stage-gate-required-evidence",
                "{}.required_evidence".format(entry_path),
                "must contain unique kebab-case evidence kinds",
            )
        elif set(required_evidence) & {
            "strict-validation",
            "implemented",
            "specs-synced",
            "archived",
        }:
            reporter.error(
                "stage-gate-authoritative-evidence-reserved",
                "{}.required_evidence".format(entry_path),
                "authoritative completion checks are recomputed by the resolver; required_evidence may contain only supplemental outcome checks",
            )
        if gate_id in gates_by_id:
            reporter.error(
                "duplicate-stage-gate", "{}.id".format(entry_path), gate_id
            )
        gates_by_id[gate_id] = entry
        gates_by_target.setdefault(to_stage, []).append(entry)
        if from_stage not in stage_positions:
            reporter.error(
                "unknown-stage",
                "{}.from_stage".format(entry_path),
                "must appear in stage_order",
            )
        if to_stage not in stage_positions:
            reporter.error(
                "unknown-stage",
                "{}.to_stage".format(entry_path),
                "must appear in stage_order",
            )
        if (
            from_stage in stage_positions
            and to_stage in stage_positions
            and stage_positions[from_stage] >= stage_positions[to_stage]
        ):
            reporter.error(
                "invalid-stage-gate-order",
                entry_path,
                "from_stage must occur before to_stage",
            )
        after = changes.get(after_change)
        if after is None:
            reporter.error(
                "unknown-stage-gate-change",
                "{}.after_change".format(entry_path),
                after_change,
            )
        elif after.get("stage") != from_stage:
            reporter.error(
                "stage-gate-change-stage",
                "{}.after_change".format(entry_path),
                "after_change must belong to from_stage",
            )
        if dependency_type != "phase-gate":
            reporter.error(
                "stage-gate-dependency-type",
                "{}.dependency_type".format(entry_path),
                "must be phase-gate",
            )
        if gate != "outcome-verified":
            reporter.error(
                "stage-gate-outcome",
                "{}.gate".format(entry_path),
                "must be outcome-verified",
            )
        if after_change and after_change not in requirement_changes:
            reporter.error(
                "stage-gate-anchor-not-required",
                "{}.after_change".format(entry_path),
                "after_change must also appear in requirements",
            )

    changes_by_stage: Dict[str, Set[str]] = {
        stage: {
            name
            for name, change in changes.items()
            if change.get("stage") == stage
        }
        for stage in stage_order
    }
    populated = [
        stage for stage in stage_order if changes_by_stage.get(stage)
    ]
    for gate_id, entry in gates_by_id.items():
        from_stage = entry.get("from_stage")
        required_changes = {
            requirement.get("change")
            for requirement in entry.get("requirements", [])
            if isinstance(requirement, dict)
            and isinstance(requirement.get("change"), str)
        }
        if (
            from_stage in changes_by_stage
            and required_changes != changes_by_stage[from_stage]
        ):
            reporter.error(
                "stage-gate-requirement-closure",
                "{}.requirements".format(path),
                "gate '{}' requirements must equal all changes in from_stage '{}'".format(
                    gate_id, from_stage
                ),
            )
    for populated_index, target_stage in enumerate(populated[1:], start=1):
        target_gates = gates_by_target.get(target_stage, [])
        if len(target_gates) != 1:
            reporter.error(
                "stage-gate-count",
                path,
                "populated stage '{}' requires exactly one gate".format(
                    target_stage
                ),
            )
            continue
        expected_from = populated[populated_index - 1]
        if target_gates[0].get("from_stage") != expected_from:
            reporter.error(
                "stage-gate-predecessor",
                "{}.from_stage".format(path),
                "stage '{}' must be gated by preceding populated stage '{}'".format(
                    target_stage, expected_from
                ),
            )
    for target_stage, target_gates in gates_by_target.items():
        if target_stage in stage_positions and not changes_by_stage.get(
            target_stage
        ):
            reporter.error(
                "stage-gate-empty-target",
                path,
                "stage '{}' has no changes to gate".format(target_stage),
            )
        if len(target_gates) > 1:
            reporter.error(
                "duplicate-stage-target-gate",
                path,
                "stage '{}' has multiple gates".format(target_stage),
            )

    valid_phase_edges: Set[Tuple[str, str]] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        target_stage = entry.get("to_stage")
        after_change = entry.get("after_change")
        if (
            target_stage not in stage_positions
            or after_change not in changes
        ):
            continue
        target_names = changes_by_stage.get(target_stage, set())
        roots = {
            name
            for name in target_names
            if not any(
                other != name and _reachable(graph, name, other)
                for other in target_names
            )
        }
        for root in roots:
            valid_phase_edges.add((root, after_change))
            if contracts.get(root, {}).get(after_change) != (
                "phase-gate",
                "outcome-verified",
            ):
                reporter.error(
                    "missing-stage-gate-edge",
                    "changes.{}.depends_on".format(root),
                    "target-stage root must directly depend on {} via phase-gate/outcome-verified".format(
                        after_change
                    ),
                )
        target_position = stage_positions[target_stage]
        for name, change in changes.items():
            change_stage = change.get("stage")
            if (
                change_stage in stage_positions
                and stage_positions[change_stage] >= target_position
                and not _reachable(graph, name, after_change)
            ):
                reporter.error(
                    "stage-gate-closure",
                    "changes.{}.depends_on".format(name),
                    "change must reach stage gate '{}' after_change '{}'".format(
                        entry.get("id"), after_change
                    ),
                )

    for name, dependency_contracts in contracts.items():
        for dependency, contract in dependency_contracts.items():
            if contract[0] == "phase-gate" and (
                name,
                dependency,
            ) not in valid_phase_edges:
                reporter.error(
                    "unexpected-stage-gate-edge",
                    "changes.{}.depends_on".format(name),
                    "phase-gate edge does not match a declared target-stage root",
                )
    return valid_phase_edges


def validate_skill_provenance(
    provenance: Any, reporter: Reporter, path: str = "skill_provenance"
) -> None:
    if not isinstance(provenance, dict):
        reporter.error("type", path, "must be an object")
        return
    _reject_unknown(
        provenance,
        {
            "name",
            "nested_repo_commit",
            "skill_tree_sha256",
            "schema_version",
        },
        reporter,
        path,
    )
    if provenance.get("name") != SKILL_NAME:
        reporter.error(
            "skill-provenance-name",
            "{}.name".format(path),
            "must be '{}'".format(SKILL_NAME),
        )
    commit = provenance.get("nested_repo_commit")
    if not isinstance(commit, str) or not re.fullmatch(
        r"[0-9a-f]{40}", commit
    ):
        reporter.error(
            "skill-provenance-commit",
            "{}.nested_repo_commit".format(path),
            "must be the full lowercase 40-character nested-repository commit",
        )
    else:
        actual_commit = current_skill_nested_commit()
        if actual_commit is None:
            reporter.error(
                "skill-provenance-commit-unavailable",
                "{}.nested_repo_commit".format(path),
                "cannot resolve the executing nested-repository commit",
            )
        elif commit != actual_commit:
            reporter.error(
                "skill-provenance-commit-mismatch",
                "{}.nested_repo_commit".format(path),
                "does not match the executing skill checkout",
            )
    tree_digest = provenance.get("skill_tree_sha256")
    if not isinstance(tree_digest, str) or not re.fullmatch(
        r"[0-9a-f]{64}", tree_digest
    ):
        reporter.error(
            "skill-provenance-tree-format",
            "{}.skill_tree_sha256".format(path),
            "must be a lowercase SHA-256",
        )
    else:
        actual_tree_digest = compute_skill_tree_sha256()
        if tree_digest != actual_tree_digest:
            reporter.error(
                "skill-provenance-tree-mismatch",
                "{}.skill_tree_sha256".format(path),
                "does not match the executing skill tree",
            )
    if provenance.get("schema_version") != ROADMAP_SCHEMA_VERSION:
        reporter.error(
            "skill-provenance-schema",
            "{}.schema_version".format(path),
            "must match roadmap schema '{}'".format(ROADMAP_SCHEMA_VERSION),
        )


def validate_source_index(
    source_index: Dict[str, Any], reporter: Reporter
) -> None:
    """Validate the integrity and replay semantics shared by all roadmap kinds."""
    _reject_unknown(
        source_index,
        {
            "schema_version",
            "kind",
            "project_root",
            "allow_outside_root",
            "source_inputs",
            "source_set_digest",
            "documents",
            "aliases",
            "warnings",
            "index_digest",
        },
        reporter,
        "source-index",
    )
    if source_index.get("schema_version") != "1.1":
        reporter.error(
            "source-index-schema-version",
            "source-index.schema_version",
            "expected '1.1'",
        )
    if source_index.get("kind") != "source-index":
        reporter.error(
            "source-index-kind",
            "source-index.kind",
            "expected 'source-index'",
        )
    stable_index = {
        key: value
        for key, value in source_index.items()
        if key not in {"project_root", "index_digest"}
    }
    if source_index.get("index_digest") != _canonical_digest(stable_index):
        reporter.error(
            "source-index-digest",
            "source-index.index_digest",
            "does not match the canonical source-index payload",
        )
    allow_outside_root = source_index.get("allow_outside_root")
    if not isinstance(allow_outside_root, bool):
        reporter.error(
            "source-index-outside-root-policy",
            "source-index.allow_outside_root",
            "must be a boolean",
        )
    source_inputs = source_index.get("source_inputs")
    if not isinstance(source_inputs, list) or not source_inputs:
        reporter.error(
            "source-input-descriptors-missing",
            "source-index.source_inputs",
            "must preserve at least one original discovery input",
        )
        return
    for descriptor_index, descriptor in enumerate(source_inputs):
        descriptor_path = "source-index.source_inputs[{}]".format(
            descriptor_index
        )
        if not isinstance(descriptor, dict):
            reporter.error("type", descriptor_path, "must be an object")
            continue
        kind = descriptor.get("kind")
        allowed_descriptor_fields = (
            {"kind", "path", "pattern", "portable"}
            if kind == "directory"
            else {"kind", "path", "portable"}
            if kind == "file"
            else {"kind", "pattern", "portable"}
            if kind == "glob"
            else {"kind"}
        )
        _reject_unknown(
            descriptor,
            allowed_descriptor_fields,
            reporter,
            descriptor_path,
        )
        if kind not in {"directory", "file", "glob"}:
            reporter.error(
                "source-input-kind",
                "{}.kind".format(descriptor_path),
                "must be directory, file, or glob",
            )
            continue
        expected_portable = kind == "glob" or (
            isinstance(descriptor.get("path"), str)
            and not Path(descriptor["path"]).is_absolute()
        )
        if descriptor.get("portable") is not expected_portable:
            reporter.error(
                "source-input-portability",
                "{}.portable".format(descriptor_path),
                "does not match the descriptor path/pattern",
            )
        if kind in {"directory", "file"}:
            stored_path = descriptor.get("path")
            if not isinstance(stored_path, str) or not stored_path:
                reporter.error(
                    "source-input-path",
                    "{}.path".format(descriptor_path),
                    "must be non-empty text",
                )
            elif (
                Path(stored_path).is_absolute()
                and allow_outside_root is not True
            ) or (
                not Path(stored_path).is_absolute()
                and ".." in Path(stored_path).parts
            ):
                reporter.error(
                    "unsafe-source-input-path",
                    "{}.path".format(descriptor_path),
                    "absolute paths need opt-in and relative paths cannot contain '..'",
                )
            if (
                kind == "directory"
                and descriptor.get("pattern") != "**/*.md"
            ):
                reporter.error(
                    "source-input-pattern",
                    "{}.pattern".format(descriptor_path),
                    "directory descriptors must use **/*.md",
                )
        else:
            pattern = descriptor.get("pattern")
            if (
                not isinstance(pattern, str)
                or not pattern
                or Path(pattern).is_absolute()
                or ".." in Path(pattern).parts
            ):
                reporter.error(
                    "unsafe-source-input-pattern",
                    "{}.pattern".format(descriptor_path),
                    "must be a non-empty project-relative pattern without '..'",
                )


def requirement_operation_conflicts(
    operations: Any,
) -> List[Dict[str, Any]]:
    """Return conflicting requirement identity claims across distinct operations."""
    if not isinstance(operations, list):
        return []
    claims: Dict[str, Dict[str, Any]] = {}
    failures: List[Dict[str, Any]] = []
    for operation_index, operation in enumerate(operations):
        if not isinstance(operation, dict):
            continue
        op_name = operation.get("op")
        local_claims: Dict[str, Set[str]] = {}
        def identity(field: str) -> Any:
            value = operation.get(field)
            if isinstance(value, str) and value:
                canonical = value.strip()
                if canonical != value:
                    failures.append(
                        {
                            "code": "requirement-identity-whitespace",
                            "operation_index": operation_index,
                            "identity": canonical,
                            "field": field,
                            "message": (
                                "{} must not contain leading or trailing "
                                "whitespace"
                            ).format(field),
                        }
                    )
                return canonical
            return value

        if op_name == "ADDED":
            target = identity("requirement")
            if isinstance(target, str) and target:
                local_claims.setdefault(target, set()).add("target")
        elif op_name == "MODIFIED":
            canonical_identity = identity("requirement")
            if isinstance(canonical_identity, str) and canonical_identity:
                local_claims.setdefault(canonical_identity, set()).update(
                    {"base", "target"}
                )
        elif op_name == "REMOVED":
            base = identity("requirement")
            if isinstance(base, str) and base:
                local_claims.setdefault(base, set()).add("base")
        elif op_name == "RENAMED":
            base = identity("from")
            target = identity("to")
            if (
                isinstance(base, str)
                and base
                and isinstance(target, str)
                and target
                and base == target
            ):
                failures.append(
                    {
                        "code": "requirement-rename-noop",
                        "operation_index": operation_index,
                        "identity": base,
                        "message": "RENAMED.from and RENAMED.to must be different",
                    }
                )
            if isinstance(base, str) and base:
                local_claims.setdefault(base, set()).add("base")
            if isinstance(target, str) and target:
                local_claims.setdefault(target, set()).add("target")
        for identity, roles in local_claims.items():
            previous = claims.get(identity)
            if previous is not None:
                chain_pair = {
                    previous.get("op"),
                    op_name,
                } == {"RENAMED", "MODIFIED"}
                rename_operation = (
                    previous.get("operation")
                    if previous.get("op") == "RENAMED"
                    else operation
                )
                modified_operation = (
                    previous.get("operation")
                    if previous.get("op") == "MODIFIED"
                    else operation
                )
                matching_chain_identity = (
                    chain_pair
                    and rename_operation.get("to") == identity
                    and modified_operation.get("requirement") == identity
                )
                legal_ordered_chain = (
                    matching_chain_identity
                    and previous.get("op") == "RENAMED"
                    and op_name == "MODIFIED"
                    and previous.get("operation_index") + 1
                    == operation_index
                    and not previous.get("chain_consumed")
                )
                if legal_ordered_chain:
                    previous["chain_consumed"] = True
                    continue
                if matching_chain_identity:
                    failures.append(
                        {
                            "code": "requirement-rename-modify-order",
                            "operation_index": operation_index,
                            "other_operation_index": previous[
                                "operation_index"
                            ],
                            "identity": identity,
                            "message": (
                                "RENAMED(old→new) may share 'new' only with "
                                "the immediately following MODIFIED(new); "
                                "reverse or separated declaration order is invalid"
                            ),
                        }
                    )
                    continue
                failures.append(
                    {
                        "code": "requirement-operation-identity-collision",
                        "operation_index": operation_index,
                        "other_operation_index": previous[
                            "operation_index"
                        ],
                        "identity": identity,
                        "message": (
                            "requirement identity '{}' is already claimed by "
                            "operation {} as {}; operation {} also claims it as {}"
                        ).format(
                            identity,
                            previous["operation_index"],
                            "/".join(sorted(previous["roles"])),
                            operation_index,
                            "/".join(sorted(roles)),
                        ),
                    }
                )
                continue
            claims[identity] = {
                "operation_index": operation_index,
                "roles": roles,
                "op": op_name,
                "operation": operation,
                "chain_consumed": False,
            }
    return failures


def validate_requirement_summaries(
    summaries: Any,
    change_name: str,
    capability_id: str,
    reporter: Reporter,
    path: str,
    require_nonempty: bool = True,
) -> Dict[str, Dict[str, Any]]:
    """Validate domain-bound compact requirement summaries."""
    by_digest: Dict[str, Dict[str, Any]] = {}
    for index, summary in enumerate(_as_list(summaries, reporter, path)):
        summary_path = "{}[{}]".format(path, index)
        if not isinstance(summary, dict):
            reporter.error("type", summary_path, "must be an object")
            continue
        _reject_unknown(
            summary,
            {"op", "summary", "summary_sha256"},
            reporter,
            summary_path,
        )
        op_name = _require_text(summary, "op", reporter, summary_path)
        _require_text(summary, "summary", reporter, summary_path)
        if op_name not in ALLOWED_REQUIREMENT_OPS:
            reporter.error(
                "invalid-requirement-op",
                "{}.op".format(summary_path),
                str(op_name),
            )
        expected_digest = requirement_summary_digest(
            change_name, capability_id, summary
        )
        supplied_digest = summary.get("summary_sha256")
        if supplied_digest != expected_digest:
            reporter.error(
                "requirement-summary-digest",
                "{}.summary_sha256".format(summary_path),
                "must content-address change, capability, op, and summary",
            )
        if isinstance(supplied_digest, str):
            if supplied_digest in by_digest:
                reporter.error(
                    "duplicate-requirement-summary",
                    "{}.summary_sha256".format(summary_path),
                    supplied_digest,
                )
            by_digest[supplied_digest] = summary
    if require_nonempty and not by_digest:
        reporter.error(
            "missing-requirement-summaries",
            path,
            "must contain at least one content-addressed summary",
        )
    return by_digest


def validate_requirement_refinements(
    refinements: Any,
    operations: List[Any],
    summaries_by_digest: Dict[str, Dict[str, Any]],
    change_name: str,
    capability_id: str,
    reporter: Reporter,
    path: str,
) -> Dict[str, Dict[str, Any]]:
    """Validate exact summary-to-operation mappings; seed hashes are checked later."""
    operation_by_digest = {
        requirement_operation_digest(change_name, capability_id, operation): operation
        for operation in operations
        if isinstance(operation, dict)
    }
    mapped_operations: Set[str] = set()
    used_summaries: Set[str] = set()
    by_operation: Dict[str, Dict[str, Any]] = {}
    source_counts: Counter = Counter()
    for index, refinement in enumerate(_as_list(refinements, reporter, path)):
        refinement_path = "{}[{}]".format(path, index)
        if not isinstance(refinement, dict):
            reporter.error("type", refinement_path, "must be an object")
            continue
        _reject_unknown(
            refinement,
            {
                "outline_sha256",
                "summary_sha256",
                "operation_sha256",
                "seed_sha256",
                "kind",
                "rationale",
                "source_refs",
                "qa_disposition",
            },
            reporter,
            refinement_path,
        )
        outline_digest = _require_text(
            refinement, "outline_sha256", reporter, refinement_path
        )
        if not re.fullmatch(r"[0-9a-f]{64}", outline_digest or ""):
            reporter.error(
                "refinement-outline-digest-format",
                "{}.outline_sha256".format(refinement_path),
                "must be a lowercase SHA-256",
            )
        summary_digest = _require_text(
            refinement, "summary_sha256", reporter, refinement_path
        )
        operation_digest = _require_text(
            refinement, "operation_sha256", reporter, refinement_path
        )
        if not re.fullmatch(r"[0-9a-f]{64}", summary_digest or ""):
            reporter.error(
                "refinement-summary-digest-format",
                "{}.summary_sha256".format(refinement_path),
                "must be a lowercase SHA-256",
            )
        if not re.fullmatch(r"[0-9a-f]{64}", operation_digest or ""):
            reporter.error(
                "refinement-operation-digest-format",
                "{}.operation_sha256".format(refinement_path),
                "must be a lowercase SHA-256",
            )
        refinement_kind = _require_text(
            refinement, "kind", reporter, refinement_path
        )
        if refinement_kind not in {"exact", "split", "source-correction"}:
            reporter.error(
                "refinement-kind",
                "{}.kind".format(refinement_path),
                "must be exact, split, or source-correction",
            )
        _require_text(refinement, "rationale", reporter, refinement_path)
        source_refs = _as_list(
            refinement.get("source_refs"),
            reporter,
            "{}.source_refs".format(refinement_path),
        )
        qa_disposition = refinement.get("qa_disposition")
        if refinement_kind == "source-correction":
            if not source_refs:
                reporter.error(
                    "source-correction-evidence",
                    "{}.source_refs".format(refinement_path),
                    "source-correction requires direct Must Read evidence",
                )
            if not isinstance(qa_disposition, str) or not qa_disposition.strip():
                reporter.error(
                    "source-correction-disposition",
                    "{}.qa_disposition".format(refinement_path),
                    "source-correction requires a QA disposition",
                )
        elif source_refs or qa_disposition is not None:
            reporter.error(
                "unexpected-refinement-correction-fields",
                refinement_path,
                "exact/split mappings require empty source_refs and null qa_disposition",
            )
        summary = summaries_by_digest.get(summary_digest)
        if summaries_by_digest and summary is None:
            reporter.error(
                "unknown-refinement-summary",
                "{}.summary_sha256".format(refinement_path),
                "summary must belong to this change and capability",
            )
        operation = operation_by_digest.get(operation_digest)
        if operation is None:
            reporter.error(
                "unknown-refinement-operation",
                "{}.operation_sha256".format(refinement_path),
                "operation must belong to this change and capability",
            )
        if (
            summary is not None
            and operation is not None
            and summary.get("op") != operation.get("op")
        ):
            reporter.error(
                "refinement-op-type-mismatch",
                refinement_path,
                "summary and full operation must use the same op type",
            )
        if operation_digest in mapped_operations:
            reporter.error(
                "duplicate-operation-refinement",
                "{}.operation_sha256".format(refinement_path),
                "each full operation must map exactly once",
            )
        mapped_operations.add(operation_digest)
        used_summaries.add(summary_digest)
        source_counts[summary_digest] += 1
        by_operation[operation_digest] = refinement
        seed_digest = refinement.get("seed_sha256")
        if operation is not None and operation.get("op") == "REMOVED":
            if seed_digest is not None:
                reporter.error(
                    "removed-refinement-seed",
                    "{}.seed_sha256".format(refinement_path),
                    "REMOVED refinements must use null",
                )
        elif not isinstance(seed_digest, str) or not re.fullmatch(
            r"[0-9a-f]{64}", seed_digest
        ):
            reporter.error(
                "refinement-seed-digest-format",
                "{}.seed_sha256".format(refinement_path),
                "non-removal refinements require a lowercase SHA-256",
            )

    missing_operations = set(operation_by_digest) - mapped_operations
    if missing_operations:
        reporter.error(
            "missing-operation-refinement",
            path,
            "every full operation must have exactly one refinement mapping",
        )
    unused_summaries = set(summaries_by_digest) - used_summaries
    if unused_summaries:
        reporter.error(
            "unused-requirement-summary",
            path,
            "every compact summary must refine to at least one full operation",
        )
    for operation_digest, refinement in by_operation.items():
        source_count = source_counts[refinement.get("summary_sha256")]
        if refinement.get("kind") == "exact" and source_count != 1:
            reporter.error(
                "exact-refinement-cardinality",
                path,
                "exact mappings require one full operation for their source",
            )
        if refinement.get("kind") == "split" and source_count < 2:
            reporter.error(
                "split-refinement-cardinality",
                path,
                "split mappings require at least two full operations for their source",
            )
    return by_operation


def operation_target(operation: Dict[str, Any]) -> Optional[str]:
    if operation.get("op") in {"ADDED", "MODIFIED"}:
        value = operation.get("requirement")
    elif operation.get("op") == "RENAMED":
        value = operation.get("to")
    else:
        value = None
    return value if isinstance(value, str) and value else None


def _recursive_keys(value: Any) -> Iterable[str]:
    if isinstance(value, dict):
        for key, nested in value.items():
            yield str(key)
            yield from _recursive_keys(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from _recursive_keys(nested)


def validate_outline(
    outline: Dict[str, Any], source_index: Dict[str, Any], strict: bool = False
) -> Dict[str, Any]:
    reporter = Reporter()
    validate_source_index(source_index, reporter)
    _, sections = _index_maps(source_index)
    outline_version = outline.get("schema_version")
    native_outline = outline_version == OUTLINE_SCHEMA_VERSION
    legacy_outline = outline_version == LEGACY_OUTLINE_SCHEMA_VERSION
    allowed_outline_fields = {
        "schema_version",
        "kind",
        "anonymous_id",
        "source_set_digest",
        "openspec",
        "main_specs_mode",
        "capabilities",
        "changes",
        "coverage_summary",
    }
    if native_outline:
        allowed_outline_fields.update({"stage_order", "stage_gates"})
    _reject_unknown(
        outline,
        allowed_outline_fields,
        reporter,
        "$",
    )
    if not (native_outline or legacy_outline):
        reporter.error(
            "schema-version",
            "schema_version",
            "expected '{}' or preserved legacy '{}'".format(
                OUTLINE_SCHEMA_VERSION, LEGACY_OUTLINE_SCHEMA_VERSION
            ),
        )
    if outline.get("kind") != "openspec-roadmap-outline":
        reporter.error("kind", "kind", "expected 'openspec-roadmap-outline'")
    anonymous_id = _require_text(outline, "anonymous_id", reporter, "$")
    if anonymous_id and not re.fullmatch(r"[A-Z][A-Z0-9-]*", anonymous_id):
        reporter.error(
            "anonymous-id",
            "anonymous_id",
            "must be an anonymous uppercase label such as A, B, or C",
        )
    forbidden = {"lens", "author", "worker", "prompt"} & set(
        _recursive_keys(outline)
    )
    if forbidden:
        reporter.error(
            "blindness-leak",
            "$",
            "anonymous outlines cannot contain {}".format(
                ", ".join(sorted(forbidden))
            ),
        )
    source_digest = _require_text(outline, "source_set_digest", reporter, "$")
    if source_digest and source_digest != source_index.get("source_set_digest"):
        reporter.error(
            "source-set-digest",
            "source_set_digest",
            "does not match source-index",
        )
    openspec = outline.get("openspec")
    if not isinstance(openspec, dict):
        reporter.error("type", "openspec", "must be an object")
        openspec = {}
    _reject_unknown(openspec, {"version", "schema"}, reporter, "openspec")
    outline_openspec_version = _require_text(
        openspec, "version", reporter, "openspec"
    )
    outline_openspec_semver = parse_canonical_semver(
        openspec.get("version")
    )
    if (
        outline_openspec_version
        and (
            openspec.get("version") != outline_openspec_version
            or outline_openspec_semver is None
        )
    ):
        reporter.error(
            "openspec-version-semver",
            "openspec.version",
            (
                "must be canonical SemVer without whitespace or a v prefix"
            ),
        )
    _require_text(openspec, "schema", reporter, "openspec")
    if outline.get("main_specs_mode") not in {
        "snapshot",
        "recompute-at-propose",
    }:
        reporter.error(
            "main-specs-mode",
            "main_specs_mode",
            "must be snapshot or recompute-at-propose",
        )
    stage_order: List[str] = []
    if native_outline:
        for stage_index, stage in enumerate(
            _as_list(outline.get("stage_order"), reporter, "stage_order")
        ):
            if not isinstance(stage, str) or not stage.strip():
                reporter.error(
                    "invalid-stage",
                    "stage_order[{}]".format(stage_index),
                    "must be non-empty text",
                )
                continue
            canonical_stage = stage.strip()
            if canonical_stage in stage_order:
                reporter.error(
                    "duplicate-stage",
                    "stage_order[{}]".format(stage_index),
                    canonical_stage,
                )
                continue
            stage_order.append(canonical_stage)
        if not stage_order:
            reporter.error(
                "missing-stage-order",
                "stage_order",
                "must declare at least one ordered stage",
            )
    stage_positions = {
        stage: index for index, stage in enumerate(stage_order)
    }

    capabilities: Dict[str, Dict[str, Any]] = {}
    for index, capability in enumerate(
        _as_list(outline.get("capabilities"), reporter, "capabilities")
    ):
        path = "capabilities[{}]".format(index)
        if not isinstance(capability, dict):
            reporter.error("type", path, "must be an object")
            continue
        _reject_unknown(
            capability,
            {"id", "title", "purpose", "lifecycle", "introduced_by"},
            reporter,
            path,
        )
        capability_id = _require_text(capability, "id", reporter, path)
        _require_kebab(capability_id, reporter, "{}.id".format(path))
        _require_text(capability, "title", reporter, path)
        purpose = _require_text(capability, "purpose", reporter, path)
        if is_placeholder_purpose(purpose):
            reporter.error(
                "placeholder-capability-purpose",
                "{}.purpose".format(path),
                "must be a substantive Purpose, not a placeholder marker",
            )
        lifecycle = capability.get("lifecycle")
        if lifecycle not in {"new", "existing"}:
            reporter.error(
                "capability-lifecycle",
                "{}.lifecycle".format(path),
                "must be new or existing",
            )
        introduced_by = capability.get("introduced_by")
        if lifecycle == "new" and not isinstance(introduced_by, str):
            reporter.error(
                "missing-introducer",
                "{}.introduced_by".format(path),
                "new capability must name its introducing change",
            )
        if lifecycle == "existing" and introduced_by is not None:
            reporter.error(
                "existing-introducer",
                "{}.introduced_by".format(path),
                "existing capability must use null",
            )
        if capability_id in capabilities:
            reporter.error(
                "duplicate-capability", "{}.id".format(path), capability_id
            )
        capabilities[capability_id] = capability

    changes: Dict[str, Dict[str, Any]] = {}
    graph: Dict[str, List[str]] = {}
    contracts: Dict[str, Dict[str, Tuple[str, str]]] = {}
    cap_history: Dict[str, List[Tuple[int, str, str]]] = {}
    role_to_changes: Dict[str, List[str]] = {
        role: [] for role in FORWARD_TEST_ROLES
    }
    seen_orders: Set[int] = set()
    for index, change in enumerate(
        _as_list(outline.get("changes"), reporter, "changes")
    ):
        path = "changes[{}]".format(index)
        if not isinstance(change, dict):
            reporter.error("type", path, "must be an object")
            continue
        allowed_change_fields = {
            "name",
            "order",
            "intent",
            "stage",
            "depends_on",
            "capability_impacts",
            "evidence_sections",
            "sizing_exception",
        }
        if native_outline:
            allowed_change_fields.add("forward_test_roles")
        _reject_unknown(
            change,
            allowed_change_fields,
            reporter,
            path,
        )
        name = _require_text(change, "name", reporter, path)
        _require_kebab(name, reporter, "{}.name".format(path))
        _require_text(change, "intent", reporter, path)
        change_stage = _require_text(change, "stage", reporter, path)
        if (
            native_outline
            and change_stage
            and change_stage not in stage_positions
        ):
            reporter.error(
                "unknown-stage",
                "{}.stage".format(path),
                "must appear in stage_order",
            )
        roles = (
            _as_list(
                change.get("forward_test_roles"),
                reporter,
                "{}.forward_test_roles".format(path),
            )
            if native_outline
            else []
        )
        seen_roles: Set[str] = set()
        for role in roles:
            if role not in FORWARD_TEST_ROLES:
                reporter.error(
                    "invalid-forward-test-role",
                    "{}.forward_test_roles".format(path),
                    str(role),
                )
                continue
            if role in seen_roles:
                reporter.error(
                    "duplicate-forward-test-role",
                    "{}.forward_test_roles".format(path),
                    role,
                )
            seen_roles.add(role)
            role_to_changes[role].append(name)
        order = change.get("order")
        if not isinstance(order, int) or order < 1 or order in seen_orders:
            reporter.error(
                "invalid-order",
                "{}.order".format(path),
                "must be a unique positive integer",
            )
            order = 10 ** 9 + index
        seen_orders.add(order)
        if name in changes:
            reporter.error("duplicate-change", "{}.name".format(path), name)
        changes[name] = change

        dep_names: List[str] = []
        dep_contracts: Dict[str, Tuple[str, str]] = {}
        for dep_index, dependency in enumerate(
            _as_list(
                change.get("depends_on"),
                reporter,
                "{}.depends_on".format(path),
            )
        ):
            dep_path = "{}.depends_on[{}]".format(path, dep_index)
            if not isinstance(dependency, dict):
                reporter.error("type", dep_path, "must be an object")
                continue
            unknown_keys = set(dependency) - {
                "change",
                "type",
                "gate",
                "rationale",
            }
            if unknown_keys:
                reporter.error(
                    "unknown-dependency-field",
                    dep_path,
                    "unsupported fields: {}".format(
                        ", ".join(sorted(unknown_keys))
                    ),
                )
            if any(
                ".openspec.yaml" in text
                for text in _recursive_strings(dependency)
            ):
                reporter.error(
                    "unsupported-openspec-metadata",
                    dep_path,
                    "dependencies belong in the outline/roadmap only",
                )
            dep_name = _require_text(dependency, "change", reporter, dep_path)
            dep_type = _require_text(dependency, "type", reporter, dep_path)
            gate = _require_text(dependency, "gate", reporter, dep_path)
            _require_text(dependency, "rationale", reporter, dep_path)
            if dep_type not in ALLOWED_DEPENDENCY_TYPES:
                reporter.error(
                    "invalid-dependency-type",
                    "{}.type".format(dep_path),
                    str(dep_type),
                )
            if gate not in ALLOWED_GATES:
                reporter.error(
                    "invalid-gate", "{}.gate".format(dep_path), str(gate)
                )
            if (
                dep_type == "behavior-baseline"
                and gate not in {"specs-synced", "archived"}
            ):
                reporter.error(
                    "behavior-baseline-gate",
                    dep_path,
                    "requires specs-synced or archived",
                )
            if (
                dep_type not in {"behavior-baseline", "phase-gate"}
                and gate in {"specs-synced", "archived"}
            ):
                reporter.error(
                    "ordinary-gate-scope",
                    dep_path,
                    (
                        "specs-synced/archived are reserved for "
                        "behavior-baseline authority; use "
                        "artifacts-complete for propose-time artifact "
                        "dependencies or implemented for apply-time work"
                    ),
                )
            if dep_type == "phase-gate" and gate != "outcome-verified":
                reporter.error(
                    "phase-gate-outcome",
                    dep_path,
                    "phase-gate requires outcome-verified",
                )
            if gate == "outcome-verified" and dep_type != "phase-gate":
                reporter.error(
                    "outcome-gate-type",
                    dep_path,
                    "outcome-verified is reserved for phase-gate",
                )
            if dep_name in dep_contracts:
                reporter.error("duplicate-dependency", dep_path, dep_name)
            dep_names.append(dep_name)
            dep_contracts[dep_name] = (dep_type, gate)
        graph[name] = dep_names
        contracts[name] = dep_contracts

        impacts = _as_list(
            change.get("capability_impacts"),
            reporter,
            "{}.capability_impacts".format(path),
        )
        if not impacts:
            reporter.error(
                "no-delta-change",
                "{}.capability_impacts".format(path),
                "outline changes need at least one capability impact",
            )
        if len(impacts) > 5:
            reporter.error(
                "oversized-change",
                "{}.capability_impacts".format(path),
                "a change may touch at most five capabilities",
            )
        if len(impacts) > 3:
            exception = change.get("sizing_exception")
            if not isinstance(exception, dict):
                reporter.warning(
                    "sizing-exception-required",
                    "{}.sizing_exception".format(path),
                    "four or five capabilities require an exception",
                )
            else:
                _reject_unknown(
                    exception,
                    {"rationale", "validation_strategy"},
                    reporter,
                    "{}.sizing_exception".format(path),
                )
                _require_text(exception, "rationale", reporter, path)
                strategy = _as_list(
                    exception.get("validation_strategy"),
                    reporter,
                    "{}.sizing_exception.validation_strategy".format(path),
                )
                if not strategy:
                    reporter.error(
                        "invalid-sizing-validation",
                        "{}.sizing_exception.validation_strategy".format(path),
                        "must not be empty",
                    )
        seen_caps: Set[str] = set()
        for impact_index, impact in enumerate(impacts):
            impact_path = "{}.capability_impacts[{}]".format(
                path, impact_index
            )
            if not isinstance(impact, dict):
                reporter.error("type", impact_path, "must be an object")
                continue
            _reject_unknown(
                impact,
                {
                    "capability",
                    "capability_effect",
                    (
                        "requirement_summaries"
                        if native_outline
                        else "requirement_ops"
                    ),
                },
                reporter,
                impact_path,
            )
            capability_id = _require_text(
                impact, "capability", reporter, impact_path
            )
            effect = _require_text(
                impact, "capability_effect", reporter, impact_path
            )
            if capability_id not in capabilities:
                reporter.error(
                    "unknown-capability",
                    "{}.capability".format(impact_path),
                    capability_id,
                )
            if capability_id in seen_caps:
                reporter.error(
                    "duplicate-capability-impact", impact_path, capability_id
                )
            seen_caps.add(capability_id)
            if effect not in ALLOWED_CAPABILITY_EFFECTS:
                reporter.error(
                    "invalid-capability-effect", impact_path, effect
                )
            if native_outline:
                summaries = validate_requirement_summaries(
                    impact.get("requirement_summaries"),
                    name,
                    capability_id,
                    reporter,
                    "{}.requirement_summaries".format(impact_path),
                )
                summary_ops = [
                    summary.get("op") for summary in summaries.values()
                ]
            else:
                summary_ops = _as_list(
                    impact.get("requirement_ops"),
                    reporter,
                    "{}.requirement_ops".format(impact_path),
                )
                if not summary_ops:
                    reporter.error(
                        "missing-requirement-ops",
                        "{}.requirement_ops".format(impact_path),
                        "must not be empty",
                    )
                if any(
                    operation not in ALLOWED_REQUIREMENT_OPS
                    for operation in summary_ops
                ):
                    reporter.error(
                        "invalid-requirement-op",
                        "{}.requirement_ops".format(impact_path),
                        "contains an unsupported operation",
                    )
            if effect == "introduce" and any(
                operation != "ADDED" for operation in summary_ops
            ):
                reporter.error(
                    "introduce-op-mismatch", impact_path, "only ADDED is valid"
                )
            if effect == "retire" and (
                not summary_ops
                or any(operation != "REMOVED" for operation in summary_ops)
            ):
                reporter.error(
                    "retire-op-mismatch",
                    impact_path,
                    "retire may contain only REMOVED",
                )
            if (
                effect == "retire"
                and outline_openspec_semver is not None
                and outline_openspec_semver[:2] == (1, 6)
            ):
                reporter.error(
                    "retire-unsupported-openspec-1-6",
                    impact_path,
                    (
                        "OpenSpec 1.6.x has no executable whole-capability "
                        "retirement workflow"
                    ),
                )
            cap_history.setdefault(capability_id, []).append(
                (order, name, effect)
            )
        evidence_sections = _as_list(
            change.get("evidence_sections"),
            reporter,
            "{}.evidence_sections".format(path),
        )
        if not evidence_sections:
            reporter.error(
                "missing-outline-evidence",
                "{}.evidence_sections".format(path),
                "must not be empty",
            )
        for section_id in evidence_sections:
            if section_id not in sections:
                reporter.error(
                    "unknown-section",
                    "{}.evidence_sections".format(path),
                    str(section_id),
                )

    for name, dependencies in graph.items():
        for dependency in dependencies:
            if dependency not in changes:
                reporter.error(
                    "unknown-change-dependency",
                    "changes.{}.depends_on".format(name),
                    dependency,
                )
            elif changes[dependency].get("order", 10 ** 9) >= changes[name].get(
                "order", -1
            ):
                reporter.error(
                    "dependency-order",
                    "changes.{}.depends_on".format(name),
                    dependency,
                )
    for cycle in _find_cycles(graph):
        reporter.error("dependency-cycle", "changes", " -> ".join(cycle))
    valid_phase_edges: Set[Tuple[str, str]] = set()
    if native_outline:
        valid_phase_edges = validate_stage_gates(
            stage_order,
            outline.get("stage_gates"),
            changes,
            graph,
            contracts,
            reporter,
        )
    last_touch_edges: Set[Tuple[str, str]] = set()
    for history in cap_history.values():
        ordered_history = sorted(history)
        for previous, current in zip(
            ordered_history, ordered_history[1:]
        ):
            last_touch_edges.add((current[1], previous[1]))
    for name, dependencies in graph.items():
        for dependency in dependencies:
            dependency_type = contracts.get(name, {}).get(
                dependency, ("", "")
            )[0]
            if (
                dependency_type == "behavior-baseline"
                and (name, dependency) not in last_touch_edges
            ):
                reporter.error(
                    "unexpected-behavior-baseline-edge",
                    "changes.{}.depends_on".format(name),
                    "behavior-baseline is reserved for an immediate capability last-touch pair",
                )
            if (
                dependency_type == "behavior-baseline"
                and (name, dependency) in last_touch_edges
            ):
                continue
            if (
                dependency_type == "phase-gate"
                and (name, dependency) in valid_phase_edges
            ):
                continue
            if any(
                via != dependency and _reachable(graph, via, dependency)
                for via in dependencies
            ):
                reporter.error(
                    "transitive-dependency-edge",
                    "changes.{}.depends_on".format(name),
                    dependency,
                )
    if native_outline:
        for role, role_changes in role_to_changes.items():
            if len(role_changes) != 1:
                reporter.error(
                    "forward-test-role-count",
                    "changes.forward_test_roles",
                    "role '{}' must identify exactly one representative change".format(
                        role
                    ),
                )
    for capability_id, capability in capabilities.items():
        history = sorted(cap_history.get(capability_id, []))
        introductions = [
            entry for entry in history if entry[2] == "introduce"
        ]
        if capability.get("lifecycle") == "new":
            if len(introductions) != 1:
                reporter.error(
                    "capability-introduction-count",
                    "capabilities.{}".format(capability_id),
                    "requires exactly one introduce impact",
                )
            elif introductions[0][1] != capability.get("introduced_by"):
                reporter.error(
                    "capability-introducer-mismatch",
                    "capabilities.{}".format(capability_id),
                    introductions[0][1],
                )
        elif introductions:
            reporter.error(
                "existing-capability-added",
                "capabilities.{}".format(capability_id),
                "existing capabilities cannot be introduced",
            )
        for previous, current in zip(history, history[1:]):
            contract = contracts.get(current[1], {}).get(previous[1])
            if contract not in {
                ("behavior-baseline", "specs-synced"),
                ("behavior-baseline", "archived"),
            }:
                reporter.error(
                    "capability-evolution-gate",
                    "changes.{}.depends_on".format(current[1]),
                    capability_id,
                )

    coverage = outline.get("coverage_summary")
    if not isinstance(coverage, dict):
        reporter.error("type", "coverage_summary", "must be an object")
        coverage = {}
    _reject_unknown(
        coverage,
        set(COVERAGE_CLASSES) | {"capability_links"},
        reporter,
        "coverage_summary",
    )
    category_sets: Dict[str, Set[str]] = {}
    for category in COVERAGE_CLASSES:
        values = _as_list(
            coverage.get(category),
            reporter,
            "coverage_summary.{}".format(category),
        )
        category_sets[category] = {
            item for item in values if isinstance(item, str)
        }
        for section_id in values:
            if section_id not in sections:
                reporter.error(
                    "unknown-coverage-section",
                    "coverage_summary.{}".format(category),
                    str(section_id),
                )
    all_assigned: Set[str] = set()
    for category, values in category_sets.items():
        overlap = all_assigned & values
        if overlap:
            reporter.error(
                "coverage-conflict",
                "coverage_summary.{}".format(category),
                ", ".join(sorted(overlap)),
            )
        all_assigned |= values
    if all_assigned != set(sections):
        reporter.error(
            "incomplete-coverage-inventory",
            "coverage_summary",
            "the four categories must partition the source index",
        )
    links = coverage.get("capability_links")
    if not isinstance(links, dict):
        reporter.error(
            "type", "coverage_summary.capability_links", "must be an object"
        )
        links = {}
    for section_id, capability_ids in links.items():
        if section_id not in sections:
            reporter.error(
                "unknown-coverage-section",
                "coverage_summary.capability_links",
                section_id,
            )
        if not isinstance(capability_ids, list):
            reporter.error(
                "type",
                "coverage_summary.capability_links.{}".format(section_id),
                "must be an array",
            )
            continue
        for capability_id in capability_ids:
            if capability_id not in capabilities:
                reporter.error(
                    "unknown-coverage-capability",
                    "coverage_summary.capability_links.{}".format(section_id),
                    str(capability_id),
                )
    for section_id in category_sets["required"]:
        if not set(links.get(section_id, [])) & set(capabilities):
            reporter.error(
                "required-section-without-scope",
                "coverage_summary.capability_links.{}".format(section_id),
                "required sections need an in-scope capability link",
            )
    for section_id in category_sets["unassigned"]:
        if links.get(section_id):
            reporter.error(
                "unassigned-in-scope-section",
                "coverage_summary.capability_links.{}".format(section_id),
                "unassigned sections cannot link to capabilities",
            )
    return reporter.report(strict)


def _section_ids(value: Any, result: Set[str]) -> None:
    if isinstance(value, dict):
        if isinstance(value.get("section_id"), str):
            result.add(value["section_id"])
        for nested in value.values():
            _section_ids(nested, result)
    elif isinstance(value, list):
        for nested in value:
            _section_ids(nested, result)


def _legacy_source_evidence_corrections(
    roadmap: Dict[str, Any],
) -> List[Dict[str, Any]]:
    compatibility = roadmap.get("selection_evidence", {}).get(
        "outline_compatibility", {}
    )
    corrections = (
        compatibility.get("source_evidence_corrections", [])
        if isinstance(compatibility, dict)
        else []
    )
    return [
        correction
        for correction in _list_or_empty(corrections)
        if isinstance(correction, dict)
    ]


def roadmap_outline_projection(
    roadmap: Dict[str, Any], anonymous_id: str
) -> Dict[str, Any]:
    preserved_outline = next(
        (
            outline
            for outline in roadmap.get("selection_evidence", {}).get(
                "outlines", []
            )
            if isinstance(outline, dict)
            and outline.get("anonymous_id") == anonymous_id
        ),
        {},
    )
    legacy_projection = (
        preserved_outline.get("schema_version")
        == LEGACY_OUTLINE_SCHEMA_VERSION
    )
    legacy_impact_slots: Dict[Tuple[str, str], List[str]] = {}
    legacy_change_dependencies: Dict[str, List[Dict[str, Any]]] = {}
    preserved_evidence_by_change: Dict[str, Set[str]] = {}
    corrected_sections_by_change: Dict[str, Set[str]] = {}
    corrected_capability_links: Dict[str, Set[str]] = {}
    corrected_coverage_classifications: Dict[str, str] = {}
    if legacy_projection:
        preserved_changes = _list_or_empty(
            preserved_outline.get("changes", [])
        )
        for preserved_change in preserved_changes:
            if not isinstance(preserved_change, dict):
                continue
            preserved_name = str(preserved_change.get("name"))
            preserved_evidence = _list_or_empty(
                preserved_change.get("evidence_sections", [])
            )
            preserved_evidence_by_change[preserved_name] = {
                section_id
                for section_id in preserved_evidence
                if isinstance(section_id, str)
            }
            legacy_change_dependencies[
                preserved_name
            ] = preserved_change.get("depends_on", [])
            for preserved_impact in _list_or_empty(
                preserved_change.get("capability_impacts", [])
            ):
                if isinstance(preserved_impact, dict):
                    legacy_impact_slots[
                        (
                            preserved_change.get("name"),
                            preserved_impact.get("capability"),
                        )
                    ] = preserved_impact.get("requirement_ops", [])
        for correction in _legacy_source_evidence_corrections(roadmap):
            change_name = correction.get("change")
            section_id = correction.get("section_id")
            capability_id = correction.get("capability")
            if (
                isinstance(change_name, str)
                and isinstance(section_id, str)
                and section_id
                not in preserved_evidence_by_change.get(
                    change_name, set()
                )
            ):
                corrected_sections_by_change.setdefault(
                    change_name, set()
                ).add(section_id)
            if (
                correction.get("coverage_link_added") is True
                and isinstance(section_id, str)
                and isinstance(capability_id, str)
            ):
                corrected_capability_links.setdefault(
                    section_id, set()
                ).add(capability_id)
            classification_before = correction.get(
                "coverage_classification_before"
            )
            classification_after = correction.get(
                "coverage_classification_after"
            )
            if (
                isinstance(section_id, str)
                and classification_before in COVERAGE_CLASSES
                and classification_after in COVERAGE_CLASSES
            ):
                corrected_coverage_classifications[
                    section_id
                ] = classification_before
    coverage_by_class: Dict[str, List[str]] = {
        category: [] for category in COVERAGE_CLASSES
    }
    capability_links: Dict[str, List[str]] = {}
    roadmap_coverage = roadmap.get("coverage", {})
    if not isinstance(roadmap_coverage, dict):
        roadmap_coverage = {}
    assignments = _list_or_empty(
        roadmap_coverage.get("assignments", [])
    )
    for assignment in assignments:
        if not isinstance(assignment, dict):
            continue
        section_id = assignment.get("section_id")
        classification = assignment.get("classification")
        projected_classification = (
            corrected_coverage_classifications.get(
                section_id, classification
            )
            if legacy_projection
            else classification
        )
        if (
            isinstance(section_id, str)
            and projected_classification in coverage_by_class
        ):
            coverage_by_class[projected_classification].append(
                section_id
            )
            capability_ids = _list_or_empty(
                assignment.get("capabilities", [])
            )
            if capability_ids:
                projected_capabilities = {
                    capability
                    for capability in capability_ids
                    if isinstance(capability, str)
                }
                if legacy_projection:
                    projected_capabilities -= (
                        corrected_capability_links.get(section_id, set())
                    )
                if projected_capabilities:
                    capability_links[section_id] = sorted(
                        projected_capabilities
                    )

    changes: List[Dict[str, Any]] = []
    for change in sorted(
        (
            item
            for item in _list_or_empty(roadmap.get("changes", []))
            if isinstance(item, dict)
        ),
        key=lambda item: item.get("order", 0),
    ):
        evidence_sections: Set[str] = set()
        _section_ids(change.get("artifact_brief", {}), evidence_sections)
        if legacy_projection:
            evidence_sections -= corrected_sections_by_change.get(
                str(change.get("name")), set()
            )
        projected_impacts: List[Dict[str, Any]] = []
        for impact in _list_or_empty(
            change.get("capability_impacts", [])
        ):
            if not isinstance(impact, dict):
                continue
            projected_impact = {
                "capability": impact.get("capability"),
                "capability_effect": impact.get("capability_effect"),
            }
            if legacy_projection:
                projected_impact["requirement_ops"] = legacy_impact_slots.get(
                    (change.get("name"), impact.get("capability")), []
                )
            else:
                projected_impact[
                    "requirement_summaries"
                ] = impact.get("requirement_summaries", [])
            projected_impacts.append(projected_impact)
        projected_change: Dict[str, Any] = {
            "name": change.get("name"),
            "order": change.get("order"),
            "intent": change.get("intent"),
            "stage": change.get("stage"),
            "depends_on": _list_or_empty(
                (
                    legacy_change_dependencies.get(
                        str(change.get("name")), []
                    )
                    if legacy_projection
                    else change.get("depends_on", [])
                )
            ),
            "capability_impacts": projected_impacts,
            "evidence_sections": sorted(evidence_sections),
        }
        if not legacy_projection:
            projected_change["forward_test_roles"] = change.get(
                "forward_test_roles", []
            )
        if change.get("sizing_exception") is not None:
            projected_change["sizing_exception"] = change.get(
                "sizing_exception"
            )
        changes.append(projected_change)

    projection = {
        "schema_version": (
            LEGACY_OUTLINE_SCHEMA_VERSION
            if legacy_projection
            else OUTLINE_SCHEMA_VERSION
        ),
        "kind": "openspec-roadmap-outline",
        "anonymous_id": anonymous_id,
        "source_set_digest": roadmap.get("source_set_digest"),
        "openspec": roadmap.get("openspec"),
        "main_specs_mode": roadmap.get("main_specs_baseline", {}).get("mode"),
        "capabilities": [
            {
                "id": capability.get("id"),
                "title": capability.get("title"),
                "purpose": capability.get("purpose"),
                "lifecycle": capability.get("lifecycle"),
                "introduced_by": capability.get("introduced_by"),
            }
            for capability in sorted(
                (
                    item
                    for item in _list_or_empty(
                        roadmap.get("capabilities", [])
                    )
                    if isinstance(item, dict)
                ),
                key=lambda item: item.get("id", ""),
            )
        ],
        "changes": changes,
        "coverage_summary": {
            **{
                category: sorted(values)
                for category, values in coverage_by_class.items()
            },
            "capability_links": capability_links,
        },
    }
    if not legacy_projection:
        projection["stage_order"] = roadmap.get("stage_order", [])
        projection["stage_gates"] = roadmap.get("stage_gates", [])
    return projection


def _normalize_outline_projection(value: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize only outline fields whose order has no contract meaning."""
    normalized = copy.deepcopy(value)

    capabilities = normalized.get("capabilities")
    if isinstance(capabilities, list):
        capabilities.sort(
            key=lambda item: (
                item.get("id", "") if isinstance(item, dict) else "",
                json.dumps(
                    item,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ),
            )
        )

    changes = normalized.get("changes")
    if isinstance(changes, list):
        for change in changes:
            if not isinstance(change, dict):
                continue
            evidence = change.get("evidence_sections")
            if isinstance(evidence, list):
                evidence.sort(
                    key=lambda item: json.dumps(
                        item,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                )
            roles = change.get("forward_test_roles")
            if isinstance(roles, list):
                roles.sort()
            links = change.get("depends_on")
            if isinstance(links, list):
                links.sort(
                    key=lambda item: json.dumps(
                        item,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                )
            impacts = change.get("capability_impacts")
            if isinstance(impacts, list):
                for impact in impacts:
                    if not isinstance(impact, dict):
                        continue
                    summaries = impact.get("requirement_summaries")
                    if isinstance(summaries, list):
                        summaries.sort(
                            key=lambda item: (
                                item.get("summary_sha256", "")
                                if isinstance(item, dict)
                                else ""
                            )
                        )
        changes.sort(
            key=lambda item: (
                (
                    0,
                    item.get("order"),
                )
                if isinstance(item, dict)
                and isinstance(item.get("order"), int)
                else (1, 0),
                json.dumps(
                    item,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ),
            )
        )

    stage_gates = normalized.get("stage_gates")
    if isinstance(stage_gates, list):
        stage_gates.sort(
            key=lambda item: (
                item.get("id", "") if isinstance(item, dict) else ""
            )
        )

    coverage = normalized.get("coverage_summary")
    if isinstance(coverage, dict):
        for category in COVERAGE_CLASSES:
            values = coverage.get(category)
            if isinstance(values, list):
                values.sort(
                    key=lambda item: json.dumps(
                        item,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                )
        capability_links = coverage.get("capability_links")
        if isinstance(capability_links, dict):
            for links in capability_links.values():
                if isinstance(links, list):
                    links.sort(
                        key=lambda item: json.dumps(
                            item,
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        )
                    )
    return normalized


def _forward_artifact_set_digest(artifacts: List[Dict[str, Any]]) -> str:
    return _canonical_digest(
        [
            {
                "kind": artifact.get("kind"),
                "path": artifact.get("path"),
                "content_sha256": artifact.get("content_sha256"),
            }
            for artifact in sorted(
                artifacts,
                key=lambda item: (
                    str(item.get("kind", "")),
                    str(item.get("path", "")),
                ),
            )
        ]
    )


def _checked_sections_digest(
    checked_sections: List[Dict[str, Any]]
) -> str:
    return _canonical_digest(
        sorted(
            [
                {
                    "section_id": item.get("section_id"),
                    "content_sha256": item.get("content_sha256"),
                }
                for item in checked_sections
            ],
            key=lambda item: str(item.get("section_id", "")),
        )
    )


def _forward_test_digest(entry: Dict[str, Any]) -> str:
    return _canonical_digest(
        {
            key: value
            for key, value in entry.items()
            if key != "evidence_sha256"
        }
    )


def _artifact_source_usage(
    change: Dict[str, Any],
) -> Dict[str, Dict[str, Any]]:
    """Collect the exact artifact surfaces that consume each source section."""
    usage: Dict[str, Dict[str, Any]] = {}

    def add(
        ref: Any,
        artifact_use: str,
        capability: Optional[str] = None,
        seed_name: Optional[str] = None,
    ) -> None:
        if not isinstance(ref, dict):
            return
        section_id = ref.get("section_id")
        if not isinstance(section_id, str):
            return
        entry = usage.setdefault(
            section_id,
            {
                "uses": set(),
                "read_classes": set(),
                "spec_capabilities": set(),
                "seed_names_by_capability": {},
            },
        )
        entry["uses"].add(artifact_use)
        read_class = ref.get("read_class")
        if isinstance(read_class, str):
            entry["read_classes"].add(read_class)
        if artifact_use == "specs" and isinstance(capability, str):
            entry["spec_capabilities"].add(capability)
        if (
            isinstance(capability, str)
            and isinstance(seed_name, str)
        ):
            entry["seed_names_by_capability"].setdefault(
                capability, set()
            ).add(seed_name)

    def add_contract(
        contract: Any,
        artifact_use: str,
        capability: Optional[str] = None,
    ) -> None:
        if not isinstance(contract, dict):
            return
        for bucket in (
            "must_read",
            "related_read",
            "negative_and_deferred_read",
        ):
            refs = contract.get(bucket, [])
            if not isinstance(refs, list):
                continue
            for ref in refs:
                add(ref, artifact_use, capability)

    brief = change.get("artifact_brief", {})
    if not isinstance(brief, dict):
        return usage
    for artifact_use in ("proposal", "design", "tasks"):
        artifact = brief.get(artifact_use, {})
        if isinstance(artifact, dict):
            add_contract(
                artifact.get("source_contract"), artifact_use
            )
    specs = brief.get("specs", [])
    if isinstance(specs, list):
        for spec in specs:
            if not isinstance(spec, dict):
                continue
            capability = spec.get("capability")
            add_contract(
                spec.get("source_contract"),
                "specs",
                capability if isinstance(capability, str) else None,
            )
            seeds = spec.get("requirement_seeds", [])
            if not isinstance(seeds, list):
                continue
            for seed in seeds:
                if not isinstance(seed, dict):
                    continue
                seed_name = seed.get("name")
                refs = seed.get("source_refs", [])
                if not isinstance(refs, list):
                    continue
                for ref in refs:
                    add(
                        ref,
                        "specs",
                        (
                            capability
                            if isinstance(capability, str)
                            else None
                        ),
                        (
                            seed_name
                            if isinstance(seed_name, str)
                            else None
                        ),
                    )
    return usage


def _validate_legacy_source_evidence_corrections(
    corrections_value: Any,
    roadmap: Dict[str, Any],
    winner_outline: Dict[str, Any],
    source_index: Dict[str, Any],
    reporter: Reporter,
    path: str,
) -> None:
    """Close every legacy-to-full source evidence addition against a QA ledger."""
    corrections = _as_list(corrections_value, reporter, path)
    winner_changes = _list_or_empty(
        winner_outline.get("changes", [])
    )
    outline_changes = {
        change.get("name"): change
        for change in winner_changes
        if isinstance(change, dict)
        and isinstance(change.get("name"), str)
    }
    roadmap_changes = _list_or_empty(roadmap.get("changes", []))
    full_changes = {
        change.get("name"): change
        for change in roadmap_changes
        if isinstance(change, dict)
        and isinstance(change.get("name"), str)
    }
    expected_additions: Set[Tuple[str, str]] = set()
    usage_by_change: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for change_name, outline_change in outline_changes.items():
        outline_evidence = _list_or_empty(
            outline_change.get("evidence_sections", [])
        )
        old_sections = {
            section_id
            for section_id in outline_evidence
            if isinstance(section_id, str)
        }
        full_change = full_changes.get(change_name, {})
        new_sections: Set[str] = set()
        _section_ids(
            full_change.get("artifact_brief", {}), new_sections
        )
        removed = old_sections - new_sections
        if removed:
            reporter.error(
                "legacy-source-evidence-removal",
                path,
                "{} removes preserved evidence sections {}".format(
                    change_name, ", ".join(sorted(removed))
                ),
            )
        expected_additions.update(
            (change_name, section_id)
            for section_id in new_sections - old_sections
        )
        usage_by_change[change_name] = _artifact_source_usage(
            full_change
        )

    winner_coverage = winner_outline.get("coverage_summary", {})
    if not isinstance(winner_coverage, dict):
        winner_coverage = {}
    winner_links = winner_coverage.get("capability_links", {})
    if not isinstance(winner_links, dict):
        winner_links = {}
    old_class_by_section: Dict[str, str] = {}
    for classification in COVERAGE_CLASSES:
        for section_id in _list_or_empty(
            winner_coverage.get(classification, [])
        ):
            if isinstance(section_id, str):
                old_class_by_section[section_id] = classification
    old_links = {
        section_id: {
            capability
            for capability in capability_ids
            if isinstance(capability, str)
        }
        for section_id, capability_ids in winner_links.items()
        if isinstance(section_id, str)
        and isinstance(capability_ids, list)
    }
    roadmap_coverage = roadmap.get("coverage", {})
    if not isinstance(roadmap_coverage, dict):
        roadmap_coverage = {}
    roadmap_assignments = _list_or_empty(
        roadmap_coverage.get("assignments", [])
    )
    new_links = {
        assignment.get("section_id"): {
            capability
            for capability in assignment.get("capabilities", [])
            if isinstance(capability, str)
        }
        for assignment in roadmap_assignments
        if isinstance(assignment, dict)
        and isinstance(assignment.get("section_id"), str)
        and isinstance(assignment.get("capabilities"), list)
    }
    new_class_by_section = {
        assignment.get("section_id"): assignment.get(
            "classification"
        )
        for assignment in roadmap_assignments
        if isinstance(assignment, dict)
        and isinstance(assignment.get("section_id"), str)
        and assignment.get("classification") in COVERAGE_CLASSES
    }
    expected_classification_changes = {
        section_id: (
            old_classification,
            new_class_by_section.get(section_id),
        )
        for section_id, old_classification in old_class_by_section.items()
        if new_class_by_section.get(section_id) != old_classification
    }
    removed_links = {
        (section_id, capability)
        for section_id, capabilities in old_links.items()
        for capability in capabilities - new_links.get(section_id, set())
    }
    if removed_links:
        reporter.error(
            "legacy-source-coverage-link-removal",
            path,
            "source-evidence corrections are additive only; removed {}".format(
                ", ".join(
                    "{} -> {}".format(section_id, capability)
                    for section_id, capability in sorted(removed_links)
                )
            ),
        )
    expected_link_additions = {
        (section_id, capability)
        for section_id, capabilities in new_links.items()
        for capability in capabilities - old_links.get(section_id, set())
    }

    _, indexed_sections = _index_maps(source_index)
    recorded_additions: Set[Tuple[str, str]] = set()
    recorded_link_additions: Set[Tuple[str, str]] = set()
    recorded_link_changes: Dict[Tuple[str, str], Set[str]] = {}
    recorded_classification_changes: Dict[
        str, Tuple[str, str]
    ] = {}
    seen_records: Set[Tuple[str, str, str]] = set()
    record_capabilities: Dict[Tuple[str, str], Set[str]] = {}
    for index, correction in enumerate(corrections):
        correction_path = "{}[{}]".format(path, index)
        if not isinstance(correction, dict):
            reporter.error(
                "type", correction_path, "must be an object"
            )
            continue
        _reject_unknown(
            correction,
            {
                "change",
                "capability",
                "section_id",
                "content_sha256",
                "read_class",
                "uses",
                "seed_names",
                "coverage_link_added",
                "coverage_classification_before",
                "coverage_classification_after",
                "rationale",
                "disposition",
                "delta_sha256",
            },
            reporter,
            correction_path,
        )
        change_name = _require_text(
            correction, "change", reporter, correction_path
        )
        capability = _require_text(
            correction, "capability", reporter, correction_path
        )
        section_id = _require_text(
            correction, "section_id", reporter, correction_path
        )
        content_sha = _require_text(
            correction, "content_sha256", reporter, correction_path
        )
        read_class = _require_text(
            correction, "read_class", reporter, correction_path
        )
        has_classification_before = (
            "coverage_classification_before" in correction
        )
        has_classification_after = (
            "coverage_classification_after" in correction
        )
        owns_classification_change = False
        classification_before: Optional[str] = None
        classification_after: Optional[str] = None
        if has_classification_before != has_classification_after:
            reporter.error(
                "legacy-source-evidence-classification-pair",
                correction_path,
                "coverage classification before/after must be both present or both absent",
            )
        elif has_classification_before:
            classification_before = _require_text(
                correction,
                "coverage_classification_before",
                reporter,
                correction_path,
            )
            classification_after = _require_text(
                correction,
                "coverage_classification_after",
                reporter,
                correction_path,
            )
            if (
                classification_before not in COVERAGE_CLASSES
                or classification_after not in COVERAGE_CLASSES
                or classification_before == classification_after
            ):
                reporter.error(
                    "legacy-source-evidence-classification-values",
                    correction_path,
                    "coverage classification must name two distinct known classes",
                )
            elif (
                classification_before,
                classification_after,
            ) != ("related", "required"):
                reporter.error(
                    "legacy-source-evidence-classification-promotion",
                    correction_path,
                    "source-evidence corrections may only promote related to required",
                )
            else:
                expected_classification = (
                    expected_classification_changes.get(section_id)
                )
                actual_classification = (
                    classification_before,
                    classification_after,
                )
                if expected_classification != actual_classification:
                    reporter.error(
                        "legacy-source-evidence-classification-mismatch",
                        correction_path,
                        "must exactly describe the observed legacy-to-full coverage classification diff",
                    )
                elif section_id in recorded_classification_changes:
                    reporter.error(
                        "duplicate-legacy-source-evidence-classification",
                        correction_path,
                        "each reclassified section must have exactly one correction owner",
                    )
                else:
                    recorded_classification_changes[
                        section_id
                    ] = actual_classification
                    owns_classification_change = True
                    if read_class != "must-read":
                        reporter.error(
                            "legacy-source-evidence-classification-read-class",
                            "{}.read_class".format(correction_path),
                            "promotion to required must be consumed as must-read",
                        )
        _require_text(
            correction, "rationale", reporter, correction_path
        )
        _require_text(
            correction, "disposition", reporter, correction_path
        )
        record_key = (change_name, capability, section_id)
        if record_key in seen_records:
            reporter.error(
                "duplicate-legacy-source-evidence-correction",
                correction_path,
                "{} / {} / {}".format(*record_key),
            )
        seen_records.add(record_key)
        pair = (change_name, section_id)
        if pair in expected_additions:
            recorded_additions.add(pair)
        record_capabilities.setdefault(pair, set()).add(capability)

        full_change = full_changes.get(change_name, {})
        full_impacts = _list_or_empty(
            full_change.get("capability_impacts", [])
        )
        impacted_capabilities = {
            impact.get("capability")
            for impact in full_impacts
            if isinstance(impact, dict)
            and isinstance(impact.get("capability"), str)
        }
        if capability not in impacted_capabilities:
            reporter.error(
                "legacy-source-evidence-capability",
                "{}.capability".format(correction_path),
                "must be impacted by the corrected change",
            )
        indexed_entry = indexed_sections.get(section_id)
        if indexed_entry is None:
            reporter.error(
                "unknown-section",
                "{}.section_id".format(correction_path),
                section_id,
            )
        elif content_sha != indexed_entry[1].get("content_sha256"):
            reporter.error(
                "legacy-source-evidence-content-digest",
                "{}.content_sha256".format(correction_path),
                "must bind the current indexed source section",
            )
        if not re.fullmatch(r"[0-9a-f]{64}", content_sha or ""):
            reporter.error(
                "legacy-source-evidence-content-digest-format",
                "{}.content_sha256".format(correction_path),
                "must be a lowercase SHA-256",
            )
        if read_class not in READ_CLASSES:
            reporter.error(
                "legacy-source-evidence-read-class",
                "{}.read_class".format(correction_path),
                "must be one of {}".format(
                    ", ".join(sorted(READ_CLASSES))
                ),
            )

        uses = _as_list(
            correction.get("uses"),
            reporter,
            "{}.uses".format(correction_path),
        )
        seed_names = _as_list(
            correction.get("seed_names"),
            reporter,
            "{}.seed_names".format(correction_path),
        )
        if (
            not uses
            or any(
                not isinstance(item, str)
                or item not in ARTIFACT_NAMES
                for item in uses
            )
            or len(uses) != len(set(uses))
        ):
            reporter.error(
                "legacy-source-evidence-uses",
                "{}.uses".format(correction_path),
                "must be a unique non-empty subset of proposal/specs/design/tasks",
            )
        if any(
            not isinstance(item, str)
            or not item.strip()
            or item != item.strip()
            for item in seed_names
        ) or len(seed_names) != len(set(seed_names)):
            reporter.error(
                "legacy-source-evidence-seed-names",
                "{}.seed_names".format(correction_path),
                "must contain unique trimmed requirement seed names",
            )

        actual_usage = usage_by_change.get(change_name, {}).get(
            section_id, {}
        )
        actual_uses = actual_usage.get("uses", set())
        actual_read_classes = actual_usage.get(
            "read_classes", set()
        )
        actual_seed_names = actual_usage.get(
            "seed_names_by_capability", {}
        ).get(capability, set())
        if set(uses) != actual_uses:
            reporter.error(
                "legacy-source-evidence-use-mismatch",
                "{}.uses".format(correction_path),
                "must exactly equal actual corrected artifact uses {}".format(
                    sorted(actual_uses)
                ),
            )
        if {read_class} != actual_read_classes:
            reporter.error(
                "legacy-source-evidence-read-class-mismatch",
                "{}.read_class".format(correction_path),
                "must exactly equal actual corrected read classes {}".format(
                    sorted(actual_read_classes)
                ),
            )
        if set(seed_names) != actual_seed_names:
            reporter.error(
                "legacy-source-evidence-seed-mismatch",
                "{}.seed_names".format(correction_path),
                "must exactly equal corrected seeds for this capability {}".format(
                    sorted(actual_seed_names)
                ),
            )
        if actual_seed_names:
            impact = next(
                (
                    item
                    for item in _list_or_empty(
                        full_change.get("capability_impacts", [])
                    )
                    if isinstance(item, dict)
                    and item.get("capability") == capability
                ),
                {},
            )
            operations_by_target: Dict[
                str, List[Dict[str, Any]]
            ] = {}
            for operation in _list_or_empty(
                impact.get("requirement_ops", [])
            ):
                if not isinstance(operation, dict):
                    continue
                target = operation_target(operation)
                if isinstance(target, str):
                    operations_by_target.setdefault(
                        target, []
                    ).append(operation)
            refinements_by_operation = {
                refinement.get("operation_sha256"): refinement
                for refinement in _list_or_empty(
                    impact.get("requirement_refinements", [])
                )
                if isinstance(refinement, dict)
                and isinstance(
                    refinement.get("operation_sha256"), str
                )
            }
            for seed_name in sorted(actual_seed_names):
                seed_operations = operations_by_target.get(
                    seed_name, []
                )
                if not seed_operations:
                    reporter.error(
                        "legacy-source-evidence-seed-operation",
                        "{}.seed_names".format(correction_path),
                        "corrected seed '{}' has no target operation".format(
                            seed_name
                        ),
                    )
                for operation in seed_operations:
                    operation_digest = requirement_operation_digest(
                        change_name, capability, operation
                    )
                    refinement = refinements_by_operation.get(
                        operation_digest, {}
                    )
                    refinement_sections = {
                        ref.get("section_id")
                        for ref in _list_or_empty(
                            refinement.get("source_refs", [])
                        )
                        if isinstance(ref, dict)
                        and ref.get("use_for") == "refinement"
                        and ref.get("read_class") == "must-read"
                    }
                    if (
                        refinement.get("kind")
                        != "source-correction"
                        or section_id not in refinement_sections
                        or not isinstance(
                            refinement.get("qa_disposition"), str
                        )
                        or not refinement.get(
                            "qa_disposition", ""
                        ).strip()
                    ):
                        reporter.error(
                            "legacy-source-evidence-refinement-binding",
                            correction_path,
                            "corrected seed '{}' must bind this section through a source-correction refinement and QA disposition".format(
                                seed_name
                            ),
                        )
        spec_capabilities = actual_usage.get(
            "spec_capabilities", set()
        )
        if (
            actual_uses == {"specs"}
            and capability not in spec_capabilities
        ):
            reporter.error(
                "legacy-source-evidence-owner-mismatch",
                "{}.capability".format(correction_path),
                "spec-only evidence must be owned by a capability whose spec consumes it",
            )

        coverage_link_added = correction.get(
            "coverage_link_added"
        )
        if not isinstance(coverage_link_added, bool):
            reporter.error(
                "legacy-source-evidence-coverage-flag",
                "{}.coverage_link_added".format(correction_path),
                "must be a boolean",
            )
        elif coverage_link_added:
            recorded_link_additions.add((section_id, capability))
            recorded_link_changes.setdefault(
                (section_id, capability), set()
            ).add(change_name)
        if (
            coverage_link_added is True
            or owns_classification_change
        ):
            if capability not in new_links.get(section_id, set()):
                reporter.error(
                    "legacy-source-evidence-classification-owner",
                    "{}.capability".format(correction_path),
                    "an accountable classification owner must be linked by the final coverage assignment",
                )
            capability_record = next(
                (
                    item
                    for item in _list_or_empty(
                        roadmap.get("capabilities", [])
                    )
                    if isinstance(item, dict)
                    and item.get("id") == capability
                ),
                {},
            )
            capability_sections = {
                ref.get("section_id")
                for ref in _list_or_empty(
                    capability_record.get("source_refs", [])
                )
                if isinstance(ref, dict)
                and ref.get("use_for") == "capability"
                and ref.get("read_class") == read_class
            }
            if section_id not in capability_sections:
                reporter.error(
                    "legacy-source-evidence-capability-binding",
                    correction_path,
                    "an added link or classification owner must bind the same section and read class in capability source_refs",
                )
        link_pair = (section_id, capability)
        if (
            pair not in expected_additions
            and not (
                coverage_link_added is True
                and link_pair in expected_link_additions
            )
            and not owns_classification_change
        ):
            reporter.error(
                "unexpected-legacy-source-evidence-correction",
                correction_path,
                "must describe a new evidence section, exact additive capability link, or exact related-to-required promotion",
            )
        expected_delta_digest = _canonical_digest(
            {
                key: value
                for key, value in correction.items()
                if key != "delta_sha256"
            }
        )
        if correction.get("delta_sha256") != expected_delta_digest:
            reporter.error(
                "legacy-source-evidence-correction-digest",
                "{}.delta_sha256".format(correction_path),
                "must content-address the exact source evidence delta and disposition",
            )

    if recorded_additions != expected_additions:
        reporter.error(
            "legacy-source-evidence-correction-closure",
            path,
            "must record every and only added evidence section; expected {}, recorded {}".format(
                sorted(expected_additions), sorted(recorded_additions)
            ),
        )
    for pair in expected_additions:
        usage = usage_by_change.get(pair[0], {}).get(
            pair[1], {}
        )
        spec_capabilities = usage.get(
            "spec_capabilities", set()
        )
        impacted_capabilities = {
            impact.get("capability")
            for impact in _list_or_empty(
                full_changes.get(pair[0], {}).get(
                    "capability_impacts", []
                )
            )
            if isinstance(impact, dict)
            and isinstance(impact.get("capability"), str)
        }
        link_capabilities = {
            capability
            for section_id, capability in expected_link_additions
            if section_id == pair[1]
            and capability in impacted_capabilities
            and pair[0]
            in recorded_link_changes.get(
                (section_id, capability), set()
            )
        }
        required_capabilities = (
            spec_capabilities | link_capabilities
        )
        actual_capabilities = record_capabilities.get(pair, set())
        exact_capabilities = (
            actual_capabilities == required_capabilities
            if required_capabilities
            else len(actual_capabilities) == 1
        )
        if not exact_capabilities:
            reporter.error(
                "legacy-source-evidence-spec-capability-closure",
                path,
                "{} / {} must record exactly the accountable capabilities {}; actual {}".format(
                    pair[0],
                    pair[1],
                    (
                        sorted(required_capabilities)
                        if required_capabilities
                        else "one impacted owner"
                    ),
                    sorted(actual_capabilities),
                ),
            )
    if recorded_link_additions != expected_link_additions:
        reporter.error(
            "legacy-source-evidence-coverage-closure",
            path,
            "coverage_link_added must record every and only additive capability link; expected {}, recorded {}".format(
                sorted(expected_link_additions),
                sorted(recorded_link_additions),
            ),
        )
    if (
        recorded_classification_changes
        != expected_classification_changes
    ):
        reporter.error(
            "legacy-source-evidence-classification-closure",
            path,
            "must record every and only coverage classification promotion; expected {}, recorded {}".format(
                sorted(expected_classification_changes.items()),
                sorted(recorded_classification_changes.items()),
            ),
        )
    for link_pair in expected_link_additions:
        changes = recorded_link_changes.get(link_pair, set())
        if len(changes) != 1:
            reporter.error(
                "legacy-source-evidence-coverage-owner-closure",
                path,
                "{} -> {} must have exactly one consuming change owner; actual {}".format(
                    link_pair[0],
                    link_pair[1],
                    sorted(changes),
                ),
            )


def validate_outline_compatibility(
    compatibility: Any,
    roadmap: Dict[str, Any],
    winner_outline: Dict[str, Any],
    winner_digest: str,
    source_index: Dict[str, Any],
    reporter: Reporter,
) -> bool:
    """Require an explicit, narrow compatibility record for preserved v1 outlines."""
    before = len(reporter.issues)
    path = "selection_evidence.outline_compatibility"
    if not isinstance(compatibility, dict):
        reporter.error("type", path, "must be an object")
        return False
    _reject_unknown(
        compatibility,
        {
            "mode",
            "outline_sha256",
            "allowed_extensions",
            "dependency_corrections",
            "source_evidence_corrections",
            "migration_verified",
        },
        reporter,
        path,
    )
    version = winner_outline.get("schema_version")
    expected_mode = (
        "preserved-legacy-v1"
        if version == LEGACY_OUTLINE_SCHEMA_VERSION
        else "native-v1.2"
    )
    if compatibility.get("mode") != expected_mode:
        reporter.error(
            "outline-compatibility-mode",
            "{}.mode".format(path),
            "winner schema requires '{}'".format(expected_mode),
        )
    if compatibility.get("outline_sha256") != winner_digest:
        reporter.error(
            "outline-compatibility-digest",
            "{}.outline_sha256".format(path),
            "must bind the exact preserved winner bytes",
        )
    extensions = _as_list(
        compatibility.get("allowed_extensions"),
        reporter,
        "{}.allowed_extensions".format(path),
    )
    expected_extensions = (
        LEGACY_OUTLINE_EXTENSIONS
        if version == LEGACY_OUTLINE_SCHEMA_VERSION
        else set()
    )
    if (
        len(extensions) != len(set(extensions))
        or set(extensions) != expected_extensions
    ):
        reporter.error(
            "outline-compatibility-extensions",
            "{}.allowed_extensions".format(path),
            "must contain exactly {}".format(
                ", ".join(sorted(expected_extensions)) or "no extensions"
            ),
        )
    corrections = _as_list(
        compatibility.get("dependency_corrections"),
        reporter,
        "{}.dependency_corrections".format(path),
    )
    source_evidence_corrections = _as_list(
        compatibility.get("source_evidence_corrections", []),
        reporter,
        "{}.source_evidence_corrections".format(path),
    )
    if version != LEGACY_OUTLINE_SCHEMA_VERSION:
        if corrections:
            reporter.error(
                "native-outline-dependency-corrections",
                "{}.dependency_corrections".format(path),
                "native v1.2 outlines must already contain their final dependency graph",
            )
        if source_evidence_corrections:
            reporter.error(
                "native-outline-source-evidence-corrections",
                "{}.source_evidence_corrections".format(path),
                "native v1.2 outlines must already contain their final source evidence",
            )
    else:
        outline_changes = {
            change.get("name"): change
            for change in winner_outline.get("changes", [])
            if isinstance(change, dict)
        }
        full_changes = {
            change.get("name"): change
            for change in roadmap.get("changes", [])
            if isinstance(change, dict)
        }
        expected_corrections: Dict[
            Tuple[str, str], Tuple[str, Dict[str, Any], Any]
        ] = {}
        for change_name, outline_change in outline_changes.items():
            old_by_target = {
                dependency.get("change"): dependency
                for dependency in outline_change.get("depends_on", [])
                if isinstance(dependency, dict)
                and isinstance(dependency.get("change"), str)
            }
            new_by_target = {
                dependency.get("change"): dependency
                for dependency in full_changes.get(
                    change_name, {}
                ).get("depends_on", [])
                if isinstance(dependency, dict)
                and isinstance(dependency.get("change"), str)
            }
            for target in set(old_by_target) | set(new_by_target):
                old = old_by_target.get(target)
                new = new_by_target.get(target)
                if old == new:
                    continue
                action = (
                    "add"
                    if old is None
                    else "remove"
                    if new is None
                    else "replace"
                )
                expected_corrections[(str(change_name), str(target))] = (
                    action,
                    old,
                    new,
                )
        seen_corrections: Set[Tuple[str, str]] = set()
        for correction_index, correction in enumerate(corrections):
            correction_path = "{}.dependency_corrections[{}]".format(
                path, correction_index
            )
            if not isinstance(correction, dict):
                reporter.error(
                    "type", correction_path, "must be an object"
                )
                continue
            _reject_unknown(
                correction,
                {
                    "change",
                    "action",
                    "old_edge",
                    "new_edge",
                    "rationale",
                    "disposition",
                    "delta_sha256",
                },
                reporter,
                correction_path,
            )
            change_name = _require_text(
                correction, "change", reporter, correction_path
            )
            action = _require_text(
                correction, "action", reporter, correction_path
            )
            old_edge = correction.get("old_edge")
            new_edge = correction.get("new_edge")
            target_edge = (
                old_edge
                if isinstance(old_edge, dict)
                else new_edge
                if isinstance(new_edge, dict)
                else {}
            )
            target = target_edge.get("change")
            key = (change_name, str(target))
            if key in seen_corrections:
                reporter.error(
                    "duplicate-legacy-dependency-correction",
                    correction_path,
                    "{} -> {}".format(*key),
                )
            seen_corrections.add(key)
            expected = expected_corrections.get(key)
            if expected is None:
                reporter.error(
                    "unexpected-legacy-dependency-correction",
                    correction_path,
                    "{} -> {}".format(*key),
                )
            elif (
                action != expected[0]
                or old_edge != expected[1]
                or new_edge != expected[2]
            ):
                reporter.error(
                    "legacy-dependency-correction-mismatch",
                    correction_path,
                    "must exactly describe the observed legacy-to-full dependency diff",
                )
            if action not in {"add", "remove", "replace"}:
                reporter.error(
                    "legacy-dependency-correction-kind",
                    "{}.action".format(correction_path),
                    "must be add, remove, or replace",
                )
            _require_text(
                correction, "rationale", reporter, correction_path
            )
            _require_text(
                correction, "disposition", reporter, correction_path
            )
            expected_delta_digest = _canonical_digest(
                {
                    key_name: value
                    for key_name, value in correction.items()
                    if key_name != "delta_sha256"
                }
            )
            if correction.get("delta_sha256") != expected_delta_digest:
                reporter.error(
                    "legacy-dependency-correction-digest",
                    "{}.delta_sha256".format(correction_path),
                    "must content-address the exact dependency delta and disposition",
                )
        if seen_corrections != set(expected_corrections):
            reporter.error(
                "legacy-dependency-correction-closure",
                "{}.dependency_corrections".format(path),
                "must record every and only dependency addition/removal/replacement, including phase-gate edges",
            )
        _validate_legacy_source_evidence_corrections(
            source_evidence_corrections,
            roadmap,
            winner_outline,
            source_index,
            reporter,
            "{}.source_evidence_corrections".format(path),
        )
    if compatibility.get("migration_verified") is not True:
        reporter.error(
            "outline-compatibility-unverified",
            "{}.migration_verified".format(path),
            "must be true after projection, refinement, and forward-test checks",
        )
    return len(reporter.issues) == before


def validate_winner_refinements(
    roadmap: Dict[str, Any],
    winner_outline: Dict[str, Any],
    winner_digest: str,
    reporter: Reporter,
) -> bool:
    """Prove winner summary/legacy slots map to same-domain atomic operations."""
    before = len(reporter.issues)
    source_slots: Dict[
        Tuple[str, str], Dict[str, Dict[str, Any]]
    ] = {}
    native = (
        winner_outline.get("schema_version") == OUTLINE_SCHEMA_VERSION
    )
    for outline_change in _list_or_empty(
        winner_outline.get("changes", [])
    ):
        if not isinstance(outline_change, dict):
            continue
        change_name = outline_change.get("name")
        for outline_impact in _list_or_empty(
            outline_change.get("capability_impacts", [])
        ):
            if not isinstance(outline_impact, dict):
                continue
            capability_id = outline_impact.get("capability")
            domain = (change_name, capability_id)
            slots: Dict[str, Dict[str, Any]] = {}
            if native:
                for summary in _list_or_empty(
                    outline_impact.get("requirement_summaries", [])
                ):
                    if not isinstance(summary, dict):
                        continue
                    digest = summary.get("summary_sha256")
                    if isinstance(digest, str):
                        slots[digest] = {
                            "op": summary.get("op"),
                            "summary": summary.get("summary"),
                        }
            else:
                for op_index, op_name in enumerate(
                    _list_or_empty(
                        outline_impact.get("requirement_ops", [])
                    )
                ):
                    if not isinstance(op_name, str):
                        continue
                    digest = legacy_outline_slot_digest(
                        winner_digest,
                        str(change_name),
                        str(capability_id),
                        op_index,
                        op_name,
                    )
                    slots[digest] = {
                        "op": op_name,
                        "legacy_op_index": op_index,
                    }
            source_slots[domain] = slots

    full_changes = {
        change.get("name"): change
        for change in _list_or_empty(roadmap.get("changes", []))
        if isinstance(change, dict)
    }
    used_slots: Dict[Tuple[str, str], Counter] = {
        domain: Counter() for domain in source_slots
    }
    for domain, slots in source_slots.items():
        change_name, capability_id = domain
        full_change = full_changes.get(change_name, {})
        full_impact = next(
            (
                impact
                for impact in _list_or_empty(
                    full_change.get("capability_impacts", [])
                )
                if isinstance(impact, dict)
                and impact.get("capability") == capability_id
            ),
            {},
        )
        path = "changes.{}.capability_impacts.{}".format(
            change_name, capability_id
        )
        if not full_impact:
            reporter.error(
                "missing-refinement-domain",
                path,
                "winner change/capability domain is missing from full roadmap",
            )
            continue
        full_summaries = _list_or_empty(
            full_impact.get("requirement_summaries", [])
        )
        if native:
            normalized_full = sorted(
                full_summaries,
                key=lambda item: (
                    item.get("summary_sha256", "")
                    if isinstance(item, dict)
                    else ""
                ),
            )
            normalized_winner = sorted(
                [
                    {
                        "op": slot.get("op"),
                        "summary": slot.get("summary"),
                        "summary_sha256": digest,
                    }
                    for digest, slot in slots.items()
                ],
                key=lambda item: item["summary_sha256"],
            )
            if normalized_full != normalized_winner:
                reporter.error(
                    "winner-summary-mismatch",
                    "{}.requirement_summaries".format(path),
                    "must preserve the selected outline summaries exactly",
                )
        elif full_summaries:
            reporter.error(
                "legacy-summary-invention",
                "{}.requirement_summaries".format(path),
                "preserved v1 winners use content-addressed legacy op slots; do not invent summaries",
            )

        operations = [
            operation
            for operation in _list_or_empty(
                full_impact.get("requirement_ops", [])
            )
            if isinstance(operation, dict)
        ]
        operations_by_digest = {
            requirement_operation_digest(
                str(change_name), str(capability_id), operation
            ): operation
            for operation in operations
        }
        mapped_operations: Set[str] = set()
        for refinement_index, refinement in enumerate(
            _list_or_empty(
                full_impact.get("requirement_refinements", [])
            )
        ):
            refinement_path = (
                "{}.requirement_refinements[{}]".format(
                    path, refinement_index
                )
            )
            if not isinstance(refinement, dict):
                continue
            if refinement.get("outline_sha256") != winner_digest:
                reporter.error(
                    "refinement-winner-digest",
                    "{}.outline_sha256".format(refinement_path),
                    "must bind the exact selected outline",
                )
            summary_digest = refinement.get("summary_sha256")
            slot = slots.get(summary_digest)
            if slot is None:
                reporter.error(
                    "cross-domain-refinement-source",
                    "{}.summary_sha256".format(refinement_path),
                    "must identify a source slot in the same change and capability",
                )
                continue
            operation_digest = refinement.get("operation_sha256")
            operation = operations_by_digest.get(operation_digest)
            if operation is None:
                reporter.error(
                    "cross-domain-refinement-operation",
                    "{}.operation_sha256".format(refinement_path),
                    "must identify an operation in the same change and capability",
                )
                continue
            if slot.get("op") != operation.get("op"):
                reporter.error(
                    "refinement-source-op-mismatch",
                    refinement_path,
                    "source slot and full operation must use the same op",
                )
            used_slots[domain][summary_digest] += 1
            if operation_digest in mapped_operations:
                reporter.error(
                    "duplicate-winner-operation-refinement",
                    refinement_path,
                    "winner refinement must map each operation exactly once",
                )
            mapped_operations.add(operation_digest)
        if set(operations_by_digest) != mapped_operations:
            reporter.error(
                "incomplete-winner-operation-refinement",
                "{}.requirement_refinements".format(path),
                "winner refinement must map every full operation exactly once",
            )

    for domain, slots in source_slots.items():
        missing = set(slots) - set(used_slots[domain])
        if missing:
            reporter.error(
                "unused-winner-source-slot",
                "changes.{}.capability_impacts.{}.requirement_refinements".format(
                    domain[0], domain[1]
                ),
                "every selected summary or preserved legacy op slot must refine to at least one operation",
            )
    return len(reporter.issues) == before


def roadmap_expansion_digest(roadmap: Dict[str, Any]) -> str:
    """Digest the final execution-bearing roadmap without circular evidence fields."""
    return _canonical_digest(
        {
            key: value
            for key, value in roadmap.items()
            if key != "selection_evidence"
        }
    )


def revised_expansion_binding(
    roadmap: Dict[str, Any], change: Dict[str, Any]
) -> Dict[str, Any]:
    operation_digests = sorted(
        requirement_operation_digest(
            str(change.get("name")),
            str(impact.get("capability")),
            operation,
        )
        for impact in _list_or_empty(
            change.get("capability_impacts", [])
        )
        if isinstance(impact, dict)
        for operation in _list_or_empty(
            impact.get("requirement_ops", [])
        )
        if isinstance(operation, dict)
    )
    return {
        "roadmap_expansion_sha256": roadmap_expansion_digest(roadmap),
        "change_sha256": _canonical_digest(change),
        "packet_sha256": _canonical_digest(
            {
                "source_set_digest": roadmap.get("source_set_digest"),
                "change": change,
            }
        ),
        "operation_sha256s": operation_digests,
    }


def _forward_capability_from_path(
    relative_path: Any, change_name: str, main: bool = False
) -> Optional[str]:
    if not isinstance(relative_path, str):
        return None
    parts = Path(relative_path).parts
    if main:
        if (
            len(parts) == 4
            and parts[0:2] == ("openspec", "specs")
            and parts[-1] == "spec.md"
        ):
            return parts[2]
        return None
    if (
        len(parts) == 6
        and parts[0:3] == ("openspec", "changes", change_name)
        and parts[3] == "specs"
        and parts[-1] == "spec.md"
    ):
        return parts[4]
    return None


def _forward_operation_keys(parsed: Dict[str, Any]) -> List[Tuple[str, ...]]:
    keys: List[Tuple[str, ...]] = []
    for operation in ("ADDED", "MODIFIED", "REMOVED"):
        keys.extend(
            (operation, str(item.get("name")))
            for item in parsed.get(operation, [])
            if isinstance(item, dict)
        )
    keys.extend(
        (
            "RENAMED",
            str(item.get("from")),
            str(item.get("to")),
        )
        for item in parsed.get("RENAMED", [])
        if isinstance(item, dict)
    )
    return keys


def _expected_operation_key(operation: Dict[str, Any]) -> Tuple[str, ...]:
    name = str(operation.get("op"))
    if name == "RENAMED":
        return (
            name,
            str(operation.get("from")),
            str(operation.get("to")),
        )
    return (name, str(operation.get("requirement")))


def _validate_forward_delta_contract(
    phase: str,
    change_name: str,
    outline_change: Dict[str, Any],
    full_change: Dict[str, Any],
    artifacts: List[Dict[str, Any]],
    reporter: Reporter,
    path: str,
) -> None:
    """Close artifact capability/operation/seed semantics against its change."""

    contract_change = (
        outline_change if phase == "historical-comparison" else full_change
    )
    impacts = {
        impact.get("capability"): impact
        for impact in _list_or_empty(
            contract_change.get("capability_impacts", [])
        )
        if isinstance(impact, dict)
        and isinstance(impact.get("capability"), str)
    }
    delta_by_capability: Dict[str, Dict[str, Any]] = {}
    main_by_capability: Dict[str, Dict[str, Any]] = {}
    for artifact in artifacts:
        kind = artifact.get("kind")
        if kind == "delta-spec":
            capability = _forward_capability_from_path(
                artifact.get("path"), change_name
            )
            target = delta_by_capability
        elif kind == "main-spec":
            capability = _forward_capability_from_path(
                artifact.get("path"), change_name, main=True
            )
            target = main_by_capability
        else:
            continue
        if capability is None:
            continue
        if capability in target:
            reporter.error(
                "forward-test-duplicate-capability-artifact",
                "{}.artifacts".format(path),
                "capability '{}' has more than one {} artifact".format(
                    capability, kind
                ),
            )
        target[capability] = artifact
    if set(delta_by_capability) != set(impacts):
        reporter.error(
            "forward-test-delta-capability-closure",
            "{}.artifacts".format(path),
            "delta capabilities must exactly equal impacted capabilities; expected {}, actual {}".format(
                sorted(impacts), sorted(delta_by_capability)
            ),
        )
    required_main = {
        capability
        for capability, impact in impacts.items()
        if impact.get("capability_effect") in {"evolve", "retire"}
    }
    if set(main_by_capability) != required_main:
        reporter.error(
            "forward-test-main-spec-closure",
            "{}.artifacts".format(path),
            "main-spec capabilities must exactly equal evolved/retired capabilities; expected {}, actual {}".format(
                sorted(required_main), sorted(main_by_capability)
            ),
        )

    seeds_by_capability: Dict[str, Dict[str, Dict[str, Any]]] = {}
    if phase == "revised-expansion":
        artifact_brief = full_change.get("artifact_brief", {})
        if not isinstance(artifact_brief, dict):
            artifact_brief = {}
        seeds_by_capability = {
            spec.get("capability"): {
                seed.get("name"): seed
                for seed in _list_or_empty(
                    spec.get("requirement_seeds", [])
                )
                if isinstance(seed, dict)
                and isinstance(seed.get("name"), str)
            }
            for spec in _list_or_empty(
                artifact_brief.get("specs", [])
            )
            if isinstance(spec, dict)
            and isinstance(spec.get("capability"), str)
        }

    for capability, impact in impacts.items():
        delta_artifact = delta_by_capability.get(capability)
        if not delta_artifact:
            continue
        parsed = parse_delta_spec(str(delta_artifact.get("content", "")))
        for error in parsed["errors"]:
            reporter.error(
                "forward-test-delta-parse",
                "{}.artifacts".format(path),
                "{}: {}".format(capability, error),
            )
        for removed in parsed.get("REMOVED", []):
            if (
                not isinstance(removed, dict)
                or not removed.get("reason")
                or not removed.get("migration")
            ):
                reporter.error(
                    "forward-test-removed-metadata",
                    "{}.artifacts".format(path),
                    "{} REMOVED requirement '{}' must carry non-empty Reason and Migration".format(
                        capability,
                        removed.get("name")
                        if isinstance(removed, dict)
                        else "?",
                    ),
                )
        actual_keys = _forward_operation_keys(parsed)
        if phase == "historical-comparison":
            summaries = [
                item
                for item in _list_or_empty(
                    impact.get("requirement_summaries", [])
                )
                if isinstance(item, dict)
            ]
            if summaries:
                expected_counts = Counter(
                    str(item.get("op")) for item in summaries
                )
                actual_counts = Counter(key[0] for key in actual_keys)
                if actual_counts != expected_counts:
                    reporter.error(
                        "forward-test-historical-operation-closure",
                        "{}.artifacts".format(path),
                        "{} native operation counts must exactly match the preserved outline; expected {}, actual {}".format(
                            capability,
                            dict(expected_counts),
                            dict(actual_counts),
                        ),
                    )
            else:
                declared_types = {
                    str(item)
                    for item in _list_or_empty(
                        impact.get("requirement_ops", [])
                    )
                    if isinstance(item, str)
                }
                actual_types = {key[0] for key in actual_keys}
                missing_types = sorted(declared_types - actual_types)
                undeclared_types = sorted(actual_types - declared_types)
                if missing_types or undeclared_types:
                    reporter.error(
                        "forward-test-historical-operation-closure",
                        "{}.artifacts".format(path),
                        "{} preserved legacy operation types require non-empty fanout with no undeclared types; missing {}, undeclared {}".format(
                            capability,
                            missing_types,
                            undeclared_types,
                        ),
                    )
                parsed_operations = [
                    {
                        "op": operation,
                        "requirement": item.get("name"),
                    }
                    for operation in ("ADDED", "MODIFIED", "REMOVED")
                    for item in parsed.get(operation, [])
                    if isinstance(item, dict)
                ]
                parsed_operations.extend(
                    {
                        "op": "RENAMED",
                        "from": item.get("from"),
                        "to": item.get("to"),
                    }
                    for item in parsed.get("RENAMED", [])
                    if isinstance(item, dict)
                )
                for conflict in requirement_operation_conflicts(
                    parsed_operations
                ):
                    reporter.error(
                        "forward-test-historical-identity-closure",
                        "{}.artifacts".format(path),
                        "{} legacy artifact identity conflict: {}".format(
                            capability, conflict["message"]
                        ),
                    )
            continue

        operations = [
            operation
            for operation in _list_or_empty(
                impact.get("requirement_ops", [])
            )
            if isinstance(operation, dict)
        ]
        for conflict in requirement_operation_conflicts(operations):
            reporter.error(
                "forward-test-requirement-operation-conflict",
                "{}.artifacts".format(path),
                "{} roadmap operation sequence is invalid: {}".format(
                    capability, conflict["message"]
                ),
            )
        expected_keys = [
            _expected_operation_key(operation) for operation in operations
        ]
        if Counter(actual_keys) != Counter(expected_keys):
            reporter.error(
                "forward-test-operation-closure",
                "{}.artifacts".format(path),
                "{} operations must exactly match the full change; expected {}, actual {}".format(
                    capability, expected_keys, actual_keys
                ),
            )
        parsed_by_key = {
            key: block
            for operation in ("ADDED", "MODIFIED")
            for block in parsed.get(operation, [])
            if isinstance(block, dict)
            for key in [(operation, str(block.get("name")))]
        }
        parsed_removed_by_name = {
            str(block.get("name")): block
            for block in parsed.get("REMOVED", [])
            if isinstance(block, dict)
        }
        main_requirements: Dict[str, Dict[str, Any]] = {}
        main_artifact = main_by_capability.get(capability)
        if main_artifact:
            parsed_main = parse_main_spec(
                str(main_artifact.get("content", ""))
            )
            for error in parsed_main["errors"]:
                reporter.error(
                    "forward-test-main-spec-parse",
                    "{}.artifacts".format(path),
                    "{}: {}".format(capability, error),
                )
            main_requirements = {
                requirement["name"]: requirement
                for requirement in parsed_main["requirements"]
            }
        seeds = seeds_by_capability.get(capability, {})
        modified_targets = {
            operation.get("requirement")
            for operation in operations
            if operation.get("op") == "MODIFIED"
        }
        rename_sources_by_target = {
            operation.get("to"): operation.get("from")
            for operation in operations
            if operation.get("op") == "RENAMED"
        }
        for operation in operations:
            operation_name = operation.get("op")
            target = operation_target(operation)
            if operation_name in {"ADDED", "MODIFIED"}:
                block = parsed_by_key.get(
                    (str(operation_name), str(target))
                )
            elif operation_name == "RENAMED":
                block = main_requirements.get(str(operation.get("from")))
            else:
                block = None
            rename_then_modified = (
                operation_name == "RENAMED"
                and target in modified_targets
            )
            if (
                operation_name in {"ADDED", "MODIFIED", "RENAMED"}
                and not rename_then_modified
            ):
                seed = seeds.get(target)
                if not isinstance(seed, dict) or not isinstance(block, dict):
                    reporter.error(
                        "forward-test-seed-operation-closure",
                        "{}.artifacts".format(path),
                        "{} / {} must bind one seed and one requirement body".format(
                            capability, target
                        ),
                    )
                    continue
                if normalize_contract_text(
                    str(block.get("body", ""))
                ) != normalize_contract_text(
                    str(seed.get("behavior", ""))
                ):
                    reporter.error(
                        "forward-test-seed-behavior",
                        "{}.artifacts".format(path),
                        "{} / {} requirement body must equal the normalized seed behavior".format(
                            capability, target
                        ),
                    )
                obligations = seed.get("scenario_obligations", [])
                if block.get("scenarios") != obligations:
                    reporter.error(
                        "forward-test-scenario-closure",
                        "{}.artifacts".format(path),
                        "{} / {} Scenario titles must exactly equal the seed obligations".format(
                            capability, target
                        ),
                    )
            if operation_name == "ADDED" and target in main_requirements:
                reporter.error(
                    "forward-test-base-operation-conflict",
                    "{}.artifacts".format(path),
                    "{} ADDED requirement already exists in the main spec".format(
                        target
                    ),
                )
            if operation_name == "REMOVED":
                removed_block = parsed_removed_by_name.get(
                    str(operation.get("requirement"))
                )
                if (
                    not isinstance(removed_block, dict)
                    or removed_block.get("reason")
                    != operation.get("reason")
                    or removed_block.get("migration")
                    != operation.get("migration")
                ):
                    reporter.error(
                        "forward-test-removed-contract",
                        "{}.artifacts".format(path),
                        "REMOVED Reason/Migration must exactly match the roadmap operation",
                    )
            base_requirement = (
                operation.get("from")
                if operation_name == "RENAMED"
                else rename_sources_by_target.get(target, target)
                if operation_name == "MODIFIED"
                else operation.get("requirement")
                if operation_name == "REMOVED"
                else target
            )
            if (
                operation_name in {"MODIFIED", "REMOVED", "RENAMED"}
                and str(base_requirement) not in main_requirements
            ):
                reporter.error(
                    "forward-test-base-requirement-missing",
                    "{}.artifacts".format(path),
                    "{} operation target is absent from the main spec".format(
                        operation_name
                    ),
                )


def _forward_archive_contract(
    phase: str,
    outline: Dict[str, Any],
    outline_change: Dict[str, Any],
    full_change: Dict[str, Any],
    roadmap: Dict[str, Any],
) -> Dict[str, Any]:
    change = (
        outline_change if phase == "historical-comparison" else full_change
    )
    effects = {
        impact.get("capability"): impact.get("capability_effect")
        for impact in change.get("capability_impacts", [])
        if isinstance(impact, dict)
        and isinstance(impact.get("capability"), str)
    }
    capability_source = (
        outline.get("capabilities", [])
        if phase == "historical-comparison"
        else roadmap.get("capabilities", [])
    )
    purposes = {
        capability.get("id"): capability.get("purpose")
        for capability in capability_source
        if isinstance(capability, dict)
        and capability.get("id") in effects
    }
    return {
        "capability_effects": effects,
        "purpose_seeds": purposes,
    }


def validate_forward_tests(
    forward_tests: Any,
    required_historical_candidates: Set[str],
    selected_candidate: str,
    outline_by_id: Dict[str, Dict[str, Any]],
    source_index: Dict[str, Any],
    roadmap: Dict[str, Any],
    reporter: Reporter,
    replay: bool = False,
) -> bool:
    """Validate replayable root/middle/high-risk OpenSpec forward-test evidence."""
    before = len(reporter.issues)
    _, source_sections = _index_maps(source_index)
    entries = _as_list(
        forward_tests, reporter, "selection_evidence.forward_tests"
    )
    entries_by_phase: Dict[
        str, Dict[str, Dict[str, Dict[str, Any]]]
    ] = {
        "historical-comparison": {},
        "revised-expansion": {},
    }
    full_changes = {
        change.get("name"): change
        for change in roadmap.get("changes", [])
        if isinstance(change, dict)
    }
    for index, entry in enumerate(entries):
        path = "selection_evidence.forward_tests[{}]".format(index)
        if not isinstance(entry, dict):
            reporter.error("type", path, "must be an object")
            continue
        _reject_unknown(
            entry,
            {
                "phase",
                "anonymous_id",
                "role",
                "change",
                "outline_sha256",
                "expansion_binding",
                "artifacts",
                "artifact_set_sha256",
                "validation",
                "archive_replay",
                "source_fidelity",
                "evidence_sha256",
            },
            reporter,
            path,
        )
        phase = _require_text(entry, "phase", reporter, path)
        if phase not in entries_by_phase:
            reporter.error(
                "invalid-forward-test-phase",
                "{}.phase".format(path),
                "must be historical-comparison or revised-expansion",
            )
            phase = "historical-comparison"
        anonymous_id = _require_text(
            entry, "anonymous_id", reporter, path
        )
        role = _require_text(entry, "role", reporter, path)
        change_name = _require_text(entry, "change", reporter, path)
        if anonymous_id not in outline_by_id:
            reporter.error(
                "unknown-forward-test-candidate",
                "{}.anonymous_id".format(path),
                anonymous_id,
            )
            continue
        if role not in FORWARD_TEST_ROLES:
            reporter.error(
                "invalid-forward-test-role",
                "{}.role".format(path),
                str(role),
            )
        candidate_roles = entries_by_phase[phase].setdefault(
            anonymous_id, {}
        )
        if role in candidate_roles:
            reporter.error(
                "duplicate-forward-test-role",
                path,
                "{} / {} already has role '{}'".format(
                    phase, anonymous_id, role
                ),
            )
        candidate_roles[role] = entry
        outline = outline_by_id[anonymous_id]
        expected_outline_digest = _canonical_digest(outline)
        if entry.get("outline_sha256") != expected_outline_digest:
            reporter.error(
                "forward-test-outline-digest",
                "{}.outline_sha256".format(path),
                "must bind the preserved candidate outline",
            )
        outline_changes = {
            item.get("name"): item
            for item in outline.get("changes", [])
            if isinstance(item, dict)
        }
        outline_change = outline_changes.get(change_name)
        full_change = full_changes.get(change_name)
        if phase == "historical-comparison" and outline_change is None:
            reporter.error(
                "unknown-forward-test-change",
                "{}.change".format(path),
                "change must belong to the candidate outline",
            )
            outline_change = {}
        if phase == "revised-expansion" and full_change is None:
            reporter.error(
                "unknown-revised-forward-test-change",
                "{}.change".format(path),
                "revised evidence change must belong to the final full roadmap",
            )
            full_change = {}
        if (
            phase == "revised-expansion"
            and anonymous_id != selected_candidate
        ):
            reporter.error(
                "revised-forward-test-candidate",
                "{}.anonymous_id".format(path),
                "revised-expansion evidence is only valid for the selected candidate",
            )
        if (
            phase == "historical-comparison"
            and outline.get("schema_version") == OUTLINE_SCHEMA_VERSION
        ):
            expected_role_changes = [
                item.get("name")
                for item in outline.get("changes", [])
                if isinstance(item, dict)
                and role in item.get("forward_test_roles", [])
            ]
            if expected_role_changes != [change_name]:
                reporter.error(
                    "forward-test-role-target",
                    "{}.change".format(path),
                    "must match the candidate's unique '{}' representative".format(
                        role
                    ),
                )
        if phase == "revised-expansion":
            expected_role_changes = [
                item.get("name")
                for item in roadmap.get("changes", [])
                if isinstance(item, dict)
                and role in item.get("forward_test_roles", [])
            ]
            if expected_role_changes != [change_name]:
                reporter.error(
                    "revised-forward-test-role-target",
                    "{}.change".format(path),
                    "must match the final roadmap's unique '{}' representative".format(
                        role
                    ),
                )
            expected_binding = (
                revised_expansion_binding(roadmap, full_change)
                if full_change
                else {}
            )
            if entry.get("expansion_binding") != expected_binding:
                reporter.error(
                    "revised-expansion-binding",
                    "{}.expansion_binding".format(path),
                    "must bind the final roadmap, full change packet, and atomic operation digests",
                )
        elif entry.get("expansion_binding") is not None:
            reporter.error(
                "historical-expansion-binding",
                "{}.expansion_binding".format(path),
                "historical-comparison evidence must use null",
            )

        artifacts = _as_list(
            entry.get("artifacts"),
            reporter,
            "{}.artifacts".format(path),
        )
        artifact_kinds: List[str] = []
        artifact_paths: List[str] = []
        valid_artifacts: List[Dict[str, Any]] = []
        for artifact_index, artifact in enumerate(artifacts):
            artifact_path = "{}.artifacts[{}]".format(
                path, artifact_index
            )
            if not isinstance(artifact, dict):
                reporter.error("type", artifact_path, "must be an object")
                continue
            _reject_unknown(
                artifact,
                {"kind", "path", "content", "content_sha256"},
                reporter,
                artifact_path,
            )
            kind = _require_text(
                artifact, "kind", reporter, artifact_path
            )
            artifact_kinds.append(kind)
            if kind not in FORWARD_TEST_ARTIFACT_KINDS:
                reporter.error(
                    "forward-test-artifact-kind",
                    "{}.kind".format(artifact_path),
                    str(kind),
                )
            relative_path = _require_text(
                artifact, "path", reporter, artifact_path
            )
            artifact_paths.append(relative_path)
            change_prefix = "openspec/changes/{}/".format(change_name)
            if (
                relative_path.startswith("/")
                or ".." in Path(relative_path).parts
                or (
                    not relative_path.startswith(change_prefix)
                    and not (
                        kind == "workspace-config"
                        and relative_path == "openspec/config.yaml"
                    )
                    and not (
                        kind == "main-spec"
                        and relative_path.startswith("openspec/specs/")
                        and relative_path.endswith("/spec.md")
                    )
                )
            ):
                reporter.error(
                    "forward-test-artifact-path",
                    "{}.path".format(artifact_path),
                    "must be a safe declared OpenSpec workspace path",
                )
            expected_singleton_paths = {
                "proposal": change_prefix + "proposal.md",
                "design": change_prefix + "design.md",
                "tasks": change_prefix + "tasks.md",
                "change-config": change_prefix + ".openspec.yaml",
                "workspace-config": "openspec/config.yaml",
            }
            if (
                kind in expected_singleton_paths
                and relative_path != expected_singleton_paths[kind]
            ):
                reporter.error(
                    "forward-test-artifact-materialization-path",
                    "{}.path".format(artifact_path),
                    "{} must use '{}'".format(
                        kind, expected_singleton_paths[kind]
                    ),
                )
            if kind == "delta-spec" and not (
                relative_path.startswith(change_prefix + "specs/")
                and relative_path.endswith("/spec.md")
                and len(Path(relative_path).parts) == 6
            ):
                reporter.error(
                    "forward-test-delta-spec-path",
                    "{}.path".format(artifact_path),
                    "delta-spec must preserve openspec/changes/<change>/specs/<capability>/spec.md",
                )
            if kind == "main-spec" and not (
                relative_path.startswith("openspec/specs/")
                and relative_path.endswith("/spec.md")
                and len(Path(relative_path).parts) == 4
            ):
                reporter.error(
                    "forward-test-main-spec-path",
                    "{}.path".format(artifact_path),
                    "main-spec must preserve openspec/specs/<capability>/spec.md",
                )
            _require_text(artifact, "content", reporter, artifact_path)
            content = (
                artifact.get("content")
                if isinstance(artifact.get("content"), str)
                else ""
            )
            if artifact.get("content_sha256") != _content_sha256(
                content
            ):
                reporter.error(
                    "forward-test-artifact-digest",
                    "{}.content_sha256".format(artifact_path),
                    "must bind the exact artifact content",
                )
            valid_artifacts.append(artifact)
        kind_counts = Counter(artifact_kinds)
        if any(
            kind_counts[kind] != 1
            for kind in FORWARD_TEST_SINGLETON_ARTIFACT_KINDS
        ) or kind_counts["delta-spec"] < 1:
            reporter.error(
                "forward-test-artifact-completeness",
                "{}.artifacts".format(path),
                "must contain one proposal/design/tasks/change-config/workspace-config and at least one file-grained delta-spec",
            )
        if len(artifact_paths) != len(set(artifact_paths)):
            reporter.error(
                "duplicate-forward-test-artifact-path",
                "{}.artifacts".format(path),
                "artifact paths must be unique",
            )
        expected_artifact_set = _forward_artifact_set_digest(
            valid_artifacts
        )
        if entry.get("artifact_set_sha256") != expected_artifact_set:
            reporter.error(
                "forward-test-artifact-set-digest",
                "{}.artifact_set_sha256".format(path),
                "must bind every replayable artifact path and content digest",
            )
        _validate_forward_delta_contract(
            phase,
            change_name,
            outline_change if isinstance(outline_change, dict) else {},
            full_change if isinstance(full_change, dict) else {},
            valid_artifacts,
            reporter,
            path,
        )
        archive_contract = _forward_archive_contract(
            phase,
            outline,
            outline_change if isinstance(outline_change, dict) else {},
            full_change if isinstance(full_change, dict) else {},
            roadmap,
        )
        try:
            expected_post_state_sha = expected_forward_post_state_sha256(
                valid_artifacts,
                change_name,
                archive_contract,
            )
        except (OpenSpecExecutionError, ValueError) as error:
            expected_post_state_sha = ""
            reporter.error(
                "forward-test-expected-post-state",
                "{}.archive_replay".format(path),
                str(error),
            )
        archive_replay = entry.get("archive_replay")
        archive_path = "{}.archive_replay".format(path)
        if not isinstance(archive_replay, dict):
            reporter.error("type", archive_path, "must be an object")
            archive_replay = {}
        _reject_unknown(
            archive_replay,
            {
                "status",
                "command",
                "post_validation_command",
                "purpose_remediation_required",
                "purpose_remediation",
                "raw_archive_post_state_sha256",
                "raw_archive_closed_world_sha256",
                "remediated_closed_world_sha256",
                "expected_post_state_sha256",
            },
            reporter,
            archive_path,
        )
        if archive_replay.get("status") != "PASS":
            reporter.error(
                "forward-test-archive-status",
                "{}.status".format(archive_path),
                "must be PASS and is independently replayed in strict validation",
            )
        if archive_replay.get("command") != [
            "openspec",
            "archive",
            change_name,
            "-y",
            "--json",
        ]:
            reporter.error(
                "forward-test-archive-command",
                "{}.command".format(archive_path),
                "must record the fixed archive replay command",
            )
        if archive_replay.get("post_validation_command") != [
            "openspec",
            "validate",
            "--specs",
            "--strict",
            "--json",
        ]:
            reporter.error(
                "forward-test-post-spec-command",
                "{}.post_validation_command".format(archive_path),
                "must record the fixed post-archive strict spec command",
            )
        expected_remediation = sorted(
            capability
            for capability, effect in archive_contract[
                "capability_effects"
            ].items()
            if effect == "introduce"
        )
        if (
            archive_replay.get("purpose_remediation_required")
            != expected_remediation
        ):
            reporter.error(
                "forward-test-purpose-remediation",
                "{}.purpose_remediation_required".format(archive_path),
                "must list exactly the introduced capabilities whose tool-generated Purpose is remediated from roadmap purpose seeds",
            )
        remediation_records = archive_replay.get(
            "purpose_remediation"
        )
        if not isinstance(remediation_records, list) or [
            record.get("capability")
            for record in remediation_records
            if isinstance(record, dict)
        ] != expected_remediation:
            reporter.error(
                "forward-test-purpose-remediation-records",
                "{}.purpose_remediation".format(archive_path),
                "must contain one ordered auditable remediation record per introduced capability",
            )
        else:
            for record_index, record in enumerate(remediation_records):
                if not isinstance(record, dict) or set(record) != {
                    "capability",
                    "path",
                    "action",
                    "input_sha256",
                    "purpose_seed_sha256",
                    "output_sha256",
                }:
                    reporter.error(
                        "forward-test-purpose-remediation-record",
                        "{}.purpose_remediation[{}]".format(
                            archive_path, record_index
                        ),
                        "record fields must exactly describe the Purpose patch and input/output hashes",
                    )
                    continue
                if (
                    record.get("action")
                    != "replace-tool-generated-purpose"
                    or record.get("path")
                    != "openspec/specs/{}/spec.md".format(
                        record.get("capability")
                    )
                    or any(
                        not isinstance(record.get(field), str)
                        or not re.fullmatch(
                            r"[0-9a-f]{64}", record[field]
                        )
                        for field in (
                            "input_sha256",
                            "purpose_seed_sha256",
                            "output_sha256",
                        )
                    )
                ):
                    reporter.error(
                        "forward-test-purpose-remediation-record",
                        "{}.purpose_remediation[{}]".format(
                            archive_path, record_index
                        ),
                        "record action/path/digests are invalid",
                    )
        for digest_field in (
            "raw_archive_post_state_sha256",
            "raw_archive_closed_world_sha256",
            "remediated_closed_world_sha256",
        ):
            if not re.fullmatch(
                r"[0-9a-f]{64}",
                str(archive_replay.get(digest_field, "")),
            ):
                reporter.error(
                    "forward-test-archive-state-digest",
                    "{}.{}".format(archive_path, digest_field),
                    "must bind the raw/remediated closed-world archive state",
                )
        if (
            archive_replay.get("expected_post_state_sha256")
            != expected_post_state_sha
        ):
            reporter.error(
                "forward-test-post-state-digest",
                "{}.expected_post_state_sha256".format(archive_path),
                "must bind the exact independently computed post-archive state",
            )

        validation = entry.get("validation")
        validation_path = "{}.validation".format(path)
        if not isinstance(validation, dict):
            reporter.error("type", validation_path, "must be an object")
            validation = {}
        _reject_unknown(
            validation,
            {
                "status",
                "command",
                "artifact_set_sha256",
                "raw_report_json",
                "raw_report_sha256",
            },
            reporter,
            validation_path,
        )
        if validation.get("status") != "PASS":
            reporter.error(
                "forward-test-validation-status",
                "{}.status".format(validation_path),
                "must be PASS",
            )
        expected_command = [
            "openspec",
            "validate",
            change_name,
            "--strict",
            "--json",
        ]
        if validation.get("command") != expected_command:
            reporter.error(
                "forward-test-validation-command",
                "{}.command".format(validation_path),
                "must record {}".format(" ".join(expected_command)),
            )
        if validation.get("artifact_set_sha256") != expected_artifact_set:
            reporter.error(
                "forward-test-validation-artifact-set",
                "{}.artifact_set_sha256".format(validation_path),
                "must bind the tested artifact set",
            )
        raw_report = validation.get("raw_report_json")
        if not isinstance(raw_report, str) or not raw_report.strip():
            reporter.error(
                "forward-test-validation-raw-report",
                "{}.raw_report_json".format(validation_path),
                "must preserve the non-empty raw OpenSpec JSON output",
            )
            raw_report = ""
        if (
            validation.get("raw_report_sha256")
            != _content_sha256(raw_report)
        ):
            reporter.error(
                "forward-test-validation-report-digest",
                "{}.raw_report_sha256".format(validation_path),
                "must bind the exact raw CLI output bytes",
            )
        try:
            parsed_report = json.loads(raw_report)
        except json.JSONDecodeError:
            parsed_report = None
        if not isinstance(parsed_report, dict):
            reporter.error(
                "forward-test-validation-report-json",
                "{}.raw_report_json".format(validation_path),
                "must parse as one JSON object",
            )
        else:
            report_items = parsed_report.get("items")
            totals = (
                parsed_report.get("summary", {})
                .get("totals", {})
                if isinstance(parsed_report.get("summary"), dict)
                else {}
            )
            valid_target_items = (
                isinstance(report_items, list)
                and len(report_items) == 1
                and isinstance(report_items[0], dict)
                and report_items[0].get("id") == change_name
                and report_items[0].get("valid") is True
                and report_items[0].get("issues") == []
            )
            valid_totals = (
                isinstance(totals, dict)
                and totals.get("items") == 1
                and totals.get("passed") == 1
                and totals.get("failed") == 0
            )
            if not valid_target_items or not valid_totals:
                reporter.error(
                    "forward-test-validation-report",
                    "{}.raw_report_json".format(validation_path),
                    "raw OpenSpec JSON must contain exactly the target change with valid=true/issues=[] and totals 1 passed, 0 failed",
                )
        if replay:
            try:
                replayed = replay_forward_workspace(
                    valid_artifacts,
                    expected_artifact_set,
                    change_name,
                    str(roadmap.get("openspec", {}).get("version", "")),
                    archive_contract,
                )
            except (OpenSpecExecutionError, OSError, ValueError) as error:
                reporter.error(
                    "forward-test-replay-failed",
                    validation_path,
                    str(error),
                )
            else:
                if (
                    isinstance(parsed_report, dict)
                    and semantic_report(
                        replayed["change_validation"]["report"]
                    )
                    != semantic_report(parsed_report)
                ):
                    reporter.error(
                        "forward-test-replay-report-mismatch",
                        "{}.raw_report_json".format(validation_path),
                        "saved report differs semantically from a fresh fixed-command replay after removing only duration/root fields",
                    )
                if (
                    archive_replay.get("expected_post_state_sha256")
                    != replayed["expected_post_state_sha256"]
                    or archive_replay.get(
                        "purpose_remediation_required"
                    )
                    != list(replayed["purpose_remediation_required"])
                    or archive_replay.get("purpose_remediation")
                    != list(replayed["purpose_remediation"])
                    or archive_replay.get(
                        "raw_archive_post_state_sha256"
                    )
                    != replayed["raw_archive_post_state_sha256"]
                    or archive_replay.get(
                        "raw_archive_closed_world_sha256"
                    )
                    != replayed["raw_archive_closed_world_sha256"]
                    or archive_replay.get(
                        "remediated_closed_world_sha256"
                    )
                    != replayed["remediated_closed_world_sha256"]
                ):
                    reporter.error(
                        "forward-test-archive-replay-mismatch",
                        archive_path,
                        "fresh archive replay does not match the saved post-state/remediation contract",
                    )

        fidelity = entry.get("source_fidelity")
        fidelity_path = "{}.source_fidelity".format(path)
        if not isinstance(fidelity, dict):
            reporter.error("type", fidelity_path, "must be an object")
            fidelity = {}
        _reject_unknown(
            fidelity,
            {"status", "checked_sections", "checked_sections_sha256"},
            reporter,
            fidelity_path,
        )
        if fidelity.get("status") != "PASS":
            reporter.error(
                "forward-test-source-fidelity-status",
                "{}.status".format(fidelity_path),
                "must be PASS",
            )
        checked_sections = _as_list(
            fidelity.get("checked_sections"),
            reporter,
            "{}.checked_sections".format(fidelity_path),
        )
        checked_ids: List[str] = []
        for checked_index, checked in enumerate(checked_sections):
            checked_path = "{}.checked_sections[{}]".format(
                fidelity_path, checked_index
            )
            if not isinstance(checked, dict):
                reporter.error("type", checked_path, "must be an object")
                continue
            _reject_unknown(
                checked,
                {"section_id", "content_sha256"},
                reporter,
                checked_path,
            )
            section_id = _require_text(
                checked, "section_id", reporter, checked_path
            )
            checked_ids.append(section_id)
            indexed = source_sections.get(section_id)
            if indexed is None:
                reporter.error(
                    "unknown-forward-test-section",
                    "{}.section_id".format(checked_path),
                    section_id,
                )
            elif checked.get("content_sha256") != indexed[1].get(
                "content_sha256"
            ):
                reporter.error(
                    "forward-test-source-digest",
                    "{}.content_sha256".format(checked_path),
                    "must match the indexed source section",
                )
        if phase == "historical-comparison":
            outline_evidence = outline_change.get(
                "evidence_sections", []
            )
            if not isinstance(outline_evidence, list):
                outline_evidence = []
            expected_sections = {
                item
                for item in outline_evidence
                if isinstance(item, str)
            }
        else:
            expected_sections: Set[str] = set()
            if isinstance(full_change, dict):
                _section_ids(
                    full_change.get("artifact_brief", {}),
                    expected_sections,
                )
        if (
            set(checked_ids) != expected_sections
            or len(checked_ids) != len(set(checked_ids))
        ):
            reporter.error(
                "forward-test-source-fidelity-coverage",
                "{}.checked_sections".format(fidelity_path),
                "must check every representative change evidence section exactly once",
            )
        expected_checked_digest = _checked_sections_digest(
            [
                item
                for item in checked_sections
                if isinstance(item, dict)
            ]
        )
        if (
            fidelity.get("checked_sections_sha256")
            != expected_checked_digest
        ):
            reporter.error(
                "forward-test-source-fidelity-digest",
                "{}.checked_sections_sha256".format(fidelity_path),
                "must bind the exact checked source section set",
            )
        if entry.get("evidence_sha256") != _forward_test_digest(entry):
            reporter.error(
                "forward-test-evidence-digest",
                "{}.evidence_sha256".format(path),
                "must bind the complete forward-test evidence entry",
            )

    for candidate_id in required_historical_candidates:
        role_entries = entries_by_phase[
            "historical-comparison"
        ].get(candidate_id, {})
        if set(role_entries) != FORWARD_TEST_ROLES:
            reporter.error(
                "incomplete-forward-test-roles",
                "selection_evidence.forward_tests",
                "historical candidate '{}' requires root, middle, and high-risk evidence".format(
                    candidate_id
                ),
            )
    revised_roles = entries_by_phase["revised-expansion"].get(
        selected_candidate, {}
    )
    if set(revised_roles) != FORWARD_TEST_ROLES:
        reporter.error(
            "incomplete-revised-forward-test-roles",
            "selection_evidence.forward_tests",
            "selected candidate requires revised-expansion root, middle, and high-risk evidence",
        )
    unexpected_historical = (
        set(entries_by_phase["historical-comparison"])
        - required_historical_candidates
    )
    if unexpected_historical:
        reporter.error(
            "unexpected-historical-forward-test-candidate",
            "selection_evidence.forward_tests",
            "historical evidence is only allowed for required candidates: {}".format(
                ", ".join(sorted(unexpected_historical))
            ),
        )
    unexpected_revised = set(
        entries_by_phase["revised-expansion"]
    ) - {selected_candidate}
    if unexpected_revised:
        reporter.error(
            "unexpected-revised-forward-test-candidate",
            "selection_evidence.forward_tests",
            "revised evidence is only allowed for the selected candidate",
        )
    return len(reporter.issues) == before


def validate_forward_test_evaluation(
    evaluation: Any,
    forward_tests: Any,
    required_historical_candidates: Set[str],
    selected_candidate: str,
    reporter: Reporter,
) -> bool:
    """Lock the decision using independent quality verdicts over exact evidence."""
    before = len(reporter.issues)
    path = "selection_evidence.forward_test_evaluation"
    if not isinstance(evaluation, dict):
        reporter.error("type", path, "must be an object")
        return False
    _reject_unknown(
        evaluation,
        {
            "required_historical_candidates",
            "results",
            "selected_candidate",
            "selection_lock",
            "selection_rationale",
            "evaluation_sha256",
        },
        reporter,
        path,
    )
    candidates = _as_list(
        evaluation.get("required_historical_candidates"),
        reporter,
        "{}.required_historical_candidates".format(path),
    )
    if (
        candidates != sorted(required_historical_candidates)
        or len(candidates) != len(set(candidates))
    ):
        reporter.error(
            "forward-test-evaluation-candidates",
            "{}.required_historical_candidates".format(path),
            "must equal the historical candidates required by the score-gap rule",
        )
    evidence_by_key = {
        (
            entry.get("phase"),
            entry.get("anonymous_id"),
            entry.get("role"),
        ): entry.get("evidence_sha256")
        for entry in (
            forward_tests if isinstance(forward_tests, list) else []
        )
        if isinstance(entry, dict)
    }
    expected_keys = {
        ("historical-comparison", candidate_id, role)
        for candidate_id in required_historical_candidates
        for role in FORWARD_TEST_ROLES
    } | {
        ("revised-expansion", selected_candidate, role)
        for role in FORWARD_TEST_ROLES
    }
    seen_keys: Set[Tuple[str, str, str]] = set()
    selected_quality_failures: List[Tuple[str, str]] = []
    for result_index, result in enumerate(
        _as_list(
            evaluation.get("results"),
            reporter,
            "{}.results".format(path),
        )
    ):
        result_path = "{}.results[{}]".format(path, result_index)
        if not isinstance(result, dict):
            reporter.error("type", result_path, "must be an object")
            continue
        _reject_unknown(
            result,
            {
                "phase",
                "anonymous_id",
                "role",
                "evidence_sha256",
                "strict_status",
                "independent_quality_status",
                "rationale",
                "result_sha256",
            },
            reporter,
            result_path,
        )
        phase = _require_text(result, "phase", reporter, result_path)
        anonymous_id = _require_text(
            result, "anonymous_id", reporter, result_path
        )
        role = _require_text(result, "role", reporter, result_path)
        key = (phase, anonymous_id, role)
        if key in seen_keys:
            reporter.error(
                "duplicate-forward-test-evaluation-result",
                result_path,
                "{} / {} / {}".format(*key),
            )
        seen_keys.add(key)
        if key not in expected_keys:
            reporter.error(
                "unexpected-forward-test-evaluation-result",
                result_path,
                "{} / {} / {}".format(*key),
            )
        if result.get("evidence_sha256") != evidence_by_key.get(key):
            reporter.error(
                "forward-test-evaluation-evidence",
                "{}.evidence_sha256".format(result_path),
                "must bind the exact phase/candidate/role evidence entry",
            )
        if result.get("strict_status") != "PASS":
            reporter.error(
                "forward-test-evaluation-strict-status",
                "{}.strict_status".format(result_path),
                "all preserved OpenSpec strict validations must remain PASS",
            )
        quality_status = result.get("independent_quality_status")
        if quality_status not in {"PASS", "FAIL"}:
            reporter.error(
                "forward-test-independent-quality-status",
                "{}.independent_quality_status".format(result_path),
                "must be PASS or FAIL",
            )
        if (
            phase == "revised-expansion"
            and anonymous_id == selected_candidate
            and quality_status != "PASS"
        ):
            selected_quality_failures.append((phase, role))
        _require_text(result, "rationale", reporter, result_path)
        expected_result_digest = _canonical_digest(
            {
                key_name: value
                for key_name, value in result.items()
                if key_name != "result_sha256"
            }
        )
        if result.get("result_sha256") != expected_result_digest:
            reporter.error(
                "forward-test-evaluation-result-digest",
                "{}.result_sha256".format(result_path),
                "must content-address the independent verdict",
            )
    if seen_keys != expected_keys:
        reporter.error(
            "forward-test-evaluation-closure",
            "{}.results".format(path),
            "must evaluate every required historical and revised evidence entry exactly once",
        )
    if selected_quality_failures:
        reporter.error(
            "selected-forward-test-quality-failure",
            "{}.results".format(path),
            "selected candidate must independently PASS all revised-expansion roles",
        )
    if evaluation.get("selected_candidate") != selected_candidate:
        reporter.error(
            "forward-test-evaluation-winner",
            "{}.selected_candidate".format(path),
            "must match the final selected candidate",
        )
    if evaluation.get("selection_lock") != "confirmed":
        reporter.error(
            "forward-test-selection-lock",
            "{}.selection_lock".format(path),
            "must be confirmed; otherwise update evaluation and winner",
        )
    _require_text(
        evaluation, "selection_rationale", reporter, path
    )
    expected_evaluation_digest = _canonical_digest(
        {
            key: value
            for key, value in evaluation.items()
            if key != "evaluation_sha256"
        }
    )
    if evaluation.get("evaluation_sha256") != expected_evaluation_digest:
        reporter.error(
            "forward-test-evaluation-digest",
            "{}.evaluation_sha256".format(path),
            "must bind the final independent comparison and selection lock",
        )
    return len(reporter.issues) == before


def validate_preserved_legacy_outlines(
    records: Any,
    outline_by_id: Dict[str, Dict[str, Any]],
    reporter: Reporter,
) -> bool:
    """Preserve the exact UTF-8 bytes of every embedded legacy v1 outline."""
    before = len(reporter.issues)
    path = "selection_evidence.preserved_legacy_outlines"
    entries = _as_list(records, reporter, path)
    expected_ids = {
        anonymous_id
        for anonymous_id, outline in outline_by_id.items()
        if outline.get("schema_version") == LEGACY_OUTLINE_SCHEMA_VERSION
    }
    seen: Set[str] = set()
    for index, entry in enumerate(entries):
        entry_path = "{}[{}]".format(path, index)
        if not isinstance(entry, dict):
            reporter.error("type", entry_path, "must be an object")
            continue
        _reject_unknown(
            entry,
            {
                "anonymous_id",
                "outline_sha256",
                "encoding",
                "bytes_base64",
                "bytes_sha256",
            },
            reporter,
            entry_path,
        )
        anonymous_id = _require_text(
            entry, "anonymous_id", reporter, entry_path
        )
        if anonymous_id in seen:
            reporter.error(
                "duplicate-preserved-legacy-outline",
                "{}.anonymous_id".format(entry_path),
                anonymous_id,
            )
        seen.add(anonymous_id)
        outline = outline_by_id.get(anonymous_id)
        if (
            outline is None
            or outline.get("schema_version")
            != LEGACY_OUTLINE_SCHEMA_VERSION
        ):
            reporter.error(
                "unexpected-preserved-legacy-outline",
                "{}.anonymous_id".format(entry_path),
                anonymous_id,
            )
            continue
        if entry.get("outline_sha256") != _canonical_digest(outline):
            reporter.error(
                "preserved-legacy-outline-digest",
                "{}.outline_sha256".format(entry_path),
                "must bind the exact parsed legacy outline",
            )
        if entry.get("encoding") != "utf-8":
            reporter.error(
                "preserved-legacy-outline-encoding",
                "{}.encoding".format(entry_path),
                "must be utf-8",
            )
        raw_base64 = entry.get("bytes_base64")
        try:
            raw = base64.b64decode(
                raw_base64, validate=True
            ) if isinstance(raw_base64, str) else b""
        except (ValueError, TypeError):
            raw = b""
        if not raw:
            reporter.error(
                "preserved-legacy-outline-bytes",
                "{}.bytes_base64".format(entry_path),
                "must contain the original non-empty JSON bytes",
            )
            continue
        if entry.get("bytes_sha256") != hashlib.sha256(raw).hexdigest():
            reporter.error(
                "preserved-legacy-outline-byte-digest",
                "{}.bytes_sha256".format(entry_path),
                "must bind the original outline bytes",
            )
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as error:
            reporter.error(
                "preserved-legacy-outline-json",
                "{}.bytes_base64".format(entry_path),
                str(error),
            )
            continue
        if decoded != outline:
            reporter.error(
                "preserved-legacy-outline-content",
                "{}.bytes_base64".format(entry_path),
                "original bytes must parse to the embedded legacy outline exactly",
            )
    if seen != expected_ids:
        reporter.error(
            "preserved-legacy-outline-closure",
            path,
            "must preserve exact bytes for every and only legacy v1 outline",
        )
    return len(reporter.issues) == before


def validate_selection_evidence(
    evidence: Any,
    roadmap: Dict[str, Any],
    source_index: Dict[str, Any],
    reporter: Reporter,
    replay_forward: bool = False,
) -> None:
    if not isinstance(evidence, dict):
        reporter.error("type", "selection_evidence", "must be an object")
        return
    _reject_unknown(
        evidence,
        {
            "protocol",
            "outlines",
            "validations",
            "evaluation",
            "winner",
            "outline_compatibility",
            "forward_tests",
            "forward_test_evaluation",
            "preserved_legacy_outlines",
            "borrow_record",
        },
        reporter,
        "selection_evidence",
    )
    if evidence.get("protocol") != "anonymous-outline-v2":
        reporter.error(
            "selection-protocol",
            "selection_evidence.protocol",
            "expected anonymous-outline-v2",
        )
    outlines = _as_list(
        evidence.get("outlines"), reporter, "selection_evidence.outlines"
    )
    if len(outlines) < 3:
        reporter.error(
            "insufficient-outlines",
            "selection_evidence.outlines",
            "preserve at least three anonymous outlines",
        )
    outline_by_id: Dict[str, Dict[str, Any]] = {}
    computed_reports: Dict[str, Dict[str, Any]] = {}
    for index, outline in enumerate(outlines):
        path = "selection_evidence.outlines[{}]".format(index)
        if not isinstance(outline, dict):
            reporter.error("type", path, "must be an object")
            continue
        anonymous_id = outline.get("anonymous_id")
        if not isinstance(anonymous_id, str):
            reporter.error("anonymous-id", path, "missing")
            continue
        if anonymous_id in outline_by_id:
            reporter.error("duplicate-outline", path, anonymous_id)
        outline_by_id[anonymous_id] = outline
        report = validate_outline(outline, source_index, strict=True)
        computed_reports[anonymous_id] = report
        if not report["valid"]:
            reporter.error(
                "invalid-outline",
                path,
                "{} failed deterministic strict validation".format(
                    anonymous_id
                ),
            )
    legacy_preservation_ok = validate_preserved_legacy_outlines(
        evidence.get("preserved_legacy_outlines"),
        outline_by_id,
        reporter,
    )

    validations = _as_list(
        evidence.get("validations"),
        reporter,
        "selection_evidence.validations",
    )
    validations_by_id: Dict[str, Dict[str, Any]] = {}
    for index, validation in enumerate(validations):
        path = "selection_evidence.validations[{}]".format(index)
        if not isinstance(validation, dict):
            reporter.error("type", path, "must be an object")
            continue
        _reject_unknown(
            validation,
            {"anonymous_id", "outline_sha256", "report"},
            reporter,
            path,
        )
        anonymous_id = _require_text(
            validation, "anonymous_id", reporter, path
        )
        if anonymous_id in validations_by_id:
            reporter.error("duplicate-outline-validation", path, anonymous_id)
        validations_by_id[anonymous_id] = validation
        outline = outline_by_id.get(anonymous_id)
        if not outline:
            reporter.error("unknown-outline-validation", path, anonymous_id)
            continue
        expected_digest = _canonical_digest(outline)
        if validation.get("outline_sha256") != expected_digest:
            reporter.error(
                "outline-validation-digest",
                "{}.outline_sha256".format(path),
                "does not match the preserved outline",
            )
        if validation.get("report") != computed_reports.get(anonymous_id):
            reporter.error(
                "stale-outline-validation",
                "{}.report".format(path),
                "must equal the deterministic strict validator report",
            )
    if set(validations_by_id) != set(outline_by_id):
        reporter.error(
            "incomplete-outline-validations",
            "selection_evidence.validations",
            "must contain exactly one report per outline",
        )

    evaluation = evidence.get("evaluation")
    if not isinstance(evaluation, dict):
        reporter.error(
            "type", "selection_evidence.evaluation", "must be an object"
        )
        evaluation = {}
    _reject_unknown(
        evaluation,
        {
            "schema_version",
            "kind",
            "provenance",
            "candidates",
            "selected_candidate",
            "selection_rationale",
            "required_corrections",
            "confidence",
        },
        reporter,
        "selection_evidence.evaluation",
    )
    if evaluation.get("kind") != "blind-outline-evaluation":
        reporter.error(
            "evaluation-kind",
            "selection_evidence.evaluation.kind",
            "expected blind-outline-evaluation",
        )
    candidate_entries = _as_list(
        evaluation.get("candidates"),
        reporter,
        "selection_evidence.evaluation.candidates",
    )
    candidate_by_id: Dict[str, Dict[str, Any]] = {}
    weights = {
        "source_fidelity": 25,
        "capability_quality": 20,
        "change_sizing": 15,
        "dependency_quality": 15,
        "propose_readiness": 15,
        "usability": 10,
    }
    for index, candidate in enumerate(candidate_entries):
        path = "selection_evidence.evaluation.candidates[{}]".format(index)
        if not isinstance(candidate, dict):
            reporter.error("type", path, "must be an object")
            continue
        _reject_unknown(
            candidate,
            {
                "anonymous_id",
                "vetoes",
                "scores",
                "weighted_total",
                "strengths",
                "weaknesses",
                "required_corrections",
                "coverage_risk",
                "lifecycle_risk",
                "forward_test",
            },
            reporter,
            path,
        )
        anonymous_id = _require_text(
            candidate, "anonymous_id", reporter, path
        )
        if anonymous_id in candidate_by_id:
            reporter.error(
                "duplicate-evaluation-candidate",
                "{}.anonymous_id".format(path),
                anonymous_id,
            )
        candidate_by_id[anonymous_id] = candidate
        vetoes = _as_list(
            candidate.get("vetoes"), reporter, "{}.vetoes".format(path)
        )
        scores = candidate.get("scores")
        if not isinstance(scores, dict):
            reporter.error("type", "{}.scores".format(path), "must be an object")
            scores = {}
        _reject_unknown(
            scores,
            set(weights),
            reporter,
            "{}.scores".format(path),
        )
        weighted_total = 0.0
        for dimension, weight in weights.items():
            score = scores.get(dimension)
            if not isinstance(score, (int, float)) or not 0 <= score <= 5:
                reporter.error(
                    "invalid-evaluation-score",
                    "{}.scores.{}".format(path, dimension),
                    "must be between 0 and 5",
                )
            else:
                weighted_total += score * weight / 5
        if candidate.get("weighted_total") != round(weighted_total, 2):
            reporter.error(
                "evaluation-total",
                "{}.weighted_total".format(path),
                "must equal the weighted score",
            )
        for key in (
            "strengths",
            "weaknesses",
            "required_corrections",
        ):
            _as_list(candidate.get(key), reporter, "{}.{}".format(path, key))
        for key in ("coverage_risk", "lifecycle_risk", "forward_test"):
            _require_text(candidate, key, reporter, path)
        if anonymous_id not in outline_by_id:
            reporter.error("unknown-evaluation-candidate", path, anonymous_id)
        if not isinstance(vetoes, list):
            reporter.error("type", "{}.vetoes".format(path), "must be an array")
    if set(candidate_by_id) != set(outline_by_id):
        reporter.error(
            "incomplete-evaluation",
            "selection_evidence.evaluation.candidates",
            "must evaluate every preserved outline exactly once",
        )

    selected = _require_text(
        evaluation,
        "selected_candidate",
        reporter,
        "selection_evidence.evaluation",
    )
    _require_text(
        evaluation,
        "selection_rationale",
        reporter,
        "selection_evidence.evaluation",
    )
    _as_list(
        evaluation.get("required_corrections"),
        reporter,
        "selection_evidence.evaluation.required_corrections",
    )
    _require_text(
        evaluation,
        "confidence",
        reporter,
        "selection_evidence.evaluation",
    )
    if selected and candidate_by_id.get(selected, {}).get("vetoes"):
        reporter.error(
            "selected-candidate-veto",
            "selection_evidence.evaluation.selected_candidate",
            "the winner cannot have a veto",
        )
    if selected and selected not in candidate_by_id:
        reporter.error(
            "unknown-selected-candidate",
            "selection_evidence.evaluation.selected_candidate",
            "must identify one evaluated candidate",
        )
    if selected and selected not in outline_by_id:
        reporter.error(
            "selected-outline-missing",
            "selection_evidence.evaluation.selected_candidate",
            "must identify one preserved outline",
        )
    eligible_candidates = sorted(
        [
            candidate
            for candidate in candidate_by_id.values()
            if not candidate.get("vetoes")
            and isinstance(candidate.get("weighted_total"), (int, float))
        ],
        key=lambda candidate: (
            -candidate["weighted_total"],
            str(candidate.get("anonymous_id", "")),
        ),
    )
    if (
        eligible_candidates
        and selected
        and eligible_candidates[0].get("anonymous_id") != selected
    ):
        reporter.error(
            "selected-candidate-not-top-ranked",
            "selection_evidence.evaluation.selected_candidate",
            "must select the highest-scoring non-vetoed candidate",
        )
    required_forward_candidates: Set[str] = (
        {selected} if selected in outline_by_id else set()
    )
    if (
        len(eligible_candidates) >= 2
        and eligible_candidates[0]["weighted_total"]
        - eligible_candidates[1]["weighted_total"]
        < 5
    ):
        required_forward_candidates.add(
            eligible_candidates[1]["anonymous_id"]
        )

    winner = evidence.get("winner")
    if not isinstance(winner, dict):
        reporter.error("type", "selection_evidence.winner", "must be an object")
        winner = {}
    _reject_unknown(
        winner,
        {"anonymous_id", "outline_sha256", "expansion_verified"},
        reporter,
        "selection_evidence.winner",
    )
    winner_id = _require_text(
        winner, "anonymous_id", reporter, "selection_evidence.winner"
    )
    if winner_id != selected:
        reporter.error(
            "winner-mismatch",
            "selection_evidence.winner.anonymous_id",
            "must match evaluation.selected_candidate",
        )
    if winner_id and winner_id not in candidate_by_id:
        reporter.error(
            "unknown-winner-candidate",
            "selection_evidence.winner.anonymous_id",
            "must identify one evaluated candidate",
        )
    if winner_id and winner_id not in outline_by_id:
        reporter.error(
            "unknown-winner-outline",
            "selection_evidence.winner.anonymous_id",
            "must identify one preserved outline",
        )
    winner_digest = winner.get("outline_sha256")
    if not isinstance(winner_digest, str) or not re.fullmatch(
        r"[0-9a-f]{64}", winner_digest
    ):
        reporter.error(
            "winner-outline-digest-format",
            "selection_evidence.winner.outline_sha256",
            "must be a lowercase 64-character SHA-256",
        )
    winner_outline = outline_by_id.get(winner_id)
    projection_ok = False
    winner_digest_ok = False
    compatibility_ok = False
    refinement_ok = False
    if winner_outline:
        expected_digest = _canonical_digest(winner_outline)
        if winner_digest != expected_digest:
            reporter.error(
                "winner-outline-digest",
                "selection_evidence.winner.outline_sha256",
                "does not match the selected outline",
            )
        else:
            winner_digest_ok = True
        projection = roadmap_outline_projection(roadmap, winner_id)
        if _normalize_outline_projection(
            projection
        ) != _normalize_outline_projection(winner_outline):
            reporter.error(
                "winner-expansion-mismatch",
                "selection_evidence.winner",
                "full roadmap capability/DAG/coverage projection differs from the winner outline",
            )
        else:
            projection_ok = True
        if isinstance(winner_digest, str):
            compatibility_ok = validate_outline_compatibility(
                evidence.get("outline_compatibility"),
                roadmap,
                winner_outline,
                winner_digest,
                source_index,
                reporter,
            )
            refinement_ok = validate_winner_refinements(
                roadmap,
                winner_outline,
                winner_digest,
                reporter,
            )
    else:
        validate_outline_compatibility(
            evidence.get("outline_compatibility"),
            roadmap,
            {},
            str(winner_digest or ""),
            source_index,
            reporter,
        )
    forward_ok = validate_forward_tests(
        evidence.get("forward_tests"),
        required_forward_candidates,
        selected,
        outline_by_id,
        source_index,
        roadmap,
        reporter,
        replay=replay_forward,
    )
    forward_evaluation_ok = validate_forward_test_evaluation(
        evidence.get("forward_test_evaluation"),
        evidence.get("forward_tests"),
        required_forward_candidates,
        selected,
        reporter,
    )
    if winner.get("expansion_verified") is not True:
        reporter.error(
            "winner-expansion-unverified",
            "selection_evidence.winner.expansion_verified",
            "must be true after projection, refinement, compatibility, and forward-test validation",
        )
    elif not (
        winner_digest_ok
        and projection_ok
        and compatibility_ok
        and refinement_ok
        and forward_ok
        and forward_evaluation_ok
        and legacy_preservation_ok
    ):
        reporter.error(
            "winner-expansion-proof-failed",
            "selection_evidence.winner.expansion_verified",
            "cannot be true while any required expansion proof is incomplete or invalid",
        )

    borrow_record = _as_list(
        evidence.get("borrow_record"),
        reporter,
        "selection_evidence.borrow_record",
    )
    for index, borrowed in enumerate(borrow_record):
        path = "selection_evidence.borrow_record[{}]".format(index)
        if not isinstance(borrowed, dict):
            reporter.error("type", path, "must be an object")
            continue
        _reject_unknown(
            borrowed,
            {
                "from_candidate",
                "mechanism",
                "evidence",
                "applied_to",
                "revalidated",
            },
            reporter,
            path,
        )
        source_candidate = _require_text(
            borrowed, "from_candidate", reporter, path
        )
        _require_text(borrowed, "mechanism", reporter, path)
        _require_text(borrowed, "evidence", reporter, path)
        _require_text(borrowed, "applied_to", reporter, path)
        if source_candidate not in outline_by_id:
            reporter.error(
                "unknown-borrow-source",
                "{}.from_candidate".format(path),
                source_candidate,
            )
        if borrowed.get("revalidated") is not True:
            reporter.error(
                "unvalidated-borrow",
                "{}.revalidated".format(path),
                "must be true",
            )


def validate_roadmap(
    roadmap: Dict[str, Any],
    source_index: Dict[str, Any],
    strict: bool = False,
    replay_forward: Optional[bool] = None,
) -> Dict[str, Any]:
    reporter = Reporter()
    _reject_unknown(
        roadmap,
        {
            "schema_version",
            "kind",
            "skill_provenance",
            "roadmap_id",
            "title",
            "lens",
            "planning_profile",
            "stage_order",
            "stage_gates",
            "openspec",
            "main_specs_baseline",
            "source_set_digest",
            "source_authority",
            "capabilities",
            "changes",
            "enablers",
            "milestones",
            "deferred",
            "phase_guardrails",
            "coverage",
            "selection_evidence",
        },
        reporter,
        "$",
    )
    validate_source_index(source_index, reporter)
    documents, sections = _index_maps(source_index)
    used_sections: Set[str] = set()
    read_sections: Dict[str, Set[str]] = {
        read_class: set() for read_class in READ_CLASSES
    }
    provenance_registry: List[Dict[str, str]] = []

    if roadmap.get("schema_version") != ROADMAP_SCHEMA_VERSION:
        reporter.error(
            "schema-version",
            "schema_version",
            "expected '{}'".format(ROADMAP_SCHEMA_VERSION),
        )
    validate_skill_provenance(roadmap.get("skill_provenance"), reporter)
    if roadmap.get("kind") != "openspec-change-roadmap":
        reporter.error(
            "kind", "kind", "expected 'openspec-change-roadmap'"
        )
    roadmap_id = _require_text(roadmap, "roadmap_id", reporter, "$")
    _require_kebab(roadmap_id, reporter, "roadmap_id")
    _require_text(roadmap, "title", reporter, "$")
    lens = _require_text(roadmap, "lens", reporter, "$")
    if lens and lens not in {"vertical-slice", "capability-first", "risk-first", "hybrid"}:
        reporter.warning("unknown-lens", "lens", "use a documented candidate lens")
    planning_profile = _require_text(
        roadmap, "planning_profile", reporter, "$"
    )
    if planning_profile not in {"generic", "decision-engine"}:
        reporter.error(
            "planning-profile",
            "planning_profile",
            "must be 'generic' or 'decision-engine'",
        )
    stage_order_values = _as_list(
        roadmap.get("stage_order"), reporter, "stage_order"
    )
    stage_order: List[str] = []
    for stage_index, stage in enumerate(stage_order_values):
        if not isinstance(stage, str) or not stage.strip():
            reporter.error(
                "invalid-stage",
                "stage_order[{}]".format(stage_index),
                "must be non-empty text",
            )
            continue
        stage = stage.strip()
        if stage in stage_order:
            reporter.error(
                "duplicate-stage",
                "stage_order[{}]".format(stage_index),
                stage,
            )
            continue
        stage_order.append(stage)
    if not stage_order:
        reporter.error(
            "missing-stage-order",
            "stage_order",
            "must declare at least one ordered delivery stage",
        )
    stage_positions = {stage: index for index, stage in enumerate(stage_order)}

    openspec = roadmap.get("openspec")
    if not isinstance(openspec, dict):
        reporter.error("type", "openspec", "must be an object")
        openspec = {}
    _reject_unknown(openspec, {"version", "schema"}, reporter, "openspec")
    openspec_version = _require_text(
        openspec, "version", reporter, "openspec"
    )
    openspec_semver = parse_canonical_semver(
        openspec.get("version")
    )
    if (
        openspec_version
        and (
            openspec.get("version") != openspec_version
            or openspec_semver is None
        )
    ):
        reporter.error(
            "openspec-version-semver",
            "openspec.version",
            (
                "must be canonical SemVer without whitespace or a v prefix"
            ),
        )
    schema = _require_text(openspec, "schema", reporter, "openspec")

    main_specs = roadmap.get("main_specs_baseline")
    if not isinstance(main_specs, dict):
        reporter.error("type", "main_specs_baseline", "must be an object")
        main_specs = {}
    _reject_unknown(
        main_specs,
        {
            "mode",
            "spec_root",
            "on_mismatch",
            "required_checks",
            "captured_at",
            "snapshots",
        },
        reporter,
        "main_specs_baseline",
    )
    main_specs_mode = _require_text(
        main_specs, "mode", reporter, "main_specs_baseline"
    )
    if main_specs_mode not in {"snapshot", "recompute-at-propose"}:
        reporter.error(
            "main-specs-mode",
            "main_specs_baseline.mode",
            "must be 'snapshot' or 'recompute-at-propose'",
        )
    spec_root = _require_text(
        main_specs, "spec_root", reporter, "main_specs_baseline"
    )
    if spec_root.startswith("/") or ".." in Path(spec_root).parts:
        reporter.error(
            "unsafe-main-specs-root",
            "main_specs_baseline.spec_root",
            "must be a project-relative path without '..'",
        )
    if main_specs.get("on_mismatch") != "stop-and-replan":
        reporter.error(
            "main-specs-mismatch-policy",
            "main_specs_baseline.on_mismatch",
            "must be 'stop-and-replan'",
        )
    checks = _as_list(
        main_specs.get("required_checks"),
        reporter,
        "main_specs_baseline.required_checks",
    )
    if main_specs_mode == "recompute-at-propose" and set(checks) != RECOMPUTE_CHECKS:
        reporter.error(
            "main-specs-recompute-checks",
            "main_specs_baseline.required_checks",
            "must contain exactly {}".format(", ".join(sorted(RECOMPUTE_CHECKS))),
        )
    source_digest = _require_text(roadmap, "source_set_digest", reporter, "$")
    if source_digest and source_digest != source_index.get("source_set_digest"):
        reporter.error(
            "source-set-digest",
            "source_set_digest",
            "does not match source-index; regenerate the roadmap",
        )

    authority = _as_list(roadmap.get("source_authority"), reporter, "source_authority")
    if not authority:
        reporter.error(
            "missing-authority",
            "source_authority",
            "record source precedence and scope",
        )
    authority_ranks: Set[int] = set()
    for index, item in enumerate(authority):
        path = "source_authority[{}]".format(index)
        if not isinstance(item, dict):
            reporter.error("type", path, "must be an object")
            continue
        _reject_unknown(
            item, {"doc_id", "rank", "scope", "rationale"}, reporter, path
        )
        doc_id = _require_text(item, "doc_id", reporter, path)
        _require_text(item, "scope", reporter, path)
        _require_text(item, "rationale", reporter, path)
        rank = item.get("rank")
        if not isinstance(rank, int) or rank < 1:
            reporter.error("invalid-rank", "{}.rank".format(path), "must be a positive integer")
        elif rank in authority_ranks:
            reporter.error("duplicate-rank", "{}.rank".format(path), str(rank))
        else:
            authority_ranks.add(rank)
        if doc_id and doc_id not in documents:
            reporter.error("unknown-document", "{}.doc_id".format(path), doc_id)

    capabilities_list = _as_list(roadmap.get("capabilities"), reporter, "capabilities")
    capabilities: Dict[str, Dict[str, Any]] = {}
    for index, capability in enumerate(capabilities_list):
        path = "capabilities[{}]".format(index)
        if not isinstance(capability, dict):
            reporter.error("type", path, "must be an object")
            continue
        _reject_unknown(
            capability,
            {
                "id",
                "title",
                "purpose",
                "lifecycle",
                "introduced_by",
                "includes",
                "excludes",
                "source_refs",
            },
            reporter,
            path,
        )
        cap_id = _require_text(capability, "id", reporter, path)
        _require_kebab(cap_id, reporter, "{}.id".format(path))
        if cap_id in capabilities:
            reporter.error("duplicate-capability", "{}.id".format(path), cap_id)
        else:
            capabilities[cap_id] = capability
        _require_text(capability, "title", reporter, path)
        purpose = _require_text(capability, "purpose", reporter, path)
        if is_placeholder_purpose(purpose):
            reporter.error(
                "placeholder-capability-purpose",
                "{}.purpose".format(path),
                "must be a substantive Purpose, not a placeholder marker",
            )
        lifecycle = capability.get("lifecycle")
        if lifecycle not in {"new", "existing"}:
            reporter.error(
                "capability-lifecycle",
                "{}.lifecycle".format(path),
                "must be 'new' or 'existing'",
            )
        introduced_by = capability.get("introduced_by")
        if lifecycle == "new" and not isinstance(introduced_by, str):
            reporter.error(
                "missing-introducer",
                "{}.introduced_by".format(path),
                "new capability must name its introducing change",
            )
        if lifecycle == "existing" and introduced_by is not None:
            reporter.error(
                "existing-introducer",
                "{}.introduced_by".format(path),
                "existing capability must use null",
            )
        includes = _as_list(capability.get("includes"), reporter, "{}.includes".format(path))
        excludes = _as_list(capability.get("excludes"), reporter, "{}.excludes".format(path))
        if not includes or not excludes:
            reporter.warning(
                "weak-capability-boundary",
                path,
                "capability should state both included and excluded behavior",
            )
        validate_refs(
            capability.get("source_refs"),
            "capability",
            reporter,
            "{}.source_refs".format(path),
            documents,
            sections,
            used_sections,
            expected_read_class=None,
            read_sections=read_sections,
            registry=provenance_registry,
        )

    initial_spec_snapshots: Dict[str, Dict[str, Any]] = {}
    initial_spec_requirements: Dict[
        str, Dict[str, Dict[str, Any]]
    ] = {}
    snapshot_items = _as_list(
        main_specs.get("snapshots", []),
        reporter,
        "main_specs_baseline.snapshots",
    )
    for snapshot_index, snapshot in enumerate(snapshot_items):
        snapshot_path = "main_specs_baseline.snapshots[{}]".format(
            snapshot_index
        )
        if not isinstance(snapshot, dict):
            reporter.error("type", snapshot_path, "must be an object")
            continue
        _reject_unknown(
            snapshot,
            {
                "capability",
                "spec_path",
                "sha256",
                "content_base64",
            },
            reporter,
            snapshot_path,
        )
        capability_id = _require_text(
            snapshot, "capability", reporter, snapshot_path
        )
        snapshot_spec_path = _require_text(
            snapshot, "spec_path", reporter, snapshot_path
        )
        snapshot_sha = _require_text(
            snapshot, "sha256", reporter, snapshot_path
        )
        encoded = _require_text(
            snapshot, "content_base64", reporter, snapshot_path
        )
        for field_name, normalized_value in (
            ("capability", capability_id),
            ("spec_path", snapshot_spec_path),
            ("sha256", snapshot_sha),
            ("content_base64", encoded),
        ):
            raw_value = snapshot.get(field_name)
            if (
                isinstance(raw_value, str)
                and raw_value != normalized_value
            ):
                reporter.error(
                    "main-spec-baseline-snapshot-format",
                    "{}.{}".format(snapshot_path, field_name),
                    "must not contain leading or trailing whitespace",
                )
        if capability_id in initial_spec_snapshots:
            reporter.error(
                "duplicate-main-spec-baseline-snapshot",
                "{}.capability".format(snapshot_path),
                capability_id,
            )
            continue
        initial_spec_snapshots[capability_id] = snapshot
        capability = capabilities.get(capability_id)
        if capability is None:
            reporter.error(
                "unknown-main-spec-baseline-capability",
                "{}.capability".format(snapshot_path),
                capability_id,
            )
        elif capability.get("lifecycle") != "existing":
            reporter.error(
                "unexpected-new-capability-baseline-snapshot",
                "{}.capability".format(snapshot_path),
                "only present brownfield capabilities may carry initial spec bytes",
            )
        expected_snapshot_path = "{}/{}/spec.md".format(
            spec_root.rstrip("/"), capability_id
        )
        if (
            snapshot_spec_path
            and snapshot_spec_path != expected_snapshot_path
        ):
            reporter.error(
                "main-spec-baseline-snapshot-path",
                "{}.spec_path".format(snapshot_path),
                "expected '{}'".format(expected_snapshot_path),
            )
        if (
            snapshot_sha
            and re.fullmatch(r"[0-9a-f]{64}", snapshot_sha) is None
        ):
            reporter.error(
                "main-spec-baseline-snapshot-digest",
                "{}.sha256".format(snapshot_path),
                "must be a lowercase SHA-256 digest",
            )
        try:
            raw_snapshot = base64.b64decode(
                encoded.encode("ascii"), validate=True
            )
        except (UnicodeEncodeError, ValueError, binascii.Error) as error:
            reporter.error(
                "main-spec-baseline-snapshot-base64",
                "{}.content_base64".format(snapshot_path),
                str(error),
            )
            continue
        actual_snapshot_sha = hashlib.sha256(raw_snapshot).hexdigest()
        if snapshot_sha and snapshot_sha != actual_snapshot_sha:
            reporter.error(
                "main-spec-baseline-snapshot-digest",
                "{}.sha256".format(snapshot_path),
                "snapshot bytes digest is {}, not {}".format(
                    actual_snapshot_sha, snapshot_sha
                ),
            )
        try:
            snapshot_text = raw_snapshot.decode("utf-8")
        except UnicodeDecodeError as error:
            reporter.error(
                "main-spec-baseline-snapshot-utf8",
                "{}.content_base64".format(snapshot_path),
                str(error),
            )
            continue
        parsed_snapshot = parse_main_spec(snapshot_text)
        if parsed_snapshot["errors"]:
            reporter.error(
                "main-spec-baseline-snapshot-invalid",
                snapshot_path,
                "; ".join(parsed_snapshot["errors"]),
            )
            continue
        if is_placeholder_purpose(parsed_snapshot["purpose"]):
            reporter.error(
                "main-spec-baseline-snapshot-placeholder-purpose",
                snapshot_path,
                "initial main spec Purpose must be substantive",
            )
        if not parsed_snapshot["requirements"]:
            reporter.error(
                "main-spec-baseline-snapshot-empty",
                snapshot_path,
                (
                    "an existing OpenSpec 1.6 capability baseline must "
                    "contain at least one requirement"
                ),
            )
        initial_spec_requirements[capability_id] = {
            requirement["name"]: requirement
            for requirement in parsed_snapshot["requirements"]
        }

    changes_list = _as_list(roadmap.get("changes"), reporter, "changes")
    changes: Dict[str, Dict[str, Any]] = {}
    order_to_change: Dict[int, str] = {}
    graph: Dict[str, List[str]] = {}
    dependencies_by_change: Dict[str, Dict[str, Tuple[str, str]]] = {}
    cap_history: Dict[str, List[Tuple[int, str, str]]] = {}
    role_to_changes: Dict[str, List[str]] = {
        role: [] for role in FORWARD_TEST_ROLES
    }
    correction_ref_scopes: List[Tuple[str, str, str]] = []

    for index, change in enumerate(changes_list):
        path = "changes[{}]".format(index)
        if not isinstance(change, dict):
            reporter.error("type", path, "must be an object")
            continue
        _reject_unknown(
            change,
            {
                "name",
                "kind",
                "order",
                "title",
                "intent",
                "stage",
                "forward_test_roles",
                "depends_on",
                "capability_impacts",
                "sizing_exception",
                "atomic_fanout_exception",
                "scope",
                "enablers",
                "artifact_brief",
                "verification",
                "risks",
                "open_questions",
            },
            reporter,
            path,
        )
        name = _require_text(change, "name", reporter, path)
        _require_kebab(name, reporter, "{}.name".format(path))
        if name in changes:
            reporter.error("duplicate-change", "{}.name".format(path), name)
        else:
            changes[name] = change
        if change.get("kind") != "behavior-change":
            reporter.error(
                "change-kind",
                "{}.kind".format(path),
                "only behavior-change belongs in changes; use milestones/enablers elsewhere",
            )
        _require_text(change, "title", reporter, path)
        _require_text(change, "intent", reporter, path)
        change_stage = _require_text(change, "stage", reporter, path)
        if change_stage and change_stage not in stage_positions:
            reporter.error(
                "unknown-stage",
                "{}.stage".format(path),
                "must appear in stage_order",
            )
        roles = _as_list(
            change.get("forward_test_roles"),
            reporter,
            "{}.forward_test_roles".format(path),
        )
        seen_roles: Set[str] = set()
        for role in roles:
            if role not in FORWARD_TEST_ROLES:
                reporter.error(
                    "invalid-forward-test-role",
                    "{}.forward_test_roles".format(path),
                    str(role),
                )
                continue
            if role in seen_roles:
                reporter.error(
                    "duplicate-forward-test-role",
                    "{}.forward_test_roles".format(path),
                    role,
                )
            seen_roles.add(role)
            role_to_changes[role].append(name)
        order = change.get("order")
        if not isinstance(order, int) or order < 1:
            reporter.error("invalid-order", "{}.order".format(path), "must be a positive integer")
            order = 10 ** 9 + index
        elif order in order_to_change:
            reporter.error(
                "duplicate-order",
                "{}.order".format(path),
                "already used by {}".format(order_to_change[order]),
            )
        else:
            order_to_change[order] = name

        dependency_items = _as_list(
            change.get("depends_on"), reporter, "{}.depends_on".format(path)
        )
        dependency_names: List[str] = []
        dependency_contracts: Dict[str, Tuple[str, str]] = {}
        for dep_index, dependency in enumerate(dependency_items):
            dep_path = "{}.depends_on[{}]".format(path, dep_index)
            if not isinstance(dependency, dict):
                reporter.error("type", dep_path, "must be an object")
                continue
            unknown_keys = set(dependency) - {
                "change",
                "type",
                "gate",
                "rationale",
            }
            if unknown_keys:
                reporter.error(
                    "unknown-dependency-field",
                    dep_path,
                    "unsupported fields: {}".format(", ".join(sorted(unknown_keys))),
                )
            dep_name = _require_text(dependency, "change", reporter, dep_path)
            dependency_type = _require_text(
                dependency, "type", reporter, dep_path
            )
            gate = _require_text(dependency, "gate", reporter, dep_path)
            _require_text(dependency, "rationale", reporter, dep_path)
            if dependency_type and dependency_type not in ALLOWED_DEPENDENCY_TYPES:
                reporter.error(
                    "invalid-dependency-type",
                    "{}.type".format(dep_path),
                    "must be one of {}".format(
                        ", ".join(sorted(ALLOWED_DEPENDENCY_TYPES))
                    ),
                )
            if gate and gate not in ALLOWED_GATES:
                reporter.error(
                    "invalid-gate",
                    "{}.gate".format(dep_path),
                    "must be one of {}".format(", ".join(sorted(ALLOWED_GATES))),
                )
            if (
                dependency_type == "behavior-baseline"
                and gate not in {"specs-synced", "archived"}
            ):
                reporter.error(
                    "behavior-baseline-gate",
                    dep_path,
                    "behavior-baseline dependencies require specs-synced or archived",
                )
            if (
                dependency_type
                not in {"behavior-baseline", "phase-gate"}
                and gate in {"specs-synced", "archived"}
            ):
                reporter.error(
                    "ordinary-gate-scope",
                    dep_path,
                    (
                        "specs-synced/archived are reserved for "
                        "behavior-baseline authority; use "
                        "artifacts-complete for propose-time artifact "
                        "dependencies or implemented for apply-time work"
                    ),
                )
            if (
                dependency_type == "phase-gate"
                and gate != "outcome-verified"
            ):
                reporter.error(
                    "phase-gate-outcome",
                    dep_path,
                    "phase-gate requires outcome-verified",
                )
            if gate == "outcome-verified" and dependency_type != "phase-gate":
                reporter.error(
                    "outcome-gate-type",
                    dep_path,
                    "outcome-verified is reserved for phase-gate",
                )
            if dep_name in dependency_contracts:
                reporter.error("duplicate-dependency", dep_path, dep_name)
            dependency_names.append(dep_name)
            dependency_contracts[dep_name] = (dependency_type, gate)
            if any(".openspec.yaml" in text for text in _recursive_strings(dependency)):
                reporter.error(
                    "unsupported-openspec-metadata",
                    dep_path,
                    "cross-change dependencies belong in roadmap.json, not unknown .openspec.yaml fields",
                )
        graph[name] = dependency_names
        dependencies_by_change[name] = dependency_contracts

        impacts = _as_list(
            change.get("capability_impacts"),
            reporter,
            "{}.capability_impacts".format(path),
        )
        touched: List[str] = []
        seen_impacts: Set[str] = set()
        impact_by_capability: Dict[str, Dict[str, Any]] = {}
        refinements_by_capability: Dict[
            str, Dict[str, Dict[str, Any]]
        ] = {}
        for impact_index, impact in enumerate(impacts):
            impact_path = "{}.capability_impacts[{}]".format(path, impact_index)
            if not isinstance(impact, dict):
                reporter.error("type", impact_path, "must be an object")
                continue
            _reject_unknown(
                impact,
                {
                    "capability",
                    "capability_effect",
                    "requirement_summaries",
                    "requirement_ops",
                    "requirement_refinements",
                    "expected_base",
                },
                reporter,
                impact_path,
            )
            capability_id = _require_text(
                impact, "capability", reporter, impact_path
            )
            effect = _require_text(
                impact, "capability_effect", reporter, impact_path
            )
            if effect and effect not in ALLOWED_CAPABILITY_EFFECTS:
                reporter.error(
                    "invalid-capability-effect",
                    "{}.capability_effect".format(impact_path),
                    "must be one of {}".format(
                        ", ".join(sorted(ALLOWED_CAPABILITY_EFFECTS))
                    ),
                )
            if capability_id in seen_impacts:
                reporter.error(
                    "duplicate-capability-impact",
                    "{}.capability".format(impact_path),
                    capability_id,
                )
            seen_impacts.add(capability_id)
            touched.append(capability_id)
            impact_by_capability[capability_id] = impact
            if capability_id not in capabilities:
                reporter.error(
                    "unknown-capability",
                    "{}.capability".format(impact_path),
                    capability_id,
                )
            requirement_ops = _as_list(
                impact.get("requirement_ops"),
                reporter,
                "{}.requirement_ops".format(impact_path),
            )
            if not requirement_ops:
                reporter.error(
                    "missing-requirement-ops",
                    "{}.requirement_ops".format(impact_path),
                    "each capability impact needs at least one requirement operation",
                )
            op_names: List[str] = []
            for op_index, operation in enumerate(requirement_ops):
                op_path = "{}.requirement_ops[{}]".format(
                    impact_path, op_index
                )
                if not isinstance(operation, dict):
                    reporter.error("type", op_path, "must be an object")
                    continue
                op_name = _require_text(operation, "op", reporter, op_path)
                op_names.append(op_name)
                if op_name not in ALLOWED_REQUIREMENT_OPS:
                    reporter.error(
                        "invalid-requirement-op",
                        "{}.op".format(op_path),
                        "must be one of {}".format(
                            ", ".join(sorted(ALLOWED_REQUIREMENT_OPS))
                        ),
                    )
                if op_name == "RENAMED":
                    _require_text(operation, "from", reporter, op_path)
                    _require_text(operation, "to", reporter, op_path)
                    _require_text(
                        operation, "migration_constraint", reporter, op_path
                    )
                    allowed_op_keys = {
                        "op",
                        "from",
                        "to",
                        "migration_constraint",
                    }
                elif op_name == "REMOVED":
                    _require_text(
                        operation, "requirement", reporter, op_path
                    )
                    for metadata_field in ("reason", "migration"):
                        _require_text(
                            operation,
                            metadata_field,
                            reporter,
                            op_path,
                        )
                        metadata_value = operation.get(metadata_field)
                        if (
                            isinstance(metadata_value, str)
                            and (
                                metadata_value != metadata_value.strip()
                                or "\n" in metadata_value
                                or "\r" in metadata_value
                            )
                        ):
                            reporter.error(
                                "removed-metadata-format",
                                "{}.{}".format(
                                    op_path, metadata_field
                                ),
                                (
                                    "must be one trimmed single-line string "
                                    "for exact archived-delta binding"
                                ),
                            )
                    allowed_op_keys = {
                        "op",
                        "requirement",
                        "reason",
                        "migration",
                    }
                else:
                    _require_text(operation, "requirement", reporter, op_path)
                    allowed_op_keys = {"op", "requirement"}
                unknown_op_keys = set(operation) - allowed_op_keys
                if unknown_op_keys:
                    reporter.error(
                        "unknown-requirement-op-field",
                        op_path,
                        "unsupported fields: {}".format(
                            ", ".join(sorted(unknown_op_keys))
                        ),
                    )
            for conflict in requirement_operation_conflicts(
                requirement_ops
            ):
                conflict_index = conflict["operation_index"]
                reporter.error(
                    conflict["code"],
                    "{}.requirement_ops[{}]".format(
                        impact_path, conflict_index
                    ),
                    conflict["message"],
                )
            summaries_by_digest = validate_requirement_summaries(
                impact.get("requirement_summaries"),
                name,
                capability_id,
                reporter,
                "{}.requirement_summaries".format(impact_path),
                require_nonempty=False,
            )
            refinements_by_capability[
                capability_id
            ] = validate_requirement_refinements(
                impact.get("requirement_refinements"),
                requirement_ops,
                summaries_by_digest,
                name,
                capability_id,
                reporter,
                "{}.requirement_refinements".format(impact_path),
            )
            impact_refinements = _list_or_empty(
                impact.get("requirement_refinements", [])
            )
            for refinement_index, refinement in enumerate(
                impact_refinements
            ):
                if not isinstance(refinement, dict):
                    continue
                validate_refs(
                    refinement.get("source_refs"),
                    "refinement",
                    reporter,
                    "{}.requirement_refinements[{}].source_refs".format(
                        impact_path, refinement_index
                    ),
                    documents,
                    sections,
                    used_sections,
                    require_nonempty=(
                        refinement.get("kind") == "source-correction"
                    ),
                    expected_read_class="must-read",
                    read_sections=read_sections,
                    registry=provenance_registry,
                )
                if refinement.get("kind") == "source-correction":
                    for source_ref in _list_or_empty(
                        refinement.get("source_refs", [])
                    ):
                        if isinstance(source_ref, dict) and isinstance(
                            source_ref.get("section_id"), str
                        ):
                            correction_ref_scopes.append(
                                (
                                    source_ref["section_id"],
                                    capability_id,
                                    "{}.requirement_refinements[{}]".format(
                                        impact_path, refinement_index
                                    ),
                                )
                            )
            summary_op_names = [
                summary.get("op")
                for summary in summaries_by_digest.values()
            ]
            if effect == "introduce" and any(
                op_name != "ADDED" for op_name in op_names
            ):
                reporter.error(
                    "introduce-op-mismatch",
                    "{}.requirement_ops".format(impact_path),
                    "introduce impacts may contain only ADDED operations",
                )
            if effect == "introduce" and any(
                op_name != "ADDED" for op_name in summary_op_names
            ):
                reporter.error(
                    "introduce-summary-mismatch",
                    "{}.requirement_summaries".format(impact_path),
                    "introduce summaries may contain only ADDED",
                )
            if effect == "retire" and (
                not op_names or any(op_name != "REMOVED" for op_name in op_names)
            ):
                reporter.error(
                    "retire-op-mismatch",
                    "{}.requirement_ops".format(impact_path),
                    "retire impacts may contain only REMOVED operations",
                )
            if effect == "retire" and (
                not summary_op_names
                or any(
                    op_name != "REMOVED"
                    for op_name in summary_op_names
                )
            ):
                reporter.error(
                    "retire-summary-mismatch",
                    "{}.requirement_summaries".format(impact_path),
                    "retire summaries may contain only REMOVED",
                )

            expected_base = impact.get("expected_base")
            if not isinstance(expected_base, dict):
                reporter.error(
                    "type",
                    "{}.expected_base".format(impact_path),
                    "must be an object",
                )
                expected_base = {}
            _reject_unknown(
                expected_base,
                {"state", "spec_path", "sha256"},
                reporter,
                "{}.expected_base".format(impact_path),
            )
            expected_state = _require_text(
                expected_base,
                "state",
                reporter,
                "{}.expected_base".format(impact_path),
            )
            required_state = "absent" if effect == "introduce" else "present"
            if expected_state and expected_state != required_state:
                reporter.error(
                    "capability-base-state",
                    "{}.expected_base.state".format(impact_path),
                    "{} requires '{}'".format(effect, required_state),
                )
            spec_path = _require_text(
                expected_base,
                "spec_path",
                reporter,
                "{}.expected_base".format(impact_path),
            )
            expected_spec_path = "{}/{}/spec.md".format(
                spec_root.rstrip("/"), capability_id
            )
            if spec_path and spec_path != expected_spec_path:
                reporter.error(
                    "capability-spec-path",
                    "{}.expected_base.spec_path".format(impact_path),
                    "expected '{}'".format(expected_spec_path),
                )
            snapshot_sha = expected_base.get("sha256")
            if (
                main_specs_mode == "snapshot"
                and expected_state == "present"
                and (
                    not isinstance(snapshot_sha, str)
                    or not re.fullmatch(r"[0-9a-f]{64}", snapshot_sha)
                )
            ):
                reporter.error(
                    "missing-main-spec-snapshot",
                    "{}.expected_base.sha256".format(impact_path),
                    "snapshot mode requires a full SHA-256 for present specs",
                )
            if expected_state == "absent" and snapshot_sha is not None:
                reporter.error(
                    "absent-main-spec-digest",
                    "{}.expected_base.sha256".format(impact_path),
                    "absent specs must use null",
                )
            if capability_id:
                cap_history.setdefault(capability_id, []).append(
                    (order, name, effect)
                )

        if not touched:
            reporter.error(
                "no-delta-change",
                "{}.capability_impacts".format(path),
                "default {} change must have a capability impact; model pure infrastructure as an enabler".format(
                    schema or "spec-driven"
                ),
            )
        if len(touched) > 5:
            reporter.error(
                "oversized-change",
                "{}.capability_impacts".format(path),
                "a change may touch at most five capabilities",
            )
        if len(touched) > 3:
            sizing_exception = change.get("sizing_exception")
            if not isinstance(sizing_exception, dict):
                reporter.warning(
                    "sizing-exception-required",
                    "{}.sizing_exception".format(path),
                    "changes touching four or five capabilities require an explicit exception",
                )
            else:
                _reject_unknown(
                    sizing_exception,
                    {"rationale", "validation_strategy"},
                    reporter,
                    "{}.sizing_exception".format(path),
                )
                _require_text(
                    sizing_exception,
                    "rationale",
                    reporter,
                    "{}.sizing_exception".format(path),
                )
                validation_strategy = _as_list(
                    sizing_exception.get("validation_strategy"),
                    reporter,
                    "{}.sizing_exception.validation_strategy".format(path),
                )
                if not validation_strategy or not all(
                    isinstance(item, str) and item.strip()
                    for item in validation_strategy
                ):
                    reporter.error(
                        "invalid-sizing-validation",
                        "{}.sizing_exception.validation_strategy".format(path),
                        "must contain at least one non-empty validation step",
                    )

        scope = change.get("scope")
        if not isinstance(scope, dict):
            reporter.error("type", "{}.scope".format(path), "must be an object")
            scope = {}
        _reject_unknown(
            scope, {"in", "out"}, reporter, "{}.scope".format(path)
        )
        if not _as_list(scope.get("in"), reporter, "{}.scope.in".format(path)):
            reporter.error("empty-scope", "{}.scope.in".format(path), "must not be empty")
        if not _as_list(scope.get("out"), reporter, "{}.scope.out".format(path)):
            reporter.error("empty-scope", "{}.scope.out".format(path), "must not be empty")

        artifact_brief = change.get("artifact_brief")
        if not isinstance(artifact_brief, dict):
            reporter.error("type", "{}.artifact_brief".format(path), "must be an object")
            artifact_brief = {}
        _reject_unknown(
            artifact_brief,
            {"proposal", "specs", "design", "tasks"},
            reporter,
            "{}.artifact_brief".format(path),
        )
        proposal = artifact_brief.get("proposal", {})
        design = artifact_brief.get("design", {})
        tasks = artifact_brief.get("tasks", {})
        for artifact_name, artifact in (
            ("proposal", proposal),
            ("design", design),
            ("tasks", tasks),
        ):
            artifact_path = "{}.artifact_brief.{}".format(path, artifact_name)
            if not isinstance(artifact, dict):
                reporter.error("type", artifact_path, "must be an object")
                artifact = {}
            _reject_unknown(
                artifact,
                (
                    {"must_state", "source_contract"}
                    if artifact_name == "proposal"
                    else {"decisions", "source_contract"}
                    if artifact_name == "design"
                    else {"acceptance", "source_contract"}
                ),
                reporter,
                artifact_path,
            )
            validate_source_contract(
                artifact.get("source_contract"),
                artifact_name,
                reporter,
                "{}.source_contract".format(artifact_path),
                documents,
                sections,
                used_sections,
                read_sections,
                provenance_registry,
            )
        specs = _as_list(
            artifact_brief.get("specs"), reporter, "{}.artifact_brief.specs".format(path)
        )
        spec_caps: List[str] = []
        seed_count = 0
        for spec_index, spec in enumerate(specs):
            spec_path = "{}.artifact_brief.specs[{}]".format(path, spec_index)
            if not isinstance(spec, dict):
                reporter.error("type", spec_path, "must be an object")
                continue
            _reject_unknown(
                spec,
                {"capability", "source_contract", "requirement_seeds"},
                reporter,
                spec_path,
            )
            cap_id = _require_text(spec, "capability", reporter, spec_path)
            spec_caps.append(cap_id)
            validate_source_contract(
                spec.get("source_contract"),
                "specs",
                reporter,
                "{}.source_contract".format(spec_path),
                documents,
                sections,
                used_sections,
                read_sections,
                provenance_registry,
            )
            seeds = _as_list(
                spec.get("requirement_seeds"),
                reporter,
                "{}.requirement_seeds".format(spec_path),
            )
            seed_names: List[str] = []
            seeds_by_name: Dict[str, Dict[str, Any]] = {}
            for seed_index, seed in enumerate(seeds):
                seed_path = "{}.requirement_seeds[{}]".format(spec_path, seed_index)
                if not isinstance(seed, dict):
                    reporter.error("type", seed_path, "must be an object")
                    continue
                _reject_unknown(
                    seed,
                    {
                        "name",
                        "behavior",
                        "scenario_obligations",
                        "source_refs",
                    },
                    reporter,
                    seed_path,
                )
                seed_count += 1
                seed_name = _require_text(seed, "name", reporter, seed_path)
                raw_seed_name = seed.get("name")
                if (
                    isinstance(raw_seed_name, str)
                    and raw_seed_name != raw_seed_name.strip()
                ):
                    reporter.error(
                        "requirement-identity-whitespace",
                        "{}.name".format(seed_path),
                        "requirement seed name must not contain leading or trailing whitespace",
                    )
                if seed_name:
                    seed_names.append(seed_name)
                    seeds_by_name[seed_name] = seed
                behavior = _require_text(
                    seed, "behavior", reporter, seed_path
                )
                if behavior and not re.search(
                    r"\b(?:SHALL|MUST)\b", behavior
                ):
                    reporter.error(
                        "non-normative-requirement-seed",
                        "{}.behavior".format(seed_path),
                        "must contain the independent normative token SHALL or MUST",
                    )
                scenarios = _as_list(
                    seed.get("scenario_obligations"),
                    reporter,
                    "{}.scenario_obligations".format(seed_path),
                )
                if not scenarios:
                    reporter.error(
                        "missing-scenario-obligation",
                        "{}.scenario_obligations".format(seed_path),
                        "must include at least one scenario obligation",
                    )
                valid_scenarios: List[str] = []
                for scenario_index, scenario in enumerate(scenarios):
                    scenario_path = "{}.scenario_obligations[{}]".format(
                        seed_path, scenario_index
                    )
                    if (
                        not isinstance(scenario, str)
                        or not scenario.strip()
                        or scenario != scenario.strip()
                    ):
                        reporter.error(
                            "invalid-scenario-obligation",
                            scenario_path,
                            "must be trimmed non-empty text",
                        )
                        continue
                    valid_scenarios.append(scenario)
                if len(valid_scenarios) != len(set(valid_scenarios)):
                    reporter.error(
                        "duplicate-scenario-obligation",
                        "{}.scenario_obligations".format(seed_path),
                        "scenario obligations must be unique",
                    )
                validate_refs(
                    seed.get("source_refs"),
                    "specs",
                    reporter,
                    "{}.source_refs".format(seed_path),
                    documents,
                    sections,
                    used_sections,
                    expected_read_class="must-read",
                    read_sections=read_sections,
                    registry=provenance_registry,
                )
            impact = impact_by_capability.get(cap_id, {})
            effect = impact.get("capability_effect")
            expected_targets: List[str] = []
            target_operations: Dict[str, List[str]] = {}
            impact_operations = _list_or_empty(
                impact.get("requirement_ops", [])
            )
            for operation in impact_operations:
                if not isinstance(operation, dict):
                    continue
                op_name = operation.get("op")
                if op_name in {"ADDED", "MODIFIED"}:
                    target = operation.get("requirement")
                elif op_name == "RENAMED":
                    target = operation.get("to")
                else:
                    target = None
                if isinstance(target, str) and target:
                    expected_targets.append(target)
                    target_operations.setdefault(target, []).append(
                        str(op_name)
                    )
            duplicate_targets = sorted(
                name
                for name, count in Counter(expected_targets).items()
                if count > 1
                and sorted(target_operations.get(name, []))
                != ["MODIFIED", "RENAMED"]
            )
            if duplicate_targets:
                reporter.error(
                    "duplicate-requirement-op-target",
                    "{}.capability_impacts".format(path),
                    "operation targets must be unique: {}".format(
                        ", ".join(duplicate_targets)
                    ),
                )
            expected_counter = Counter(set(expected_targets))
            seed_counter = Counter(seed_names)
            if effect == "retire" and seed_names:
                reporter.error(
                    "retire-requirement-seeds",
                    "{}.requirement_seeds".format(spec_path),
                    "retired capabilities must not create replacement seeds",
                )
            missing_seed_targets = sorted(
                (expected_counter - seed_counter).elements()
            )
            if missing_seed_targets:
                reporter.error(
                    "requirement-op-seed-missing",
                    "{}.requirement_seeds".format(spec_path),
                    "missing one same-name seed for: {}".format(
                        ", ".join(missing_seed_targets)
                    ),
                )
            extra_seed_names = sorted((seed_counter - expected_counter).elements())
            if extra_seed_names:
                reporter.error(
                    "seed-without-requirement-op",
                    "{}.requirement_seeds".format(spec_path),
                    "seeds must map one-to-one to ADDED, MODIFIED, or RENAMED.to: {}".format(
                        ", ".join(extra_seed_names)
                    ),
                )
            refinements = refinements_by_capability.get(cap_id, {})
            for operation in impact_operations:
                if not isinstance(operation, dict):
                    continue
                operation_digest = requirement_operation_digest(
                    name, cap_id, operation
                )
                refinement = refinements.get(operation_digest)
                target = operation_target(operation)
                if target is None or refinement is None:
                    continue
                seed = seeds_by_name.get(target)
                if seed is None:
                    continue
                expected_seed_digest = requirement_seed_digest(
                    name, cap_id, seed
                )
                if refinement.get("seed_sha256") != expected_seed_digest:
                    reporter.error(
                        "refinement-seed-digest",
                        "{}.requirement_refinements".format(path),
                        "seed digest must bind the exact same-change, same-capability seed",
                    )
        if set(spec_caps) != set(touched) or len(spec_caps) != len(set(spec_caps)):
            reporter.error(
                "spec-capability-coverage",
                "{}.artifact_brief.specs".format(path),
                "must contain exactly one specs brief for every new/modified capability",
            )
        fanout_exception = change.get("atomic_fanout_exception")
        if seed_count > 10:
            fanout_path = "{}.atomic_fanout_exception".format(path)
            if not isinstance(fanout_exception, dict):
                reporter.error(
                    "atomic-fanout-exception-required",
                    fanout_path,
                    "{} atomic requirement seeds require a structure-bound exception".format(
                        seed_count
                    ),
                )
            else:
                _reject_unknown(
                    fanout_exception,
                    {
                        "operation_count",
                        "validation_role",
                        "rationale",
                        "disposition",
                    },
                    reporter,
                    fanout_path,
                )
                if fanout_exception.get("operation_count") != seed_count:
                    reporter.error(
                        "atomic-fanout-operation-count",
                        "{}.operation_count".format(fanout_path),
                        "must equal the exact non-removal operation/seed count {}".format(
                            seed_count
                        ),
                    )
                if fanout_exception.get("validation_role") != "root":
                    reporter.error(
                        "atomic-fanout-validation-role",
                        "{}.validation_role".format(fanout_path),
                        "must require revised root forward-test evidence",
                    )
                if "root" not in roles:
                    reporter.error(
                        "atomic-fanout-root-binding",
                        "{}.forward_test_roles".format(path),
                        "the exception change must be the root forward-test representative",
                    )
                _require_text(
                    fanout_exception, "rationale", reporter, fanout_path
                )
                _require_text(
                    fanout_exception, "disposition", reporter, fanout_path
                )
        elif fanout_exception is not None:
            reporter.error(
                "unnecessary-atomic-fanout-exception",
                "{}.atomic_fanout_exception".format(path),
                "only changes with more than 10 atomic seeds may declare this exception",
            )

        verification = _as_list(
            change.get("verification"), reporter, "{}.verification".format(path)
        )
        if not verification:
            reporter.error(
                "missing-verification", "{}.verification".format(path), "must not be empty"
            )
        _as_list(change.get("risks"), reporter, "{}.risks".format(path))
        _as_list(change.get("open_questions"), reporter, "{}.open_questions".format(path))
        _as_list(change.get("enablers"), reporter, "{}.enablers".format(path))

    for name, dependencies in graph.items():
        current_order = changes.get(name, {}).get("order")
        for dependency in dependencies:
            if dependency not in changes:
                reporter.error(
                    "unknown-change-dependency",
                    "changes.{}.depends_on".format(name),
                    dependency,
                )
                continue
            dependency_order = changes[dependency].get("order")
            if isinstance(current_order, int) and isinstance(dependency_order, int):
                if dependency_order >= current_order:
                    reporter.error(
                        "dependency-order",
                        "changes.{}.depends_on".format(name),
                        "{} must have a lower order".format(dependency),
                    )
    for cycle in _find_cycles(graph):
        reporter.error("dependency-cycle", "changes", " -> ".join(cycle))
    valid_phase_edges = validate_stage_gates(
        stage_order,
        roadmap.get("stage_gates"),
        changes,
        graph,
        dependencies_by_change,
        reporter,
    )

    expected_snapshot_capabilities = {
        capability_id
        for capability_id, capability in capabilities.items()
        if capability.get("lifecycle") == "existing"
        and capability_id in cap_history
    }
    if expected_snapshot_capabilities:
        _require_text(
            main_specs,
            "captured_at",
            reporter,
            "main_specs_baseline",
        )
    if set(initial_spec_snapshots) != expected_snapshot_capabilities:
        reporter.error(
            "main-spec-baseline-snapshot-closure",
            "main_specs_baseline.snapshots",
            (
                "snapshots must exactly cover touched existing "
                "capabilities; expected {}, actual {}"
            ).format(
                sorted(expected_snapshot_capabilities),
                sorted(initial_spec_snapshots),
            ),
        )

    cumulative_requirement_names: Dict[str, List[str]] = {
        capability_id: (
            []
            if capability.get("lifecycle") == "new"
            else list(initial_spec_requirements[capability_id])
        )
        for capability_id, capability in capabilities.items()
        if capability.get("lifecycle") == "new"
        or capability_id in initial_spec_requirements
    }
    for roadmap_change in sorted(
        (
            item
            for item in changes_list
            if isinstance(item, dict)
            and isinstance(item.get("order"), int)
        ),
        key=lambda item: item["order"],
    ):
        change_name = roadmap_change.get("name")
        for impact in _list_or_empty(
            roadmap_change.get("capability_impacts", [])
        ):
            if not isinstance(impact, dict):
                continue
            capability_id = impact.get("capability")
            current_names = cumulative_requirement_names.get(
                capability_id
            )
            if current_names is None:
                continue
            apply_priority = {
                "RENAMED": 0,
                "REMOVED": 1,
                "MODIFIED": 2,
                "ADDED": 3,
            }
            ordered_operations = sorted(
                enumerate(
                    _list_or_empty(
                        impact.get("requirement_ops", [])
                    )
                ),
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
            for operation_index, operation in ordered_operations:
                if not isinstance(operation, dict):
                    continue
                operation_name = operation.get("op")
                if operation_name == "ADDED":
                    requirement = operation.get("requirement")
                    if isinstance(requirement, str):
                        if requirement in current_names:
                            reporter.error(
                                "requirement-add-base-collision",
                                (
                                    "changes.{}.capability_impacts.{}."
                                    "requirement_ops[{}]"
                                ).format(
                                    change_name,
                                    capability_id,
                                    operation_index,
                                ),
                                (
                                    "ADDED requirement already exists in "
                                    "the cumulative roadmap baseline"
                                ),
                            )
                        else:
                            current_names.append(requirement)
                elif operation_name == "REMOVED":
                    requirement = operation.get("requirement")
                    if isinstance(requirement, str):
                        if requirement not in current_names:
                            reporter.error(
                                "requirement-remove-base-missing",
                                (
                                    "changes.{}.capability_impacts.{}."
                                    "requirement_ops[{}]"
                                ).format(
                                    change_name,
                                    capability_id,
                                    operation_index,
                                ),
                                (
                                    "REMOVED requirement is absent from "
                                    "the cumulative roadmap baseline"
                                ),
                            )
                        else:
                            current_names.remove(requirement)
                elif operation_name == "MODIFIED":
                    requirement = operation.get("requirement")
                    if (
                        isinstance(requirement, str)
                        and requirement not in current_names
                    ):
                        reporter.error(
                            "requirement-modify-base-missing",
                            (
                                "changes.{}.capability_impacts.{}."
                                "requirement_ops[{}]"
                            ).format(
                                change_name,
                                capability_id,
                                operation_index,
                            ),
                            (
                                "MODIFIED requirement is absent from the "
                                "cumulative roadmap baseline"
                            ),
                        )
                elif operation_name == "RENAMED":
                    old_name = operation.get("from")
                    new_name = operation.get("to")
                    if (
                        isinstance(old_name, str)
                        and old_name not in current_names
                    ):
                        reporter.error(
                            "requirement-rename-source-missing",
                            (
                                "changes.{}.capability_impacts.{}."
                                "requirement_ops[{}]"
                            ).format(
                                change_name,
                                capability_id,
                                operation_index,
                            ),
                            (
                                "RENAMED source is absent from the "
                                "cumulative roadmap baseline"
                            ),
                        )
                        continue
                    if (
                        isinstance(new_name, str)
                        and new_name in current_names
                    ):
                        reporter.error(
                            "requirement-rename-target-collision",
                            (
                                "changes.{}.capability_impacts.{}."
                                "requirement_ops[{}]"
                            ).format(
                                change_name,
                                capability_id,
                                operation_index,
                            ),
                            (
                                "RENAMED target already exists in the "
                                "cumulative roadmap baseline"
                            ),
                        )
                        continue
                    if isinstance(old_name, str):
                        current_names.remove(old_name)
                    if isinstance(new_name, str):
                        current_names.append(new_name)
            effect = impact.get("capability_effect")
            if (
                effect == "retire"
                and openspec_semver is not None
                and openspec_semver[:2] == (1, 6)
            ):
                reporter.error(
                    (
                        "retire-last-requirement-unsupported"
                        if not current_names
                        else "retire-partial-removal-unsupported"
                    ),
                    "changes.{}.capability_impacts.{}".format(
                        change_name, capability_id
                    ),
                    (
                        "OpenSpec 1.6.x has no executable whole-capability "
                        "retirement operation; deleting the final requirement "
                        "fails archive validation, while a partial REMOVED "
                        "change must use capability_effect=evolve"
                    ),
                )
            elif not current_names:
                reporter.error(
                    "last-requirement-removal-unsupported",
                    "changes.{}.capability_impacts.{}".format(
                        change_name, capability_id
                    ),
                    (
                        "OpenSpec 1.6 cannot archive a capability to a "
                        "zero-requirement main spec; retain at least one "
                        "requirement or redesign an explicitly supported "
                        "whole-spec retirement workflow"
                    ),
                )

    last_touch_edges: Set[Tuple[str, str]] = set()
    for history in cap_history.values():
        ordered_history = sorted(history)
        for previous, current in zip(
            ordered_history, ordered_history[1:]
        ):
            last_touch_edges.add((current[1], previous[1]))

    for name, dependencies in graph.items():
        for dependency in dependencies:
            dependency_type = dependencies_by_change.get(name, {}).get(
                dependency, ("", "")
            )[0]
            if (
                dependency_type == "behavior-baseline"
                and (name, dependency) not in last_touch_edges
            ):
                reporter.error(
                    "unexpected-behavior-baseline-edge",
                    "changes.{}.depends_on".format(name),
                    "behavior-baseline is reserved for an immediate capability last-touch pair",
                )
            if (
                dependency_type == "phase-gate"
                and (name, dependency) in valid_phase_edges
            ):
                continue
            if (
                dependency_type == "behavior-baseline"
                and (name, dependency) in last_touch_edges
            ):
                continue
            for via in dependencies:
                if via != dependency and _reachable(graph, via, dependency):
                    reporter.error(
                        "transitive-dependency-edge",
                        "changes.{}.depends_on".format(name),
                        "{} -> {} is redundant because {} already reaches {}".format(
                            name, dependency, via, dependency
                        ),
                    )
                    break

    for role, role_changes in role_to_changes.items():
        if len(role_changes) != 1:
            reporter.error(
                "forward-test-role-count",
                "changes.forward_test_roles",
                "role '{}' must identify exactly one representative change".format(
                    role
                ),
            )

    for cap_id, capability in capabilities.items():
        lifecycle = capability.get("lifecycle")
        introduced_by = capability.get("introduced_by")
        history = sorted(cap_history.get(cap_id, []))
        new_entries = [entry for entry in history if entry[2] == "introduce"]
        if lifecycle == "new":
            if len(new_entries) != 1:
                reporter.error(
                    "capability-introduction-count",
                    "capabilities.{}".format(cap_id),
                    "new capability must appear exactly once with capability_effect introduce",
                )
            elif new_entries[0][1] != introduced_by:
                reporter.error(
                    "capability-introducer-mismatch",
                    "capabilities.{}.introduced_by".format(cap_id),
                    "roadmap names {}, mapping names {}".format(
                        introduced_by, new_entries[0][1]
                    ),
                )
        elif new_entries:
            reporter.error(
                "existing-capability-added",
                "capabilities.{}".format(cap_id),
                "existing capability cannot use capability_effect introduce",
            )

        for previous, current in zip(history, history[1:]):
            previous_name = previous[1]
            current_name = current[1]
            dependency_contract = dependencies_by_change.get(
                current_name, {}
            ).get(previous_name)
            if dependency_contract not in {
                ("behavior-baseline", "specs-synced"),
                ("behavior-baseline", "archived"),
            }:
                reporter.error(
                    "capability-evolution-gate",
                    "changes.{}.depends_on".format(current_name),
                    "capability {} was touched by {}; later evolution requires a direct behavior-baseline edge at specs-synced or archived".format(
                        cap_id, previous_name
                    ),
                )

    enablers_list = _as_list(roadmap.get("enablers"), reporter, "enablers")
    enablers: Dict[str, Dict[str, Any]] = {}
    for index, enabler in enumerate(enablers_list):
        path = "enablers[{}]".format(index)
        if not isinstance(enabler, dict):
            reporter.error("type", path, "must be an object")
            continue
        _reject_unknown(
            enabler,
            {"id", "title", "outcome", "supports_changes", "source_refs"},
            reporter,
            path,
        )
        enabler_id = _require_text(enabler, "id", reporter, path)
        _require_kebab(enabler_id, reporter, "{}.id".format(path))
        if enabler_id in enablers:
            reporter.error("duplicate-enabler", "{}.id".format(path), enabler_id)
        enablers[enabler_id] = enabler
        _require_text(enabler, "title", reporter, path)
        _require_text(enabler, "outcome", reporter, path)
        supports = _as_list(
            enabler.get("supports_changes"), reporter, "{}.supports_changes".format(path)
        )
        if not supports:
            reporter.error(
                "orphan-enabler", "{}.supports_changes".format(path), "must not be empty"
            )
        for change_name in supports:
            if change_name not in changes:
                reporter.error(
                    "unknown-enabler-change",
                    "{}.supports_changes".format(path),
                    str(change_name),
                )
        validate_refs(
            enabler.get("source_refs"),
            "enabler",
            reporter,
            "{}.source_refs".format(path),
            documents,
            sections,
            used_sections,
            expected_read_class=None,
            read_sections=read_sections,
            registry=provenance_registry,
        )

    for change_name, change in changes.items():
        for enabler_id in change.get("enablers", []):
            if enabler_id not in enablers:
                reporter.error(
                    "unknown-enabler",
                    "changes.{}.enablers".format(change_name),
                    str(enabler_id),
                )
            elif change_name not in enablers[enabler_id].get("supports_changes", []):
                reporter.error(
                    "enabler-link-mismatch",
                    "changes.{}.enablers".format(change_name),
                    "{} does not declare support for this change".format(enabler_id),
                )

    milestones_list = _as_list(roadmap.get("milestones"), reporter, "milestones")
    milestone_ids: Set[str] = set()
    milestones_by_id: Dict[str, Dict[str, Any]] = {}
    for index, milestone in enumerate(milestones_list):
        path = "milestones[{}]".format(index)
        if not isinstance(milestone, dict):
            reporter.error("type", path, "must be an object")
            continue
        _reject_unknown(
            milestone,
            {
                "id",
                "title",
                "stage",
                "outcome",
                "changes",
                "verification",
                "source_refs",
            },
            reporter,
            path,
        )
        milestone_id = _require_text(milestone, "id", reporter, path)
        _require_kebab(milestone_id, reporter, "{}.id".format(path))
        if milestone_id in milestone_ids:
            reporter.error("duplicate-milestone", "{}.id".format(path), milestone_id)
        milestone_ids.add(milestone_id)
        milestones_by_id[milestone_id] = milestone
        if milestone_id in changes or milestone_id in enablers:
            reporter.error(
                "kind-id-collision", "{}.id".format(path), milestone_id
            )
        _require_text(milestone, "title", reporter, path)
        milestone_stage = _require_text(milestone, "stage", reporter, path)
        if milestone_stage and milestone_stage not in stage_positions:
            reporter.error(
                "unknown-stage",
                "{}.stage".format(path),
                "must appear in stage_order",
            )
        _require_text(milestone, "outcome", reporter, path)
        milestone_changes = _as_list(
            milestone.get("changes"), reporter, "{}.changes".format(path)
        )
        if not milestone_changes:
            reporter.error("empty-milestone", "{}.changes".format(path), "must not be empty")
        if len(milestone_changes) != len(set(milestone_changes)):
            reporter.error(
                "duplicate-milestone-change",
                "{}.changes".format(path),
                "must not contain duplicate changes",
            )
        for change_name in milestone_changes:
            if change_name not in changes:
                reporter.error(
                    "unknown-milestone-change", "{}.changes".format(path), str(change_name)
                )
            elif changes[change_name].get("stage") != milestone_stage:
                reporter.error(
                    "milestone-change-stage",
                    "{}.changes".format(path),
                    "{} does not belong to milestone stage '{}'".format(
                        change_name, milestone_stage
                    ),
                )
        if not _as_list(
            milestone.get("verification"), reporter, "{}.verification".format(path)
        ):
            reporter.error(
                "missing-verification",
                "{}.verification".format(path),
                "must not be empty",
            )
        validate_refs(
            milestone.get("source_refs"),
            "milestone",
            reporter,
            "{}.source_refs".format(path),
            documents,
            sections,
            used_sections,
            expected_read_class=None,
            read_sections=read_sections,
            registry=provenance_registry,
        )

    for gate_index, stage_gate in enumerate(
        roadmap.get("stage_gates", [])
    ):
        if not isinstance(stage_gate, dict):
            continue
        gate_path = "stage_gates[{}]".format(gate_index)
        milestone_id = stage_gate.get("milestone")
        milestone = milestones_by_id.get(milestone_id)
        if milestone is None:
            reporter.error(
                "unknown-stage-gate-milestone",
                "{}.milestone".format(gate_path),
                str(milestone_id),
            )
            continue
        if milestone.get("stage") != stage_gate.get("from_stage"):
            reporter.error(
                "stage-gate-milestone-stage",
                "{}.milestone".format(gate_path),
                "milestone must belong to from_stage",
            )
        milestone_changes = {
            change_name
            for change_name in milestone.get("changes", [])
            if isinstance(change_name, str)
        }
        requirement_changes = {
            requirement.get("change")
            for requirement in stage_gate.get("requirements", [])
            if isinstance(requirement, dict)
            and isinstance(requirement.get("change"), str)
        }
        if milestone_changes != requirement_changes:
            reporter.error(
                "stage-gate-milestone-closure",
                gate_path,
                "milestone changes must exactly match stage gate requirements",
            )

    deferred_list = _as_list(roadmap.get("deferred"), reporter, "deferred")
    for index, deferred in enumerate(deferred_list):
        path = "deferred[{}]".format(index)
        if not isinstance(deferred, dict):
            reporter.error("type", path, "must be an object")
            continue
        _reject_unknown(
            deferred,
            {"id", "title", "reason", "source_refs"},
            reporter,
            path,
        )
        deferred_id = _require_text(deferred, "id", reporter, path)
        _require_kebab(deferred_id, reporter, "{}.id".format(path))
        _require_text(deferred, "title", reporter, path)
        _require_text(deferred, "reason", reporter, path)
        validate_refs(
            deferred.get("source_refs"),
            "deferred",
            reporter,
            "{}.source_refs".format(path),
            documents,
            sections,
            used_sections,
            expected_read_class="negative-and-deferred-read",
            read_sections=read_sections,
            registry=provenance_registry,
        )

    phase_guardrails = _as_list(
        roadmap.get("phase_guardrails"), reporter, "phase_guardrails"
    )
    guardrails_by_id: Dict[str, Dict[str, Any]] = {}
    for index, guardrail in enumerate(phase_guardrails):
        path = "phase_guardrails[{}]".format(index)
        if not isinstance(guardrail, dict):
            reporter.error("type", path, "must be an object")
            continue
        _reject_unknown(
            guardrail,
            {
                "id",
                "current_stage",
                "deferred_stage",
                "allowed",
                "deferred",
                "high_risk_permissions",
                "fixture_policy",
                "permission_boundary",
                "source_refs",
            },
            reporter,
            path,
        )
        guardrail_id = _require_text(guardrail, "id", reporter, path)
        _require_kebab(guardrail_id, reporter, "{}.id".format(path))
        if guardrail_id in guardrails_by_id:
            reporter.error(
                "duplicate-phase-guardrail", "{}.id".format(path), guardrail_id
            )
        guardrails_by_id[guardrail_id] = guardrail
        current_stage = _require_text(
            guardrail, "current_stage", reporter, path
        )
        deferred_stage = _require_text(
            guardrail, "deferred_stage", reporter, path
        )
        for stage_key, stage_value in (
            ("current_stage", current_stage),
            ("deferred_stage", deferred_stage),
        ):
            if stage_value and stage_value not in stage_positions:
                reporter.error(
                    "unknown-stage",
                    "{}.{}".format(path, stage_key),
                    "must appear in stage_order",
                )
        if (
            current_stage in stage_positions
            and deferred_stage in stage_positions
            and stage_positions[deferred_stage] <= stage_positions[current_stage]
        ):
            reporter.error(
                "invalid-stage-boundary",
                path,
                "deferred_stage must occur strictly after current_stage",
            )
        for key in ("allowed", "deferred", "high_risk_permissions"):
            values = _as_list(
                guardrail.get(key), reporter, "{}.{}".format(path, key)
            )
            if not values or not all(
                isinstance(item, str) and item.strip() for item in values
            ):
                reporter.error(
                    "empty-phase-guardrail",
                    "{}.{}".format(path, key),
                    "must contain at least one explicit boundary statement",
                )
        fixture_policy = guardrail.get("fixture_policy")
        if fixture_policy is not None:
            if not isinstance(fixture_policy, dict):
                reporter.error(
                    "type", "{}.fixture_policy".format(path), "must be an object"
                )
            else:
                _reject_unknown(
                    fixture_policy,
                    {"resource", "mode", "interactive_maintenance"},
                    reporter,
                    "{}.fixture_policy".format(path),
                )
        permission_boundary = guardrail.get("permission_boundary")
        if permission_boundary is not None:
            if not isinstance(permission_boundary, dict):
                reporter.error(
                    "type",
                    "{}.permission_boundary".format(path),
                    "must be an object",
                )
            else:
                _reject_unknown(
                    permission_boundary,
                    {"stage", "protected_operations"},
                    reporter,
                    "{}.permission_boundary".format(path),
                )
        validate_refs(
            guardrail.get("source_refs"),
            "deferred",
            reporter,
            "{}.source_refs".format(path),
            documents,
            sections,
            used_sections,
            expected_read_class="negative-and-deferred-read",
            read_sections=read_sections,
            registry=provenance_registry,
        )

    if planning_profile == "decision-engine":
        decision_guardrail = guardrails_by_id.get("p0-list-fixture-boundary")
        if not decision_guardrail:
            reporter.error(
                "missing-decision-engine-boundary",
                "phase_guardrails",
                "decision-engine planning requires p0-list-fixture-boundary",
            )
        else:
            boundary_path = "phase_guardrails.p0-list-fixture-boundary"
            if (
                decision_guardrail.get("current_stage") != "p0"
                or decision_guardrail.get("deferred_stage") != "p1"
            ):
                reporter.error(
                    "decision-engine-stage-boundary",
                    boundary_path,
                    "must use current_stage p0 and deferred_stage p1",
                )
            fixture_policy = decision_guardrail.get("fixture_policy")
            if not isinstance(fixture_policy, dict) or (
                fixture_policy.get("resource") != "list"
                or fixture_policy.get("mode") != "bootstrap-only"
                or fixture_policy.get("interactive_maintenance") is not False
            ):
                reporter.error(
                    "decision-engine-fixture-policy",
                    "{}.fixture_policy".format(boundary_path),
                    "must fix list resources to bootstrap-only with interactive_maintenance false",
                )
            permission_boundary = decision_guardrail.get(
                "permission_boundary"
            )
            required_operations = {
                "list-mutation",
                "credential-management",
                "high-risk-switches",
            }
            protected_operations = (
                permission_boundary.get("protected_operations")
                if isinstance(permission_boundary, dict)
                else None
            )
            if (
                not isinstance(permission_boundary, dict)
                or permission_boundary.get("stage") != "p1"
                or not isinstance(protected_operations, list)
                or not all(
                    isinstance(operation, str)
                    for operation in protected_operations
                )
                or not required_operations.issubset(set(protected_operations))
            ):
                reporter.error(
                    "decision-engine-permission-boundary",
                    "{}.permission_boundary".format(boundary_path),
                    "p1 must protect list-mutation, credential-management, and high-risk-switches",
                )

    coverage = roadmap.get("coverage")
    if not isinstance(coverage, dict):
        reporter.error("type", "coverage", "must be an object")
        coverage = {}
    _reject_unknown(
        coverage, {"assignments", "notes"}, reporter, "coverage"
    )
    _as_list(coverage.get("notes"), reporter, "coverage.notes")
    assignments = _as_list(
        coverage.get("assignments"), reporter, "coverage.assignments"
    )
    assignments_by_section: Dict[str, Dict[str, Any]] = {}
    touched_capabilities = set(cap_history)
    provenance_classes_by_section: Dict[str, Set[str]] = {}
    for entry in provenance_registry:
        provenance_classes_by_section.setdefault(
            entry["section_id"], set()
        ).add(entry["read_class"])
    expected_class_by_coverage = {
        "required": "must-read",
        "related": "related-read",
        "deferred": "negative-and-deferred-read",
    }
    for index, assignment in enumerate(assignments):
        path = "coverage.assignments[{}]".format(index)
        if not isinstance(assignment, dict):
            reporter.error("type", path, "must be an object")
            continue
        _reject_unknown(
            assignment,
            {"section_id", "classification", "capabilities", "rationale"},
            reporter,
            path,
        )
        section_id = _require_text(assignment, "section_id", reporter, path)
        classification = _require_text(
            assignment, "classification", reporter, path
        )
        rationale = _require_text(assignment, "rationale", reporter, path)
        if classification not in COVERAGE_CLASSES:
            reporter.error(
                "invalid-coverage-class",
                "{}.classification".format(path),
                "must be one of {}".format(", ".join(sorted(COVERAGE_CLASSES))),
            )
        if section_id not in sections:
            reporter.error(
                "unknown-coverage-section",
                "{}.section_id".format(path),
                section_id,
            )
        if section_id in assignments_by_section:
            reporter.error(
                "duplicate-coverage-assignment",
                "{}.section_id".format(path),
                section_id,
            )
        assignments_by_section[section_id] = assignment
        linked_capabilities = _as_list(
            assignment.get("capabilities"),
            reporter,
            "{}.capabilities".format(path),
        )
        for capability_id in linked_capabilities:
            if capability_id not in capabilities:
                reporter.error(
                    "unknown-coverage-capability",
                    "{}.capabilities".format(path),
                    str(capability_id),
                )
        actual_read_classes = provenance_classes_by_section.get(
            section_id, set()
        )
        expected_read_class = expected_class_by_coverage.get(classification)
        expected_read_classes = (
            {expected_read_class} if expected_read_class else set()
        )
        if classification in COVERAGE_CLASSES and (
            actual_read_classes != expected_read_classes
        ):
            reporter.error(
                "coverage-read-class-conflict",
                path,
                "classification '{}' requires exactly {}; validated provenance has {}".format(
                    classification,
                    sorted(expected_read_classes),
                    sorted(actual_read_classes),
                ),
            )
        if classification == "required":
            if not set(linked_capabilities) & touched_capabilities:
                reporter.error(
                    "required-section-without-scope",
                    "{}.capabilities".format(path),
                    "required sections must link to an in-scope capability",
                )
        elif classification == "unassigned":
            if linked_capabilities:
                reporter.error(
                    "unassigned-in-scope-section",
                    "{}.capabilities".format(path),
                    "an unassigned section cannot claim capability relevance",
                )
        if not rationale:
            reporter.error("coverage-rationale", "{}.rationale".format(path), "required")

    missing_assignments = set(sections) - set(assignments_by_section)
    if missing_assignments:
        reporter.error(
            "incomplete-coverage-inventory",
            "coverage.assignments",
            "every indexed section must be explicitly classified; missing {}".format(
                ", ".join(sorted(missing_assignments))
            ),
        )
    extra_assignments = set(assignments_by_section) - set(sections)
    if extra_assignments:
        reporter.error(
            "unknown-coverage-section",
            "coverage.assignments",
            ", ".join(sorted(extra_assignments)),
        )

    for section_id, capability_id, refinement_path in correction_ref_scopes:
        assignment = assignments_by_section.get(section_id, {})
        if assignment.get("classification") != "required":
            reporter.error(
                "source-correction-coverage",
                refinement_path,
                "source-correction evidence must be classified required",
            )
        if capability_id not in assignment.get("capabilities", []):
            reporter.error(
                "source-correction-capability-link",
                refinement_path,
                "source-correction evidence must link the same capability",
            )

    used_documents = {
        sections[section_id][0]["doc_id"]
        for section_id in used_sections
        if section_id in sections
    }
    for doc_id in documents:
        if doc_id not in used_documents:
            reporter.warning(
                "unused-source-document",
                "source_authority",
                "{} has no roadmap evidence".format(doc_id),
            )

    validate_selection_evidence(
        roadmap.get("selection_evidence"),
        roadmap,
        source_index,
        reporter,
        replay_forward=(
            strict if replay_forward is None else replay_forward
        ),
    )
    return reporter.report(strict)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--roadmap", required=True)
    parser.add_argument("--index", required=True)
    parser.add_argument("--output")
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args(argv)

    try:
        roadmap = load_json(Path(args.roadmap))
        source_index = load_json(Path(args.index))
        if roadmap.get("kind") == "openspec-roadmap-outline":
            report = validate_outline(roadmap, source_index, strict=args.strict)
        else:
            report = validate_roadmap(roadmap, source_index, strict=args.strict)
        if args.output:
            write_json(Path(args.output), report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["valid"] else 1
    except (OSError, ValueError, json.JSONDecodeError) as error:
        payload = {"valid": False, "fatal": str(error)}
        print(json.dumps(payload, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
