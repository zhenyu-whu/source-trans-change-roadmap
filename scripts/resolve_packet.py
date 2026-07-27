#!/usr/bin/env python3
"""Fail closed on source drift, then materialize exact source excerpts for one change."""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from index_sources import (
    build_document,
    discover_from_descriptors,
    resolve_portable_path,
)
from validate_roadmap import (
    _canonical_digest,
    load_json,
    operation_target,
    requirement_operation_digest,
    requirement_operation_conflicts,
    requirement_seed_digest,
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
    for impact in change["capability_impacts"]:
        capability_id = impact["capability"]
        expected = impact["expected_base"]
        relative_path = expected["spec_path"]
        path = resolve_portable_path(root, relative_path)
        exists = path.is_file()
        actual_state = "present" if exists else "absent"
        actual_sha: Optional[str] = None
        headings: List[str] = []
        if exists:
            try:
                raw = path.read_bytes()
                actual_sha = hashlib.sha256(raw).hexdigest()
                headings = _requirement_headings(raw.decode("utf-8"))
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
            "requirement_headings": headings,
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
                if op in {"MODIFIED", "REMOVED"} and requirement not in heading_set:
                    failures.append(
                        {
                            "code": "requirement-base-missing",
                            "capability": capability_id,
                            "path": relative_path,
                            "requirement": requirement,
                            "message": "{} targets must exist in live main specs".format(op),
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


def _resolve_phase_gates(
    root: Path,
    roadmap: Dict[str, Any],
    change: Dict[str, Any],
    gate_states: Optional[List[Dict[str, Any]]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Recompute every applicable stage milestone from current attestations."""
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


def resolve(
    root: Path,
    roadmap: Dict[str, Any],
    source_index: Dict[str, Any],
    change_name: str,
    gate_states: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    validation = validate_roadmap(roadmap, source_index, strict=False)
    if not validation["valid"]:
        raise ValueError(
            "canonical roadmap is invalid: {}".format(
                json.dumps(validation["summary"], ensure_ascii=False)
            )
        )
    change = next(
        (item for item in roadmap["changes"] if item["name"] == change_name), None
    )
    if not change:
        raise ValueError("unknown change '{}'".format(change_name))

    phase_gate_snapshot, phase_gate_failures = _resolve_phase_gates(
        root.resolve(), roadmap, change, gate_states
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

    current_documents, failures = _fresh_index(root.resolve(), source_index)
    if failures:
        return {
            "ok": False,
            "error_type": "freshness_failure",
            "change": change_name,
            "failures": failures,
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
    return {
        "ok": True,
        "kind": "resolved-change-packet",
        "change": change_name,
        "intent": change["intent"],
        "source_set_digest": source_index["source_set_digest"],
        "warnings": source_index.get("warnings", []),
        "main_specs_snapshot": main_specs_snapshot,
        "phase_gate_snapshot": phase_gate_snapshot,
        "dependency_gates": change["depends_on"],
        "capability_impacts": change["capability_impacts"],
        "refinement_contracts": refinement_contracts,
        "artifact_order": ["proposal", "specs", "design", "tasks"],
        "artifacts": {
            "proposal": proposal,
            "specs": specs,
            "design": design,
            "tasks": tasks,
        },
    }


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
                "The delivery-stage milestone is not fully evidenced. Stop before propose and refresh every required change attestation."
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

    lines: List[str] = [
        "# Resolved Source Packet: `{}`".format(payload["change"]),
        "",
        "- Freshness: **PASS**",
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
        "--gate-state",
        action="append",
        default=[],
        help="Repeat for each applicable stage-gate state JSON file.",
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
