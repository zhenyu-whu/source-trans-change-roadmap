#!/usr/bin/env python3
"""Validate a canonical source-to-OpenSpec change roadmap."""

import argparse
import copy
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple


KEBAB_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
ALLOWED_GATES = {"artifacts-complete", "implemented", "specs-synced", "archived"}
ALLOWED_DEPENDENCY_TYPES = {
    "behavior-baseline",
    "implementation",
    "delivery",
    "data-migration",
    "decision",
    "test-fixture",
}
ALLOWED_CAPABILITY_EFFECTS = {"introduce", "evolve", "retire"}
ALLOWED_REQUIREMENT_OPS = {"ADDED", "MODIFIED", "REMOVED", "RENAMED"}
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
        if op_name == "ADDED":
            target = operation.get("requirement")
            if isinstance(target, str) and target:
                local_claims.setdefault(target, set()).add("target")
        elif op_name == "MODIFIED":
            identity = operation.get("requirement")
            if isinstance(identity, str) and identity:
                local_claims.setdefault(identity, set()).update(
                    {"base", "target"}
                )
        elif op_name == "REMOVED":
            base = operation.get("requirement")
            if isinstance(base, str) and base:
                local_claims.setdefault(base, set()).add("base")
        elif op_name == "RENAMED":
            base = operation.get("from")
            target = operation.get("to")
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
            }
    return failures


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
    _reject_unknown(
        outline,
        {
            "schema_version",
            "kind",
            "anonymous_id",
            "source_set_digest",
            "openspec",
            "main_specs_mode",
            "capabilities",
            "changes",
            "coverage_summary",
        },
        reporter,
        "$",
    )
    if outline.get("schema_version") != "1.0":
        reporter.error("schema-version", "schema_version", "expected '1.0'")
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
    _require_text(openspec, "version", reporter, "openspec")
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
        _require_text(capability, "purpose", reporter, path)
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
    seen_orders: Set[int] = set()
    for index, change in enumerate(
        _as_list(outline.get("changes"), reporter, "changes")
    ):
        path = "changes[{}]".format(index)
        if not isinstance(change, dict):
            reporter.error("type", path, "must be an object")
            continue
        _reject_unknown(
            change,
            {
                "name",
                "order",
                "intent",
                "stage",
                "depends_on",
                "capability_impacts",
                "evidence_sections",
                "sizing_exception",
            },
            reporter,
            path,
        )
        name = _require_text(change, "name", reporter, path)
        _require_kebab(name, reporter, "{}.name".format(path))
        _require_text(change, "intent", reporter, path)
        _require_text(change, "stage", reporter, path)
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
                {"capability", "capability_effect", "requirement_ops"},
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
            operations = _as_list(
                impact.get("requirement_ops"),
                reporter,
                "{}.requirement_ops".format(impact_path),
            )
            if not operations:
                reporter.error(
                    "missing-requirement-ops",
                    "{}.requirement_ops".format(impact_path),
                    "must not be empty",
                )
            if any(operation not in ALLOWED_REQUIREMENT_OPS for operation in operations):
                reporter.error(
                    "invalid-requirement-op",
                    "{}.requirement_ops".format(impact_path),
                    "contains an unsupported operation",
                )
            if effect == "introduce" and any(
                operation != "ADDED" for operation in operations
            ):
                reporter.error(
                    "introduce-op-mismatch", impact_path, "only ADDED is valid"
                )
            if effect == "retire" and (
                not operations
                or any(operation != "REMOVED" for operation in operations)
            ):
                reporter.error(
                    "retire-op-mismatch",
                    impact_path,
                    "retire may contain only REMOVED",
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
    for name, dependencies in graph.items():
        for dependency in dependencies:
            if any(
                via != dependency and _reachable(graph, via, dependency)
                for via in dependencies
            ):
                reporter.error(
                    "transitive-dependency-edge",
                    "changes.{}.depends_on".format(name),
                    dependency,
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


def roadmap_outline_projection(
    roadmap: Dict[str, Any], anonymous_id: str
) -> Dict[str, Any]:
    coverage_by_class: Dict[str, List[str]] = {
        category: [] for category in COVERAGE_CLASSES
    }
    capability_links: Dict[str, List[str]] = {}
    for assignment in roadmap.get("coverage", {}).get("assignments", []):
        if not isinstance(assignment, dict):
            continue
        section_id = assignment.get("section_id")
        classification = assignment.get("classification")
        if (
            isinstance(section_id, str)
            and classification in coverage_by_class
        ):
            coverage_by_class[classification].append(section_id)
            capability_ids = assignment.get("capabilities", [])
            if capability_ids:
                capability_links[section_id] = sorted(capability_ids)

    changes: List[Dict[str, Any]] = []
    for change in sorted(
        roadmap.get("changes", []), key=lambda item: item.get("order", 0)
    ):
        evidence_sections: Set[str] = set()
        _section_ids(change.get("artifact_brief", {}), evidence_sections)
        projected_change: Dict[str, Any] = {
            "name": change.get("name"),
            "order": change.get("order"),
            "intent": change.get("intent"),
            "stage": change.get("stage"),
            "depends_on": change.get("depends_on", []),
            "capability_impacts": [
                {
                    "capability": impact.get("capability"),
                    "capability_effect": impact.get("capability_effect"),
                    "requirement_ops": [
                        operation.get("op")
                        for operation in impact.get("requirement_ops", [])
                        if isinstance(operation, dict)
                    ],
                }
                for impact in change.get("capability_impacts", [])
                if isinstance(impact, dict)
            ],
            "evidence_sections": sorted(evidence_sections),
        }
        if change.get("sizing_exception") is not None:
            projected_change["sizing_exception"] = change.get(
                "sizing_exception"
            )
        changes.append(projected_change)

    return {
        "schema_version": "1.0",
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
                roadmap.get("capabilities", []),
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


def validate_selection_evidence(
    evidence: Any,
    roadmap: Dict[str, Any],
    source_index: Dict[str, Any],
    reporter: Reporter,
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
            "borrow_record",
        },
        reporter,
        "selection_evidence",
    )
    if evidence.get("protocol") != "anonymous-outline-v1":
        reporter.error(
            "selection-protocol",
            "selection_evidence.protocol",
            "expected anonymous-outline-v1",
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
    if winner_outline:
        expected_digest = _canonical_digest(winner_outline)
        if winner_digest != expected_digest:
            reporter.error(
                "winner-outline-digest",
                "selection_evidence.winner.outline_sha256",
                "does not match the selected outline",
            )
        projection = roadmap_outline_projection(roadmap, winner_id)
        if _normalize_outline_projection(
            projection
        ) != _normalize_outline_projection(winner_outline):
            reporter.error(
                "winner-expansion-mismatch",
                "selection_evidence.winner",
                "full roadmap capability/DAG/coverage projection differs from the winner outline",
            )
    if winner.get("expansion_verified") is not True:
        reporter.error(
            "winner-expansion-unverified",
            "selection_evidence.winner.expansion_verified",
            "must be true after deterministic projection validation",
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
    roadmap: Dict[str, Any], source_index: Dict[str, Any], strict: bool = False
) -> Dict[str, Any]:
    reporter = Reporter()
    _reject_unknown(
        roadmap,
        {
            "schema_version",
            "kind",
            "roadmap_id",
            "title",
            "lens",
            "planning_profile",
            "stage_order",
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

    if roadmap.get("schema_version") != "1.1":
        reporter.error("schema-version", "schema_version", "expected '1.1'")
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
    _require_text(openspec, "version", reporter, "openspec")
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
    if main_specs_mode == "snapshot":
        _require_text(main_specs, "captured_at", reporter, "main_specs_baseline")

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
        _require_text(capability, "purpose", reporter, path)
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

    changes_list = _as_list(roadmap.get("changes"), reporter, "changes")
    changes: Dict[str, Dict[str, Any]] = {}
    order_to_change: Dict[int, str] = {}
    graph: Dict[str, List[str]] = {}
    dependencies_by_change: Dict[str, Dict[str, Tuple[str, str]]] = {}
    cap_history: Dict[str, List[Tuple[int, str, str]]] = {}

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
                "depends_on",
                "capability_impacts",
                "sizing_exception",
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
                    "requirement_ops",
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
            if effect == "introduce" and any(
                op_name != "ADDED" for op_name in op_names
            ):
                reporter.error(
                    "introduce-op-mismatch",
                    "{}.requirement_ops".format(impact_path),
                    "introduce impacts may contain only ADDED operations",
                )
            if effect == "retire" and (
                not op_names or any(op_name != "REMOVED" for op_name in op_names)
            ):
                reporter.error(
                    "retire-op-mismatch",
                    "{}.requirement_ops".format(impact_path),
                    "retire impacts may contain only REMOVED operations",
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
                if seed_name:
                    seed_names.append(seed_name)
                _require_text(seed, "behavior", reporter, seed_path)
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
            for operation in impact.get("requirement_ops", []):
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
            duplicate_targets = sorted(
                name
                for name, count in Counter(expected_targets).items()
                if count > 1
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
        if set(spec_caps) != set(touched) or len(spec_caps) != len(set(spec_caps)):
            reporter.error(
                "spec-capability-coverage",
                "{}.artifact_brief.specs".format(path),
                "must contain exactly one specs brief for every new/modified capability",
            )
        if seed_count > 10:
            reporter.warning(
                "too-many-deltas",
                "{}.artifact_brief.specs".format(path),
                "{} requirement seeds exceed OpenSpec's 10-delta split guidance".format(
                    seed_count
                ),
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
    for name, dependencies in graph.items():
        for dependency in dependencies:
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
        for change_name in milestone_changes:
            if change_name not in changes:
                reporter.error(
                    "unknown-milestone-change", "{}.changes".format(path), str(change_name)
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
