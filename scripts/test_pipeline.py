#!/usr/bin/env python3
"""Standard-library tests for the source-roadmap packet pipeline."""

import copy
import base64
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from index_sources import (
    build_source_index,
    build_source_index_from_inputs,
)
from render_outputs import render
from safe_output import SafeOutputTree
from openspec_delta import (
    is_openspec_generated_placeholder_purpose,
    is_placeholder_purpose,
    parse_delta_spec,
    parse_main_spec,
)
import openspec_runtime as openspec_runtime_module
from openspec_runtime import (
    OpenSpecExecutionError,
    openspec_version,
    replay_forward_workspace,
    run_archive_with_mutation_audit,
)
import resolve_packet as resolve_packet_module
from resolve_packet import (
    _archived_change_directory,
    _fresh_index,
    _gate_state_digest,
    _outcome_receipt_digest,
    _resolve_main_specs,
    _safe_directory_digest,
    _source_markdown,
    _verify_archived_delta,
    _verify_cumulative_archived_sync,
    as_markdown,
    resolve,
)
from validate_roadmap import (
    Reporter,
    _canonical_digest,
    _checked_sections_digest,
    _content_sha256,
    _forward_artifact_set_digest,
    _forward_archive_contract,
    _validate_forward_delta_contract,
    _validate_legacy_source_evidence_corrections,
    _forward_test_digest,
    compute_skill_tree_sha256,
    current_skill_nested_commit,
    legacy_outline_slot_digest,
    operation_target,
    roadmap_expansion_digest,
    roadmap_outline_projection,
    requirement_operation_digest,
    requirement_seed_digest,
    requirement_summary_digest,
    revised_expansion_binding,
    validate_outline,
    validate_roadmap,
)


class PacketPipelineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(
            prefix="source-roadmap-test-", dir="/tmp"
        )
        self.root = Path(self.temp.name)
        self.trust_temp = tempfile.TemporaryDirectory(
            prefix="source-roadmap-external-trust-", dir="/tmp"
        )
        self.trust_root = Path(self.trust_temp.name)
        self.gate_trust_policy_path = (
            self.trust_root / "gate-trust-policy.json"
        )
        docs = self.root / "docs"
        docs.mkdir()
        self.source = docs / "source.md"
        self.source.write_text(
            """# Product baseline

## Current behavior

The system provides an observable example behavior.

## Delivery goal

The first delivery proves the behavior end to end.

## Technical constraints

The implementation uses generated contracts and repeatable fixtures.

Historical reference: `docs/old-source.md`.
""",
            encoding="utf-8",
        )
        self.index = build_source_index(
            self.root,
            [self.source],
            [("docs/old-source.md", "docs/source.md")],
        )
        document = self.index["documents"][0]
        sections = {section["title"]: section for section in document["sections"]}

        def ref(
            title: str,
            use_for: str,
            read_class: str = "must-read",
        ):
            section = sections[title]
            return {
                "doc_id": document["doc_id"],
                "section_id": section["section_id"],
                "content_sha256": section["content_sha256"],
                "use_for": use_for,
                "read_class": read_class,
                "rationale": "Test evidence for {}.".format(use_for),
            }

        def contract(use_for: str, must_title: str):
            return {
                "must_read": [ref(must_title, use_for)],
                "related_read": [
                    ref("Technical constraints", use_for, "related-read")
                ],
                "negative_and_deferred_read": [],
                "resolution_notes": [
                    "Use Must Read for behavior and Related Read for implementation context."
                ],
            }

        self.ref = ref
        self.contract = contract
        self.roadmap = {
            "schema_version": "1.2",
            "kind": "openspec-change-roadmap",
            "skill_provenance": {
                "name": "source-trans-change-roadmap",
                "nested_repo_commit": current_skill_nested_commit(),
                "skill_tree_sha256": compute_skill_tree_sha256(),
                "schema_version": "1.2",
            },
            "roadmap_id": "example-roadmap",
            "title": "Example roadmap",
            "lens": "vertical-slice",
            "planning_profile": "generic",
            "stage_order": ["p0", "p1"],
            "stage_gates": [],
            "openspec": {"version": "1.6.0", "schema": "spec-driven"},
            "main_specs_baseline": {
                "mode": "recompute-at-propose",
                "spec_root": "openspec/specs",
                "on_mismatch": "stop-and-replan",
                "captured_at": "2026-07-27T00:00:00Z",
                "snapshots": [],
                "required_checks": [
                    "capability-spec-existence",
                    "content-sha256",
                    "requirement-headings",
                ],
            },
            "source_set_digest": self.index["source_set_digest"],
            "source_authority": [
                {
                    "doc_id": document["doc_id"],
                    "rank": 1,
                    "scope": "product behavior and constraints",
                    "rationale": "The test document is the sole baseline.",
                }
            ],
            "capabilities": [
                {
                    "id": "example-behavior",
                    "title": "Example behavior",
                    "purpose": "Expose one observable and testable example behavior.",
                    "lifecycle": "new",
                    "introduced_by": "add-example-behavior",
                    "includes": ["Observable example outcome"],
                    "excludes": ["Unrelated behavior"],
                    "source_refs": [ref("Current behavior", "capability")],
                }
            ],
            "changes": [
                {
                    "name": "add-example-behavior",
                    "kind": "behavior-change",
                    "order": 1,
                    "title": "Add example behavior",
                    "intent": "Deliver one observable example behavior end to end.",
                    "stage": "p0",
                    "forward_test_roles": [
                        "root",
                        "middle",
                        "high-risk",
                    ],
                    "depends_on": [],
                    "capability_impacts": [
                        {
                            "capability": "example-behavior",
                            "capability_effect": "introduce",
                            "requirement_ops": [
                                {
                                    "op": "ADDED",
                                    "requirement": "Expose the example",
                                }
                            ],
                            "requirement_summaries": [],
                            "requirement_refinements": [],
                            "expected_base": {
                                "state": "absent",
                                "spec_path": "openspec/specs/example-behavior/spec.md",
                                "sha256": None,
                            },
                        }
                    ],
                    "scope": {
                        "in": ["The example behavior"],
                        "out": ["Other product behavior"],
                    },
                    "enablers": ["generated-contract-foundation"],
                    "artifact_brief": {
                        "proposal": {
                            "must_state": ["Keep one delivery intent."],
                            "source_contract": contract(
                                "proposal", "Delivery goal"
                            ),
                        },
                        "specs": [
                            {
                                "capability": "example-behavior",
                                "source_contract": contract(
                                    "specs", "Current behavior"
                                ),
                                "requirement_seeds": [
                                    {
                                        "name": "Expose the example",
                                        "behavior": "The system SHALL expose the documented outcome.",
                                        "scenario_obligations": [
                                            "A valid use succeeds",
                                            "An invalid use is rejected",
                                        ],
                                        "source_refs": [
                                            ref("Current behavior", "specs")
                                        ],
                                    }
                                ],
                            }
                        ],
                        "design": {
                            "decisions": ["Use generated contracts and fixtures."],
                            "source_contract": contract(
                                "design", "Current behavior"
                            ),
                        },
                        "tasks": {
                            "acceptance": ["Exercise the end-to-end outcome."],
                            "source_contract": contract(
                                "tasks", "Delivery goal"
                            ),
                        },
                    },
                    "verification": ["Strict OpenSpec validation passes."],
                    "risks": [],
                    "open_questions": [],
                }
            ],
            "enablers": [
                {
                    "id": "generated-contract-foundation",
                    "title": "Generated contract foundation",
                    "outcome": "Support the behavior without becoming a no-delta change.",
                    "supports_changes": ["add-example-behavior"],
                    "source_refs": [
                        ref("Current behavior", "enabler")
                    ],
                }
            ],
            "milestones": [
                {
                    "id": "p0-end-to-end",
                    "title": "P0 end to end",
                    "stage": "p0",
                    "outcome": "Prove the observable behavior end to end.",
                    "changes": ["add-example-behavior"],
                    "verification": ["The behavior is demonstrable."],
                    "source_refs": [ref("Delivery goal", "milestone")],
                }
            ],
            "deferred": [],
            "phase_guardrails": [],
            "coverage": {
                "assignments": [
                    {
                        "section_id": section["section_id"],
                        "classification": (
                            "required"
                            if title in {"Current behavior", "Delivery goal"}
                            else "related"
                            if title == "Technical constraints"
                            else "unassigned"
                        ),
                        "capabilities": (
                            ["example-behavior"]
                            if title in {"Current behavior", "Delivery goal"}
                            else []
                        ),
                        "rationale": "Explicit test inventory assignment.",
                    }
                    for title, section in sections.items()
                ],
                "notes": ["Every indexed section is explicitly classified."],
            },
        }
        self._refresh_selection(self.roadmap)

    def _set_main_spec_snapshot(
        self, roadmap, capability: str, content: str
    ) -> Dict[str, Any]:
        raw = content.encode("utf-8")
        snapshot = {
            "capability": capability,
            "spec_path": "{}/{}/spec.md".format(
                roadmap["main_specs_baseline"]["spec_root"].rstrip("/"),
                capability,
            ),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "content_base64": base64.b64encode(raw).decode("ascii"),
        }
        existing = roadmap["main_specs_baseline"].setdefault(
            "snapshots", []
        )
        existing[:] = [
            item
            for item in existing
            if item.get("capability") != capability
        ]
        existing.append(snapshot)
        roadmap["main_specs_baseline"]["captured_at"] = (
            "2026-07-27T00:00:00Z"
        )
        return snapshot

    def _materialize_base_archive(
        self,
        roadmap,
        *,
        behavior: str = (
            "The system SHALL expose the documented outcome."
        ),
    ) -> Path:
        capability = "example-behavior"
        change_name = "add-example-behavior"
        scenarios = (
            "#### Scenario: A valid use succeeds\n\n"
            "- **WHEN** the scenario is exercised\n"
            "- **THEN** the normative behavior is observed\n\n"
            "#### Scenario: An invalid use is rejected\n\n"
            "- **WHEN** the scenario is exercised\n"
            "- **THEN** the normative behavior is observed\n"
        )
        requirement = (
            "### Requirement: Expose the example\n\n"
            "{}\n\n{}".format(behavior, scenarios)
        )
        archive = (
            self.root
            / "openspec"
            / "changes"
            / "archive"
            / "2026-07-27-add-example-behavior"
        )
        delta_path = (
            archive / "specs" / capability / "spec.md"
        )
        delta_path.parent.mkdir(parents=True, exist_ok=True)
        delta_path.write_text(
            "## ADDED Requirements\n\n{}".format(requirement),
            encoding="utf-8",
        )
        (archive / ".openspec.yaml").write_text(
            "schema: {}\n".format(
                roadmap["openspec"]["schema"]
            ),
            encoding="utf-8",
        )
        for filename, content in (
            (
                "proposal.md",
                "# Proposal\n\nDeliver the source-backed example.\n",
            ),
            (
                "design.md",
                "# Design\n\nPreserve the declared behavior contract.\n",
            ),
            (
                "tasks.md",
                "# Tasks\n\n- [x] Implement and verify the behavior.\n",
            ),
        ):
            (archive / filename).write_text(
                content, encoding="utf-8"
            )
        main = (
            self.root
            / "openspec"
            / "specs"
            / capability
            / "spec.md"
        )
        main.parent.mkdir(parents=True, exist_ok=True)
        purpose = next(
            item["purpose"]
            for item in roadmap["capabilities"]
            if item["id"] == capability
        )
        main.write_text(
            "# {} Specification\n\n"
            "## Purpose\n\n{}\n\n"
            "## Requirements\n\n{}".format(
                capability, purpose, requirement
            ),
            encoding="utf-8",
        )
        return archive

    def _same_stage_overlay_roadmap(self):
        roadmap = copy.deepcopy(self.roadmap)
        target = self._append_modified_overlay(
            roadmap,
            name="refine-example-behavior",
            order=2,
            stage="p0",
            depends_on=[
                {
                    "change": "add-example-behavior",
                    "type": "behavior-baseline",
                    "gate": "archived",
                    "rationale": (
                        "The refinement requires the archived baseline."
                    ),
                }
            ],
            behavior=(
                "The system SHALL expose the refined source-backed "
                "example behavior."
            ),
        )
        roadmap["milestones"][0]["changes"].append(target)
        self._refresh_selection(roadmap)
        return roadmap, target

    def _refresh_selection(self, roadmap) -> None:
        for change in roadmap["changes"]:
            seeds_by_capability = {
                spec["capability"]: {
                    seed["name"]: seed
                    for seed in spec["requirement_seeds"]
                }
                for spec in change["artifact_brief"]["specs"]
            }
            for impact in change["capability_impacts"]:
                summaries = []
                for operation in impact["requirement_ops"]:
                    target = (
                        operation_target(operation)
                        or operation.get("requirement")
                        or operation.get("from")
                    )
                    summary = {
                        "op": operation["op"],
                        "summary": "Atomic obligation for {}.".format(
                            target
                        ),
                    }
                    summary["summary_sha256"] = requirement_summary_digest(
                        change["name"],
                        impact["capability"],
                        summary,
                    )
                    summaries.append(summary)
                impact["requirement_summaries"] = summaries

        winner = roadmap_outline_projection(roadmap, "A")
        winner_digest = _canonical_digest(winner)
        for change in roadmap["changes"]:
            seeds_by_capability = {
                spec["capability"]: {
                    seed["name"]: seed
                    for seed in spec["requirement_seeds"]
                }
                for spec in change["artifact_brief"]["specs"]
            }
            for impact in change["capability_impacts"]:
                refinements = []
                for summary, operation in zip(
                    impact["requirement_summaries"],
                    impact["requirement_ops"],
                ):
                    target = operation_target(operation)
                    seed = (
                        seeds_by_capability.get(
                            impact["capability"], {}
                        ).get(target)
                        if target is not None
                        else None
                    )
                    refinements.append(
                        {
                            "outline_sha256": winner_digest,
                            "summary_sha256": summary[
                                "summary_sha256"
                            ],
                            "operation_sha256": requirement_operation_digest(
                                change["name"],
                                impact["capability"],
                                operation,
                            ),
                            "seed_sha256": (
                                requirement_seed_digest(
                                    change["name"],
                                    impact["capability"],
                                    seed,
                                )
                                if seed is not None
                                else None
                            ),
                            "kind": "exact",
                            "rationale": "The compact obligation maps to one atomic operation.",
                            "source_refs": [],
                            "qa_disposition": None,
                        }
                    )
                impact["requirement_refinements"] = refinements

        winner = roadmap_outline_projection(roadmap, "A")
        winner_digest = _canonical_digest(winner)
        outlines = [winner]
        for anonymous_id in ("B", "C"):
            alternative = copy.deepcopy(winner)
            alternative["anonymous_id"] = anonymous_id
            outlines.append(alternative)
        validations = [
            {
                "anonymous_id": outline["anonymous_id"],
                "outline_sha256": _canonical_digest(outline),
                "report": validate_outline(outline, self.index, strict=True),
            }
            for outline in outlines
        ]
        candidates = []
        for anonymous_id, score in (("A", 5), ("B", 4), ("C", 3)):
            candidates.append(
                {
                    "anonymous_id": anonymous_id,
                    "vetoes": [],
                    "scores": {
                        "source_fidelity": score,
                        "capability_quality": score,
                        "change_sizing": score,
                        "dependency_quality": score,
                        "propose_readiness": score,
                        "usability": score,
                    },
                    "weighted_total": score * 20,
                    "strengths": ["A deterministic strength."],
                    "weaknesses": ["A bounded weakness."],
                    "required_corrections": [],
                    "coverage_risk": "Review explicit section assignments.",
                    "lifecycle_risk": "Review every last-touch gate.",
                    "forward_test": "Resolve and strict-validate the representative change.",
                }
            )

        def evidence_sections_for_full(change):
            result = set()

            def visit(value):
                if isinstance(value, dict):
                    section_id = value.get("section_id")
                    if isinstance(section_id, str):
                        result.add(section_id)
                    for nested in value.values():
                        visit(nested)
                elif isinstance(value, list):
                    for nested in value:
                        visit(nested)

            visit(change["artifact_brief"])
            return sorted(result)

        def forward_entry(phase, outline, role, change_name):
            change_prefix = "openspec/changes/{}/".format(change_name)
            artifact_values = [
                (
                    "proposal",
                    change_prefix + "proposal.md",
                    "# Proposal\n\nDeliver {}.\n".format(change_name),
                ),
                (
                    "design",
                    change_prefix + "design.md",
                    "# Design\n\nUse the source-backed contract.\n",
                ),
                (
                    "tasks",
                    change_prefix + "tasks.md",
                    "# Tasks\n\n- [ ] Implement and verify.\n",
                ),
                (
                    "change-config",
                    change_prefix + ".openspec.yaml",
                    "schema: spec-driven\n",
                ),
                (
                    "workspace-config",
                    "openspec/config.yaml",
                    "schema: spec-driven\n",
                ),
            ]
            if phase == "historical-comparison":
                candidate_change = next(
                    change
                    for change in outline["changes"]
                    if change["name"] == change_name
                )
                capability_ids = [
                    impact["capability"]
                    for impact in candidate_change["capability_impacts"]
                ]
                impacts = {
                    impact["capability"]: impact
                    for impact in candidate_change["capability_impacts"]
                }
                section_ids = candidate_change["evidence_sections"]
                expansion_binding = None
            else:
                full_change = next(
                    change
                    for change in roadmap["changes"]
                    if change["name"] == change_name
                )
                capability_ids = [
                    impact["capability"]
                    for impact in full_change["capability_impacts"]
                ]
                impacts = {
                    impact["capability"]: impact
                    for impact in full_change["capability_impacts"]
                }
                section_ids = evidence_sections_for_full(full_change)
                expansion_binding = revised_expansion_binding(
                    roadmap, full_change
                )
            for capability_id in capability_ids:
                impact = impacts[capability_id]
                sections_by_operation = {
                    "ADDED": [],
                    "MODIFIED": [],
                    "REMOVED": [],
                    "RENAMED": [],
                }
                main_blocks = []
                if phase == "historical-comparison":
                    summaries = impact.get("requirement_summaries", [])
                    for operation_index, summary in enumerate(
                        summaries, start=1
                    ):
                        operation_name = summary["op"]
                        old_name = "Historical existing evidence {}".format(
                            operation_index
                        )
                        new_name = "Historical evidence {}".format(
                            operation_index
                        )
                        if operation_name == "RENAMED":
                            sections_by_operation["RENAMED"].append(
                                "- FROM: `### Requirement: {}`\n"
                                "- TO: `### Requirement: {}`".format(
                                    old_name,
                                    "Historical renamed evidence {}".format(
                                        operation_index
                                    ),
                                )
                            )
                        elif operation_name == "REMOVED":
                            sections_by_operation["REMOVED"].append(
                                "### Requirement: {}\n\n"
                                "**Reason**: Forward-test removal.\n\n"
                                "**Migration**: Use the replacement contract.".format(
                                    old_name
                                )
                            )
                        else:
                            target_name = (
                                new_name
                                if operation_name == "ADDED"
                                else old_name
                            )
                            scenario_name = (
                                "Historical strict validation {}".format(
                                    operation_index
                                )
                                if operation_name == "ADDED"
                                else "Existing baseline {}".format(
                                    operation_index
                                )
                            )
                            sections_by_operation[operation_name].append(
                                "### Requirement: {}\n\n"
                                "The system SHALL preserve historical source fidelity.\n\n"
                                "#### Scenario: {}\n\n"
                                "- **WHEN** the historical change is validated\n"
                                "- **THEN** validation passes".format(
                                    target_name, scenario_name
                                )
                            )
                        if operation_name in {
                            "MODIFIED",
                            "REMOVED",
                            "RENAMED",
                        }:
                            main_blocks.append(
                                "### Requirement: {}\n\n"
                                "The system SHALL preserve the existing baseline.\n\n"
                                "#### Scenario: Existing baseline {}\n\n"
                                "- **WHEN** the baseline is used\n"
                                "- **THEN** it remains valid".format(
                                    old_name, operation_index
                                )
                            )
                else:
                    seeds = {
                        seed["name"]: seed
                        for spec in full_change["artifact_brief"]["specs"]
                        if spec["capability"] == capability_id
                        for seed in spec["requirement_seeds"]
                    }
                    rename_targets = {
                        operation["to"]
                        for operation in impact["requirement_ops"]
                        if operation["op"] == "RENAMED"
                    }
                    for operation in impact["requirement_ops"]:
                        operation_name = operation["op"]
                        if operation_name in {"ADDED", "MODIFIED"}:
                            requirement_name = operation["requirement"]
                            seed = seeds[requirement_name]
                            scenarios = "\n\n".join(
                                "#### Scenario: {}\n\n"
                                "- **WHEN** the scenario is exercised\n"
                                "- **THEN** the normative behavior is observed".format(
                                    obligation
                                )
                                for obligation in seed[
                                    "scenario_obligations"
                                ]
                            )
                            sections_by_operation[operation_name].append(
                                "### Requirement: {}\n\n{}\n\n{}".format(
                                    requirement_name,
                                    seed["behavior"],
                                    scenarios,
                                )
                            )
                        elif operation_name == "REMOVED":
                            sections_by_operation["REMOVED"].append(
                                "### Requirement: {}\n\n"
                                "**Reason**: {}\n\n"
                                "**Migration**: {}".format(
                                    operation["requirement"],
                                    operation["reason"],
                                    operation["migration"],
                                )
                            )
                        else:
                            sections_by_operation["RENAMED"].append(
                                "- FROM: `### Requirement: {}`\n"
                                "- TO: `### Requirement: {}`".format(
                                    operation["from"], operation["to"]
                                )
                            )
                        if operation_name in {
                            "MODIFIED",
                            "REMOVED",
                            "RENAMED",
                        } and not (
                            operation_name == "MODIFIED"
                            and operation["requirement"]
                            in rename_targets
                        ):
                            old_name = (
                                operation["from"]
                                if operation_name == "RENAMED"
                                else operation["requirement"]
                            )
                            if operation_name == "RENAMED":
                                seed = seeds[operation["to"]]
                                baseline_behavior = seed["behavior"]
                                baseline_scenarios = seed[
                                    "scenario_obligations"
                                ]
                            elif operation_name == "MODIFIED":
                                seed = seeds[operation["requirement"]]
                                baseline_behavior = (
                                    "The system SHALL preserve the existing baseline."
                                )
                                baseline_scenarios = seed[
                                    "scenario_obligations"
                                ]
                            else:
                                baseline_behavior = (
                                    "The system SHALL preserve the existing baseline."
                                )
                                baseline_scenarios = ["Existing baseline"]
                            main_blocks.append(
                                "### Requirement: {}\n\n{}\n\n{}".format(
                                    old_name,
                                    baseline_behavior,
                                    "\n\n".join(
                                        "#### Scenario: {}\n\n"
                                        "- **WHEN** the baseline is exercised\n"
                                        "- **THEN** it remains valid".format(
                                            scenario
                                        )
                                        for scenario in baseline_scenarios
                                    ),
                                )
                            )
                removal_operations = (
                    impact.get("requirement_summaries", [])
                    if phase == "historical-comparison"
                    else impact.get("requirement_ops", [])
                )
                if (
                    impact.get("capability_effect") == "evolve"
                    and any(
                        operation.get("op") == "REMOVED"
                        for operation in removal_operations
                        if isinstance(operation, dict)
                    )
                ):
                    main_blocks.append(
                        "### Requirement: Retained baseline\n\n"
                        "The system SHALL retain an unaffected baseline requirement.\n\n"
                        "#### Scenario: Retain unaffected behavior\n\n"
                        "- **WHEN** the removed behavior is archived\n"
                        "- **THEN** the unaffected behavior remains"
                    )
                delta_content = "\n\n".join(
                    "## {} Requirements\n\n{}".format(
                        operation_name,
                        "\n\n".join(sections_by_operation[operation_name]),
                    )
                    for operation_name in (
                        "ADDED",
                        "MODIFIED",
                        "REMOVED",
                        "RENAMED",
                    )
                    if sections_by_operation[operation_name]
                ) + "\n"
                artifact_values.append(
                    (
                        "delta-spec",
                        change_prefix
                        + "specs/{}/spec.md".format(capability_id),
                        delta_content,
                    )
                )
                if impact.get("capability_effect") in {
                    "evolve",
                    "retire",
                }:
                    if not main_blocks:
                        main_blocks.append(
                            "### Requirement: Existing baseline\n\n"
                            "The system SHALL retain an existing baseline.\n\n"
                            "#### Scenario: Existing baseline\n\n"
                            "- **WHEN** the baseline is read\n"
                            "- **THEN** it remains available"
                        )
                    artifact_values.append(
                        (
                            "main-spec",
                            "openspec/specs/{}/spec.md".format(
                                capability_id
                            ),
                            "# {} Specification\n\n"
                            "## Purpose\n\n"
                            "This forward-test baseline verifies strict OpenSpec "
                            "validation and archive replay without weakening the "
                            "production contract.\n\n"
                            "## Requirements\n\n{}\n".format(
                                capability_id,
                                "\n\n".join(main_blocks),
                            ),
                        )
                    )
            artifacts = [
                {
                    "kind": kind,
                    "path": path,
                    "content": content,
                    "content_sha256": _content_sha256(content),
                }
                for kind, path, content in artifact_values
            ]
            artifact_set_digest = _forward_artifact_set_digest(
                artifacts
            )
            archive_contract = {
                "capability_effects": {
                    capability_id: impacts[capability_id][
                        "capability_effect"
                    ]
                    for capability_id in capability_ids
                },
                "purpose_seeds": {
                    capability_id: next(
                        capability["purpose"]
                        for capability in (
                            outline["capabilities"]
                            if phase == "historical-comparison"
                            else roadmap["capabilities"]
                        )
                        if capability["id"] == capability_id
                    )
                    for capability_id in capability_ids
                },
            }
            replay_result = replay_forward_workspace(
                artifacts,
                artifact_set_digest,
                change_name,
                roadmap["openspec"]["version"],
                archive_contract,
            )
            raw_report = replay_result["change_validation"]["stdout"]
            checked_sections = [
                {
                    "section_id": section_id,
                    "content_sha256": next(
                        section["content_sha256"]
                        for document in self.index["documents"]
                        for section in document["sections"]
                        if section["section_id"] == section_id
                    ),
                }
                for section_id in section_ids
            ]
            entry = {
                "phase": phase,
                "anonymous_id": outline["anonymous_id"],
                "role": role,
                "change": change_name,
                "outline_sha256": _canonical_digest(outline),
                "expansion_binding": expansion_binding,
                "artifacts": artifacts,
                "artifact_set_sha256": artifact_set_digest,
                "validation": {
                    "status": "PASS",
                    "command": [
                        "openspec",
                        "validate",
                        change_name,
                        "--strict",
                        "--json",
                    ],
                    "artifact_set_sha256": artifact_set_digest,
                    "raw_report_json": raw_report,
                    "raw_report_sha256": _content_sha256(raw_report),
                },
                "archive_replay": {
                    "status": "PASS",
                    "command": [
                        "openspec",
                        "archive",
                        change_name,
                        "-y",
                        "--json",
                    ],
                    "post_validation_command": [
                        "openspec",
                        "validate",
                        "--specs",
                        "--strict",
                        "--json",
                    ],
                    "purpose_remediation_required": list(
                        replay_result["purpose_remediation_required"]
                    ),
                    "purpose_remediation": list(
                        replay_result["purpose_remediation"]
                    ),
                    "raw_archive_post_state_sha256": replay_result[
                        "raw_archive_post_state_sha256"
                    ],
                    "raw_archive_closed_world_sha256": replay_result[
                        "raw_archive_closed_world_sha256"
                    ],
                    "remediated_closed_world_sha256": replay_result[
                        "remediated_closed_world_sha256"
                    ],
                    "expected_post_state_sha256": replay_result[
                        "expected_post_state_sha256"
                    ],
                },
                "source_fidelity": {
                    "status": "PASS",
                    "checked_sections": checked_sections,
                    "checked_sections_sha256": _checked_sections_digest(
                        checked_sections
                    ),
                },
            }
            entry["evidence_sha256"] = _forward_test_digest(entry)
            return entry

        historical_candidates = {"A"}
        ordered_candidates = sorted(
            candidates,
            key=lambda candidate: (
                -candidate["weighted_total"],
                candidate["anonymous_id"],
            ),
        )
        if (
            ordered_candidates[0]["weighted_total"]
            - ordered_candidates[1]["weighted_total"]
            < 5
        ):
            historical_candidates.add(
                ordered_candidates[1]["anonymous_id"]
            )
        outline_map = {
            outline["anonymous_id"]: outline for outline in outlines
        }
        forward_tests = []
        for anonymous_id in sorted(historical_candidates):
            outline = outline_map[anonymous_id]
            role_change = {
                role: next(
                    (
                        change["name"]
                        for change in outline["changes"]
                        if role
                        in change.get("forward_test_roles", [])
                    ),
                    outline["changes"][0]["name"],
                )
                for role in ("root", "middle", "high-risk")
            }
            for role in ("root", "middle", "high-risk"):
                forward_tests.append(
                    forward_entry(
                        "historical-comparison",
                        outline,
                        role,
                        role_change[role],
                    )
                )
        for role in ("root", "middle", "high-risk"):
            change_name = next(
                change["name"]
                for change in roadmap["changes"]
                if role in change["forward_test_roles"]
            )
            forward_tests.append(
                forward_entry(
                    "revised-expansion",
                    winner,
                    role,
                    change_name,
                )
            )
        evaluation_results = []
        for entry in forward_tests:
            result = {
                "phase": entry["phase"],
                "anonymous_id": entry["anonymous_id"],
                "role": entry["role"],
                "evidence_sha256": entry["evidence_sha256"],
                "strict_status": "PASS",
                "independent_quality_status": "PASS",
                "rationale": "Independent review found an atomic, source-faithful handoff.",
            }
            result["result_sha256"] = _canonical_digest(result)
            evaluation_results.append(result)
        forward_evaluation = {
            "required_historical_candidates": sorted(
                historical_candidates
            ),
            "results": evaluation_results,
            "selected_candidate": "A",
            "selection_lock": "confirmed",
            "selection_rationale": "The selected outline passes both historical and revised independent checks.",
        }
        forward_evaluation["evaluation_sha256"] = _canonical_digest(
            forward_evaluation
        )
        roadmap["selection_evidence"] = {
            "protocol": "anonymous-outline-v2",
            "outlines": outlines,
            "validations": validations,
            "evaluation": {
                "schema_version": "1.0",
                "kind": "blind-outline-evaluation",
                "candidates": candidates,
                "selected_candidate": "A",
                "selection_rationale": "A has the strongest blinded score.",
                "required_corrections": [],
                "confidence": "high",
            },
            "winner": {
                "anonymous_id": "A",
                "outline_sha256": winner_digest,
                "expansion_verified": True,
            },
            "outline_compatibility": {
                "mode": "native-v1.2",
                "outline_sha256": winner_digest,
                "allowed_extensions": [],
                "dependency_corrections": [],
                "source_evidence_corrections": [],
                "migration_verified": True,
            },
            "forward_tests": forward_tests,
            "forward_test_evaluation": forward_evaluation,
            "preserved_legacy_outlines": [],
            "borrow_record": [],
        }

    def _add_p1_change(self, roadmap) -> str:
        change_name = "add-example-observation"
        capability_id = "example-observation"
        capability = copy.deepcopy(roadmap["capabilities"][0])
        capability.update(
            {
                "id": capability_id,
                "title": "Example observation",
                "purpose": "Expose a second observable outcome.",
                "introduced_by": change_name,
            }
        )
        roadmap["capabilities"].append(capability)
        change = copy.deepcopy(roadmap["changes"][0])
        change.update(
            {
                "name": change_name,
                "order": 2,
                "title": "Add example observation",
                "intent": "Deliver a second observable example outcome.",
                "stage": "p1",
                "forward_test_roles": [],
                "depends_on": [
                    {
                        "change": "add-example-behavior",
                        "type": "phase-gate",
                        "gate": "outcome-verified",
                        "rationale": "P1 starts only after the complete P0 outcome is evidenced.",
                    }
                ],
            }
        )
        impact = change["capability_impacts"][0]
        impact["capability"] = capability_id
        impact["requirement_ops"][0][
            "requirement"
        ] = "Expose the observation"
        impact["expected_base"][
            "spec_path"
        ] = "openspec/specs/{}/spec.md".format(capability_id)
        spec = change["artifact_brief"]["specs"][0]
        spec["capability"] = capability_id
        spec["requirement_seeds"][0][
            "name"
        ] = "Expose the observation"
        roadmap["changes"].append(change)
        roadmap["enablers"][0]["supports_changes"].append(change_name)
        roadmap["milestones"].append(
            {
                "id": "p1-observation",
                "title": "P1 observation",
                "stage": "p1",
                "outcome": "Prove the second behavior.",
                "changes": [change_name],
                "verification": ["The observation is demonstrable."],
                "source_refs": [
                    self.ref("Delivery goal", "milestone")
                ],
            }
        )
        for assignment in roadmap["coverage"]["assignments"]:
            if assignment["classification"] == "required":
                assignment["capabilities"].append(capability_id)
        roadmap["stage_gates"] = [
            {
                "id": "p0-to-p1",
                "from_stage": "p0",
                "to_stage": "p1",
                "after_change": "add-example-behavior",
                "milestone": "p0-end-to-end",
                "requirements": [
                    {
                        "change": "add-example-behavior",
                        "gate": "archived",
                    }
                ],
                "dependency_type": "phase-gate",
                "gate": "outcome-verified",
                "rationale": "P1 is blocked until every P0 milestone change is archived and its outcome is evidenced.",
                "required_evidence": ["end-to-end-outcome"],
            }
        ]
        self._refresh_selection(roadmap)
        return change_name

    def _append_modified_overlay(
        self,
        roadmap,
        *,
        name,
        order,
        stage,
        depends_on,
        behavior,
    ):
        change = copy.deepcopy(roadmap["changes"][0])
        change.update(
            {
                "name": name,
                "order": order,
                "title": "Refine example behavior",
                "intent": "Refine the source-backed example behavior.",
                "stage": stage,
                "forward_test_roles": [],
                "depends_on": copy.deepcopy(depends_on),
            }
        )
        impact = change["capability_impacts"][0]
        impact["capability_effect"] = "evolve"
        impact["expected_base"]["state"] = "present"
        impact["requirement_ops"] = [
            {"op": "MODIFIED", "requirement": "Expose the example"}
        ]
        seed = change["artifact_brief"]["specs"][0][
            "requirement_seeds"
        ][0]
        seed["behavior"] = behavior
        roadmap["changes"].append(change)
        roadmap["enablers"][0]["supports_changes"].append(name)
        return name

    def _add_required_modified_predecessor(self, roadmap):
        target = self._add_p1_change(roadmap)
        overlay = self._append_modified_overlay(
            roadmap,
            name="refine-example-behavior",
            order=2,
            stage="p0",
            depends_on=[
                {
                    "change": "add-example-behavior",
                    "type": "behavior-baseline",
                    "gate": "archived",
                    "rationale": "Refinement starts from the archived behavior baseline.",
                }
            ],
            behavior=(
                "The system SHALL expose the refined version-two example "
                "behavior to authorized clients."
            ),
        )
        target_change = next(
            item for item in roadmap["changes"] if item["name"] == target
        )
        target_change["order"] = 3
        target_change["depends_on"][0]["change"] = overlay
        roadmap["milestones"][0]["changes"].append(overlay)
        gate = roadmap["stage_gates"][0]
        gate["after_change"] = overlay
        gate["requirements"].append(
            {"change": overlay, "gate": "archived"}
        )
        self._refresh_selection(roadmap)
        return target, overlay

    def _add_required_removed_predecessor(self, roadmap):
        target = self._add_p1_change(roadmap)
        base = next(
            item
            for item in roadmap["changes"]
            if item["name"] == "add-example-behavior"
        )
        base_impact = base["capability_impacts"][0]
        base_impact["requirement_ops"].append(
            {
                "op": "ADDED",
                "requirement": "Retain the unaffected example",
            }
        )
        retained_seed = copy.deepcopy(
            base["artifact_brief"]["specs"][0][
                "requirement_seeds"
            ][0]
        )
        retained_seed.update(
            {
                "name": "Retain the unaffected example",
                "behavior": (
                    "The system SHALL retain the unaffected example "
                    "behavior after the legacy behavior is removed."
                ),
                "scenario_obligations": [
                    "The unaffected example remains available"
                ],
            }
        )
        base["artifact_brief"]["specs"][0][
            "requirement_seeds"
        ].append(retained_seed)

        overlay = "remove-legacy-example"
        removal = copy.deepcopy(base)
        removal.update(
            {
                "name": overlay,
                "order": 2,
                "title": "Remove legacy example",
                "intent": "Remove only the superseded example behavior.",
                "stage": "p0",
                "forward_test_roles": [],
                "depends_on": [
                    {
                        "change": "add-example-behavior",
                        "type": "behavior-baseline",
                        "gate": "archived",
                        "rationale": "Removal starts from the archived behavior baseline.",
                    }
                ],
            }
        )
        removal_impact = removal["capability_impacts"][0]
        removal_impact["capability_effect"] = "evolve"
        removal_impact["expected_base"]["state"] = "present"
        removal_impact["requirement_ops"] = [
            {
                "op": "REMOVED",
                "requirement": "Expose the example",
                "reason": "The legacy example behavior is superseded.",
                "migration": "Clients use the retained unaffected example.",
            }
        ]
        removal["artifact_brief"]["specs"][0][
            "requirement_seeds"
        ] = []
        roadmap["changes"].append(removal)
        roadmap["enablers"][0]["supports_changes"].append(overlay)
        roadmap["milestones"][0]["changes"].append(overlay)
        target_change = next(
            item for item in roadmap["changes"] if item["name"] == target
        )
        target_change["order"] = 3
        target_change["depends_on"][0]["change"] = overlay
        gate = roadmap["stage_gates"][0]
        gate["after_change"] = overlay
        gate["requirements"].append(
            {"change": overlay, "gate": "archived"}
        )
        self._refresh_selection(roadmap)
        return target, overlay

    def _add_independent_high_order_overlay(self, roadmap):
        anchor_name = "add-gate-anchor"
        anchor_capability = "gate-anchor"
        anchor = copy.deepcopy(roadmap["changes"][0])
        anchor.update(
            {
                "name": anchor_name,
                "order": 2,
                "title": "Add gate anchor",
                "intent": "Deliver an independent P0 gate anchor.",
                "stage": "p0",
                "forward_test_roles": [],
                "depends_on": [],
            }
        )
        anchor_impact = anchor["capability_impacts"][0]
        anchor_impact["capability"] = anchor_capability
        anchor_impact["requirement_ops"][0][
            "requirement"
        ] = "Reach the gate anchor"
        anchor_impact["expected_base"][
            "spec_path"
        ] = "openspec/specs/{}/spec.md".format(anchor_capability)
        anchor_spec = anchor["artifact_brief"]["specs"][0]
        anchor_spec["capability"] = anchor_capability
        anchor_spec["requirement_seeds"][0][
            "name"
        ] = "Reach the gate anchor"
        roadmap["changes"].append(anchor)
        roadmap["capabilities"].append(
            {
                **copy.deepcopy(roadmap["capabilities"][0]),
                "id": anchor_capability,
                "title": "Gate anchor",
                "purpose": (
                    "Expose the independent P0 completion anchor used by "
                    "the stage outcome gate."
                ),
                "introduced_by": anchor_name,
            }
        )
        roadmap["enablers"][0]["supports_changes"].append(anchor_name)
        roadmap["milestones"][0]["changes"].append(anchor_name)
        for assignment in roadmap["coverage"]["assignments"]:
            if assignment["classification"] == "required":
                assignment["capabilities"].append(anchor_capability)

        target = self._add_p1_change(roadmap)
        target_change = next(
            item for item in roadmap["changes"] if item["name"] == target
        )
        target_change["order"] = 3
        target_change["depends_on"][0]["change"] = anchor_name
        gate = roadmap["stage_gates"][0]
        gate["after_change"] = anchor_name
        gate["requirements"].append(
            {"change": anchor_name, "gate": "archived"}
        )
        overlay = self._append_modified_overlay(
            roadmap,
            name="organize-example-flows",
            order=4,
            stage="p1",
            depends_on=[
                {
                    "change": anchor_name,
                    "type": "phase-gate",
                    "gate": "outcome-verified",
                    "rationale": "P1 starts only after the P0 outcome gate.",
                },
                {
                    "change": "add-example-behavior",
                    "type": "behavior-baseline",
                    "gate": "archived",
                    "rationale": "Flow organization refines the archived example behavior.",
                },
            ],
            behavior=(
                "The system SHALL expose the organized version-two example "
                "flow to authorized clients."
            ),
        )
        next(
            milestone
            for milestone in roadmap["milestones"]
            if milestone["stage"] == "p1"
        )["changes"].append(overlay)
        self._refresh_selection(roadmap)
        return target, anchor_name, overlay

    def _main_spec_content(
        self, roadmap, capability, requirement_raw
    ):
        purpose = next(
            item["purpose"]
            for item in roadmap["capabilities"]
            if item["id"] == capability
        )
        return (
            "# {} Specification\n\n"
            "## Purpose\n\n{}\n\n"
            "## Requirements\n\n{}".format(
                capability, purpose, requirement_raw
            )
        )

    def _seed_requirement_raw(
        self,
        roadmap,
        change_name,
        capability,
        requirement_name=None,
    ):
        change = next(
            item
            for item in roadmap["changes"]
            if item["name"] == change_name
        )
        seed = next(
            seed
            for spec in change["artifact_brief"]["specs"]
            if spec["capability"] == capability
            for seed in spec["requirement_seeds"]
            if requirement_name is None
            or seed["name"] == requirement_name
        )
        scenarios = "\n\n".join(
            "#### Scenario: {}\n\n"
            "- **WHEN** the scenario is exercised\n"
            "- **THEN** the normative behavior is observed".format(
                obligation
            )
            for obligation in seed["scenario_obligations"]
        )
        return (
            "### Requirement: {}\n\n{}\n\n{}\n".format(
                seed["name"], seed["behavior"], scenarios
            )
        )

    def _make_gate_state(
        self,
        roadmap,
        outcome_evidence="The archived P0 behavior was exercised end to end.",
        revision="a" * 40,
        archive_changes=None,
        main_spec_overrides=None,
    ):
        gate = roadmap["stage_gates"][0]
        (self.root / "openspec").mkdir(exist_ok=True)
        (self.root / "openspec" / "config.yaml").write_text(
            "schema: spec-driven\n", encoding="utf-8"
        )
        required_change_names = [
            requirement["change"]
            for requirement in gate["requirements"]
        ]
        archive_change_names = (
            list(archive_changes)
            if archive_changes is not None
            else required_change_names
        )
        roadmap_change_order = [
            item["name"]
            for item in sorted(
                roadmap["changes"], key=lambda item: item["order"]
            )
            if item["name"] in archive_change_names
        ]
        archived_directories = {}
        for archived_change in roadmap_change_order:
            archive_relative = (
                "openspec/changes/archive/2026-07-27-{}".format(
                    archived_change
                )
            )
            archive_directory = self.root / archive_relative
            archive_directory.mkdir(parents=True, exist_ok=True)
            archived_directories[archived_change] = (
                archive_relative,
                archive_directory,
            )
            change = next(
                item
                for item in roadmap["changes"]
                if item["name"] == archived_change
            )
            forward = next(
                (
                    entry
                    for entry in roadmap["selection_evidence"][
                        "forward_tests"
                    ]
                    if entry["phase"] == "revised-expansion"
                    and entry["change"] == archived_change
                ),
                None,
            )
            if forward is not None:
                for artifact in forward["artifacts"]:
                    prefix = "openspec/changes/{}/".format(
                        archived_change
                    )
                    if not artifact["path"].startswith(prefix):
                        continue
                    target = archive_directory / artifact["path"][
                        len(prefix) :
                    ]
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(
                        artifact["content"], encoding="utf-8"
                    )
            else:
                (archive_directory / ".openspec.yaml").write_text(
                    "schema: spec-driven\n", encoding="utf-8"
                )
                for filename, content in (
                    (
                        "proposal.md",
                        "# Proposal\n\nDeliver {}.\n".format(
                            archived_change
                        ),
                    ),
                    (
                        "design.md",
                        "# Design\n\nUse the source-backed contract.\n",
                    ),
                    (
                        "tasks.md",
                        "# Tasks\n\n- [x] Implement and verify.\n",
                    ),
                ):
                    (archive_directory / filename).write_text(
                        content, encoding="utf-8"
                    )
                seeds_by_capability = {
                    spec["capability"]: {
                        seed["name"]: seed
                        for seed in spec["requirement_seeds"]
                    }
                    for spec in change["artifact_brief"]["specs"]
                }
                for impact in change["capability_impacts"]:
                    sections = {
                        operation: []
                        for operation in (
                            "ADDED",
                            "MODIFIED",
                            "REMOVED",
                            "RENAMED",
                        )
                    }
                    for operation in impact["requirement_ops"]:
                        operation_name = operation["op"]
                        if operation_name in {"ADDED", "MODIFIED"}:
                            requirement = operation["requirement"]
                            seed = seeds_by_capability[
                                impact["capability"]
                            ][requirement]
                            scenarios = "\n\n".join(
                                "#### Scenario: {}\n\n"
                                "- **WHEN** the scenario is exercised\n"
                                "- **THEN** the normative behavior is observed".format(
                                    obligation
                                )
                                for obligation in seed[
                                    "scenario_obligations"
                                ]
                            )
                            sections[operation_name].append(
                                "### Requirement: {}\n\n{}\n\n{}".format(
                                    requirement,
                                    seed["behavior"],
                                    scenarios,
                                )
                            )
                        elif operation_name == "REMOVED":
                            sections["REMOVED"].append(
                                "### Requirement: {}\n\n"
                                "**Reason**: {}\n\n"
                                "**Migration**: {}".format(
                                    operation["requirement"],
                                    operation["reason"],
                                    operation["migration"],
                                )
                            )
                        else:
                            sections["RENAMED"].append(
                                "- FROM: `### Requirement: {}`\n"
                                "- TO: `### Requirement: {}`".format(
                                    operation["from"], operation["to"]
                                )
                            )
                    delta = "\n\n".join(
                        "## {} Requirements\n\n{}".format(
                            operation_name,
                            "\n\n".join(sections[operation_name]),
                        )
                        for operation_name in (
                            "ADDED",
                            "MODIFIED",
                            "REMOVED",
                            "RENAMED",
                        )
                        if sections[operation_name]
                    ) + "\n"
                    delta_path = (
                        archive_directory
                        / "specs"
                        / impact["capability"]
                        / "spec.md"
                    )
                    delta_path.parent.mkdir(parents=True, exist_ok=True)
                    delta_path.write_text(delta, encoding="utf-8")
            for impact in change["capability_impacts"]:
                capability = impact["capability"]
                if main_spec_overrides is not None:
                    continue
                delta = next(
                    artifact["content"]
                    for artifact in (forward or {}).get("artifacts", [])
                    if artifact.get("kind") == "delta-spec"
                    and "/specs/{}/spec.md".format(capability)
                    in artifact.get("path", "")
                )
                purpose = next(
                    item["purpose"]
                    for item in roadmap["capabilities"]
                    if item["id"] == capability
                )
                main = (
                    self.root
                    / "openspec"
                    / "specs"
                    / capability
                    / "spec.md"
                )
                main.parent.mkdir(parents=True, exist_ok=True)
                main.write_text(
                    "# {} Specification\n\n"
                    "## Purpose\n\n{}\n\n"
                    "## Requirements\n\n{}".format(
                        capability, purpose, delta.split(
                            "## ADDED Requirements\n\n", 1
                        )[1]
                    ),
                    encoding="utf-8",
                )
        if main_spec_overrides is not None:
            for capability, content in main_spec_overrides.items():
                main = (
                    self.root
                    / "openspec"
                    / "specs"
                    / capability
                    / "spec.md"
                )
                main.parent.mkdir(parents=True, exist_ok=True)
                main.write_text(content, encoding="utf-8")
        archive_records = []
        for archived_change in roadmap_change_order:
            archive_relative, archive_directory = archived_directories[
                archived_change
            ]
            tree_sha, tree_failures = _safe_directory_digest(
                self.root, archive_directory
            )
            self.assertFalse(tree_failures, tree_failures)
            self.assertIsNotNone(tree_sha)
            archive_records.append(
                {
                    "change": archived_change,
                    "archive_path": archive_relative,
                    "tree_sha256": tree_sha,
                }
            )
        archive_set_sha256 = _canonical_digest(archive_records)

        verifier_path = self.trust_root / "verify-gate-outcome"
        verifier_path.write_text(
            """#!/usr/bin/env python3
import argparse
import hashlib
import json
import sys

parser = argparse.ArgumentParser()
parser.add_argument("--root", required=True)
parser.add_argument("--evidence", required=True)
parser.add_argument("--check-id", required=True)
parser.add_argument("--gate", required=True)
parser.add_argument("--milestone", required=True)
parser.add_argument("--archive-set-sha256", required=True)
parser.add_argument("--evidence-sha256", required=True)
parser.add_argument("--revision", required=True)
args = parser.parse_args()
raw = open(args.evidence, "rb").read()
try:
    evidence = json.loads(raw.decode("utf-8"))
except Exception:
    sys.exit(2)
expected_fields = {
    "schema_version", "kind", "check_id", "gate", "subject",
    "archive_set_sha256", "producer", "command", "observed_at",
    "commit", "outcome",
}
verifier_id = "trusted-test-verifier:" + args.check_id
valid = (
    isinstance(evidence, dict)
    and set(evidence) == expected_fields
    and evidence.get("schema_version") == "1.0"
    and evidence.get("kind") == "openspec-gate-outcome-evidence"
    and evidence.get("check_id") == args.check_id
    and evidence.get("gate") == args.gate
    and evidence.get("subject") == args.milestone
    and evidence.get("archive_set_sha256") == args.archive_set_sha256
    and evidence.get("producer") == verifier_id
    and evidence.get("command") == "verify-gate-outcome-v1"
    and evidence.get("commit") == args.revision
    and isinstance(evidence.get("outcome"), str)
    and len(evidence.get("outcome", "").strip()) >= 20
    and hashlib.sha256(raw).hexdigest() == args.evidence_sha256
)
if not valid:
    sys.exit(3)
print(json.dumps({
    "valid": True,
    "verifier_id": verifier_id,
    "check_id": args.check_id,
    "subject": args.milestone,
    "evidence_sha256": args.evidence_sha256,
    "archive_set_sha256": args.archive_set_sha256,
    "revision": args.revision,
}, sort_keys=True))
""",
            encoding="utf-8",
        )
        verifier_path.chmod(0o700)
        verifier_sha = hashlib.sha256(verifier_path.read_bytes()).hexdigest()
        policy = {
            "schema_version": "1.0",
            "kind": "openspec-gate-trust-policy",
            "verifiers": [
                {
                    "id": "trusted-test-verifier:{}".format(check_id),
                    "check_id": check_id,
                    "executable": str(verifier_path),
                    "executable_sha256": verifier_sha,
                    "command": "verify-gate-outcome-v1",
                    "timeout_seconds": 5,
                }
                for check_id in gate["required_evidence"]
            ],
        }
        self.gate_trust_policy_path.write_text(
            json.dumps(policy, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        archive_refs = []
        for archived_change in required_change_names:
            archive_relative, _ = archived_directories[archived_change]
            checks = []
            for check_id in gate["required_evidence"]:
                verifier_id = "trusted-test-verifier:{}".format(check_id)
                evidence_relative = (
                    "openspec/gate-evidence/{}/{}/{}.json".format(
                        gate["id"], archived_change, check_id
                    )
                )
                evidence = {
                    "schema_version": "1.0",
                    "kind": "openspec-gate-outcome-evidence",
                    "check_id": check_id,
                    "gate": gate["id"],
                    "subject": gate["milestone"],
                    "archive_set_sha256": archive_set_sha256,
                    "producer": verifier_id,
                    "command": "verify-gate-outcome-v1",
                    "observed_at": "2026-07-27T00:00:00Z",
                    "commit": revision,
                    "outcome": outcome_evidence,
                }
                evidence_path = self.root / evidence_relative
                evidence_path.parent.mkdir(parents=True, exist_ok=True)
                evidence_bytes = (
                    json.dumps(evidence, ensure_ascii=False, indent=2) + "\n"
                ).encode("utf-8")
                evidence_path.write_bytes(evidence_bytes)
                checks.append(
                    {
                        "id": check_id,
                        "verifier": verifier_id,
                        "evidence_path": evidence_relative,
                        "evidence_sha256": hashlib.sha256(
                            evidence_bytes
                        ).hexdigest(),
                        "subject": gate["milestone"],
                        "producer": verifier_id,
                        "command": "verify-gate-outcome-v1",
                        "observed_at": "2026-07-27T00:00:00Z",
                        "commit": revision,
                    }
                )
            receipt_relative = (
                "openspec/gate-receipts/{}/{}.json".format(
                    gate["id"], archived_change
                )
            )
            receipt = {
                "schema_version": "1.1",
                "kind": "openspec-outcome-receipt",
                "roadmap_sha256": _canonical_digest(roadmap),
                "source_set_digest": roadmap["source_set_digest"],
                "stage_gate_id": gate["id"],
                "milestone": gate["milestone"],
                "change": archived_change,
                "archive_path": archive_relative,
                "archive_set_sha256": archive_set_sha256,
                "checks": checks,
            }
            receipt["receipt_sha256"] = _outcome_receipt_digest(receipt)
            receipt_path = self.root / receipt_relative
            receipt_path.parent.mkdir(parents=True, exist_ok=True)
            receipt_bytes = (
                json.dumps(receipt, ensure_ascii=False, indent=2) + "\n"
            ).encode("utf-8")
            receipt_path.write_bytes(receipt_bytes)
            archive_refs.append(
                {
                    "change": archived_change,
                    "path": receipt_relative,
                    "sha256": hashlib.sha256(receipt_bytes).hexdigest(),
                }
            )
        state = {
            "schema_version": "1.2",
            "kind": "openspec-roadmap-gate-state",
            "roadmap_sha256": _canonical_digest(roadmap),
            "source_set_digest": roadmap["source_set_digest"],
            "stage_gate_id": gate["id"],
            "milestone": gate["milestone"],
            "after_change": gate["after_change"],
            "requirements_sha256": _canonical_digest(
                gate["requirements"]
            ),
            "archive_set_sha256": archive_set_sha256,
            "outcome_receipts": archive_refs,
        }
        state["gate_state_sha256"] = _gate_state_digest(state)
        return state

    def _rewrite_first_gate_receipt(self, state, mutate):
        rewritten = copy.deepcopy(state)
        reference = rewritten["outcome_receipts"][0]
        receipt_path = self.root / reference["path"]
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        mutate(receipt)
        receipt["receipt_sha256"] = _outcome_receipt_digest(receipt)
        receipt_bytes = (
            json.dumps(receipt, ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8")
        receipt_path.write_bytes(receipt_bytes)
        reference["sha256"] = hashlib.sha256(receipt_bytes).hexdigest()
        rewritten["gate_state_sha256"] = _gate_state_digest(rewritten)
        return rewritten

    def _rewrite_first_gate_evidence(
        self, state, *, mutate_evidence=None, mutate_check=None
    ):
        rewritten = copy.deepcopy(state)
        reference = rewritten["outcome_receipts"][0]
        receipt_path = self.root / reference["path"]
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        check = receipt["checks"][0]
        evidence_path = self.root / check["evidence_path"]
        evidence = json.loads(
            evidence_path.read_text(encoding="utf-8")
        )
        if mutate_evidence is not None:
            mutate_evidence(evidence)
        evidence_bytes = (
            json.dumps(evidence, ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8")
        evidence_path.write_bytes(evidence_bytes)
        check["evidence_sha256"] = hashlib.sha256(
            evidence_bytes
        ).hexdigest()
        if mutate_check is not None:
            mutate_check(check)
        receipt["receipt_sha256"] = _outcome_receipt_digest(receipt)
        receipt_bytes = (
            json.dumps(receipt, ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8")
        receipt_path.write_bytes(receipt_bytes)
        reference["sha256"] = hashlib.sha256(receipt_bytes).hexdigest()
        rewritten["gate_state_sha256"] = _gate_state_digest(rewritten)
        return rewritten

    def _rehash_forward_evaluation(self, roadmap) -> None:
        evidence_by_key = {
            (
                entry["phase"],
                entry["anonymous_id"],
                entry["role"],
            ): entry["evidence_sha256"]
            for entry in roadmap["selection_evidence"]["forward_tests"]
        }
        evaluation = roadmap["selection_evidence"][
            "forward_test_evaluation"
        ]
        for result in evaluation["results"]:
            result["evidence_sha256"] = evidence_by_key[
                (
                    result["phase"],
                    result["anonymous_id"],
                    result["role"],
                )
            ]
            result["result_sha256"] = _canonical_digest(
                {
                    key: value
                    for key, value in result.items()
                    if key != "result_sha256"
                }
            )
        evaluation["evaluation_sha256"] = _canonical_digest(
            {
                key: value
                for key, value in evaluation.items()
                if key != "evaluation_sha256"
            }
        )

    def _resign_forward_entry(self, roadmap, entry) -> None:
        for artifact in entry["artifacts"]:
            artifact["content_sha256"] = _content_sha256(
                artifact["content"]
            )
        artifact_set = _forward_artifact_set_digest(entry["artifacts"])
        entry["artifact_set_sha256"] = artifact_set
        entry["validation"]["artifact_set_sha256"] = artifact_set
        entry["validation"]["raw_report_sha256"] = _content_sha256(
            entry["validation"]["raw_report_json"]
        )
        entry["evidence_sha256"] = _forward_test_digest(entry)
        self._rehash_forward_evaluation(roadmap)

    def _archive_contract_for_entry(self, roadmap, entry):
        outline = (
            next(
                outline
                for outline in roadmap["selection_evidence"]["outlines"]
                if outline["anonymous_id"] == entry["anonymous_id"]
            )
            if entry["phase"] == "historical-comparison"
            else None
        )
        contract_change = (
            next(
                change
                for change in roadmap["changes"]
                if change["name"] == entry["change"]
            )
            if entry["phase"] == "revised-expansion"
            else next(
                change
                for change in outline["changes"]
                if change["name"] == entry["change"]
            )
        )
        effects = {
            impact["capability"]: impact["capability_effect"]
            for impact in contract_change["capability_impacts"]
        }
        return {
            "capability_effects": effects,
            "purpose_seeds": {
                capability["id"]: capability["purpose"]
                for capability in (
                    outline["capabilities"]
                    if outline is not None
                    else roadmap["capabilities"]
                )
                if capability["id"] in effects
            },
        }

    def _forward_delta_contract_issues(
        self,
        phase,
        outline_impact,
        full_impact,
        delta_content,
        seeds=None,
    ):
        change_name = "legacy-fanout-probe"
        capability = outline_impact["capability"]
        reporter = Reporter()
        _validate_forward_delta_contract(
            phase,
            change_name,
            {
                "capability_impacts": [copy.deepcopy(outline_impact)]
            },
            {
                "capability_impacts": [copy.deepcopy(full_impact)],
                "artifact_brief": {
                    "specs": [
                        {
                            "capability": capability,
                            "requirement_seeds": copy.deepcopy(
                                seeds or []
                            ),
                        }
                    ]
                },
            },
            [
                {
                    "kind": "delta-spec",
                    "path": (
                        "openspec/changes/{}/specs/{}/spec.md".format(
                            change_name, capability
                        )
                    ),
                    "content": delta_content,
                }
            ],
            reporter,
            "selection_evidence.forward_tests[probe]",
        )
        return reporter.issues

    def _convert_selection_to_legacy(self, roadmap) -> None:
        selection = roadmap["selection_evidence"]
        legacy_outlines = []
        preservation = []
        for native_outline in selection["outlines"]:
            outline = copy.deepcopy(native_outline)
            outline["schema_version"] = "1.0"
            outline.pop("stage_order", None)
            outline.pop("stage_gates", None)
            for change in outline["changes"]:
                change.pop("forward_test_roles", None)
                change["depends_on"] = [
                    dependency
                    for dependency in change["depends_on"]
                    if dependency["type"] != "phase-gate"
                ]
                for impact in change["capability_impacts"]:
                    summaries = impact.pop("requirement_summaries")
                    impact["requirement_ops"] = [
                        summary["op"] for summary in summaries
                    ]
            raw = (
                json.dumps(outline, ensure_ascii=False, indent=2)
                + "\n"
            ).encode("utf-8")
            legacy_outlines.append(outline)
            preservation.append(
                {
                    "anonymous_id": outline["anonymous_id"],
                    "outline_sha256": _canonical_digest(outline),
                    "encoding": "utf-8",
                    "bytes_base64": base64.b64encode(raw).decode("ascii"),
                    "bytes_sha256": hashlib.sha256(raw).hexdigest(),
                }
            )
        selection["outlines"] = legacy_outlines
        outline_map = {
            outline["anonymous_id"]: outline
            for outline in legacy_outlines
        }
        selection["validations"] = [
            {
                "anonymous_id": outline["anonymous_id"],
                "outline_sha256": _canonical_digest(outline),
                "report": validate_outline(
                    outline, self.index, strict=True
                ),
            }
            for outline in legacy_outlines
        ]
        winner = outline_map["A"]
        winner_digest = _canonical_digest(winner)
        selection["winner"]["outline_sha256"] = winner_digest
        for change in roadmap["changes"]:
            winner_change = next(
                item
                for item in winner["changes"]
                if item["name"] == change["name"]
            )
            seeds_by_capability = {
                spec["capability"]: {
                    seed["name"]: seed
                    for seed in spec["requirement_seeds"]
                }
                for spec in change["artifact_brief"]["specs"]
            }
            for impact in change["capability_impacts"]:
                winner_impact = next(
                    item
                    for item in winner_change["capability_impacts"]
                    if item["capability"] == impact["capability"]
                )
                impact["requirement_summaries"] = []
                refinements = []
                for op_index, operation in enumerate(
                    impact["requirement_ops"]
                ):
                    target = operation_target(operation)
                    seed = (
                        seeds_by_capability.get(
                            impact["capability"], {}
                        ).get(target)
                        if target is not None
                        else None
                    )
                    refinements.append(
                        {
                            "outline_sha256": winner_digest,
                            "summary_sha256": legacy_outline_slot_digest(
                                winner_digest,
                                change["name"],
                                impact["capability"],
                                op_index,
                                winner_impact["requirement_ops"][
                                    op_index
                                ],
                            ),
                            "operation_sha256": requirement_operation_digest(
                                change["name"],
                                impact["capability"],
                                operation,
                            ),
                            "seed_sha256": (
                                requirement_seed_digest(
                                    change["name"],
                                    impact["capability"],
                                    seed,
                                )
                                if seed is not None
                                else None
                            ),
                            "kind": "exact",
                            "rationale": "The preserved legacy operation slot expands to one atomic operation.",
                            "source_refs": [],
                            "qa_disposition": None,
                        }
                    )
                impact["requirement_refinements"] = refinements

        old_changes = {
            change["name"]: change for change in winner["changes"]
        }
        corrections = []
        for full_change in roadmap["changes"]:
            old_by_target = {
                dependency["change"]: dependency
                for dependency in old_changes[
                    full_change["name"]
                ]["depends_on"]
            }
            new_by_target = {
                dependency["change"]: dependency
                for dependency in full_change["depends_on"]
            }
            for target in sorted(
                set(old_by_target) | set(new_by_target)
            ):
                old_edge = old_by_target.get(target)
                new_edge = new_by_target.get(target)
                if old_edge == new_edge:
                    continue
                correction = {
                    "change": full_change["name"],
                    "action": (
                        "add"
                        if old_edge is None
                        else "remove"
                        if new_edge is None
                        else "replace"
                    ),
                    "old_edge": old_edge,
                    "new_edge": new_edge,
                    "rationale": "Apply the QA-approved dependency correction without rewriting legacy bytes.",
                    "disposition": "Accepted after graph and stage-gate review.",
                }
                correction["delta_sha256"] = _canonical_digest(
                    correction
                )
                corrections.append(correction)
        selection["outline_compatibility"] = {
            "mode": "preserved-legacy-v1",
            "outline_sha256": winner_digest,
            "allowed_extensions": [
                "forward-test-evidence",
                "qa-approved-dependency-corrections",
                "qa-approved-source-evidence-corrections",
                "requirement-refinements",
                "skill-provenance",
                "stage-gates",
            ],
            "dependency_corrections": corrections,
            "source_evidence_corrections": [],
            "migration_verified": True,
        }
        selection["preserved_legacy_outlines"] = preservation
        for entry in selection["forward_tests"]:
            outline = outline_map[entry["anonymous_id"]]
            entry["outline_sha256"] = _canonical_digest(outline)
            if entry["phase"] == "revised-expansion":
                full_change = next(
                    change
                    for change in roadmap["changes"]
                    if change["name"] == entry["change"]
                )
                entry["expansion_binding"] = revised_expansion_binding(
                    roadmap, full_change
                )
            entry["evidence_sha256"] = _forward_test_digest(entry)
        self._rehash_forward_evaluation(roadmap)

    def tearDown(self) -> None:
        self.temp.cleanup()
        self.trust_temp.cleanup()

    def test_positive_pipeline_and_selection_evidence(self) -> None:
        self.assertTrue(
            any(item["code"] == "source_alias" for item in self.index["warnings"])
        )
        report = validate_roadmap(self.roadmap, self.index, strict=True)
        self.assertTrue(report["valid"], report)
        roadmap_path = self.root / "roadmap.json"
        index_path = self.root / "source-index.json"
        roadmap_path.write_text(
            json.dumps(self.roadmap, ensure_ascii=False), encoding="utf-8"
        )
        index_path.write_text(
            json.dumps(self.index, ensure_ascii=False), encoding="utf-8"
        )
        first_output = self.root / "out"
        second_output = self.root / "out-second"
        manifest = render(roadmap_path, index_path, first_output)
        self.assertEqual(manifest["schema_version"], "1.2")

        self.assertEqual(
            manifest["skill_provenance"],
            self.roadmap["skill_provenance"],
        )
        self.assertEqual(len(manifest["packets"]), 1)
        self.assertEqual(
            len(
                [
                    item
                    for item in manifest["selection"]
                    if item["kind"] == "outline"
                ]
            ),
            3,
        )
        self.assertTrue(
            any(
                item["kind"] == "forward-test-artifact"
                and item["artifact_kind"] == "workspace-config"
                for item in manifest["selection"]
            )
        )
        render(roadmap_path, index_path, second_output)
        first_files = {
            str(path.relative_to(first_output)): path.read_bytes()
            for path in first_output.rglob("*")
            if path.is_file()
        }
        second_files = {
            str(path.relative_to(second_output)): path.read_bytes()
            for path in second_output.rglob("*")
            if path.is_file()
        }
        self.assertEqual(first_files, second_files)
        render(roadmap_path, index_path, first_output)
        self.assertEqual(
            first_files,
            {
                str(path.relative_to(first_output)): path.read_bytes()
                for path in first_output.rglob("*")
                if path.is_file()
            },
        )
        payload = resolve(
            self.root, self.roadmap, self.index, "add-example-behavior"
        )
        self.assertTrue(payload["ok"], payload)
        seed = payload["artifacts"]["specs"][0]["requirement_seeds"][0]
        self.assertIn("observable example", seed["sources"][0]["excerpt"])

    def test_templates_track_replay_and_gate_runtime_contracts(self) -> None:
        assets = SCRIPT_DIR.parent / "assets"
        selection = json.loads(
            (assets / "selection-record.template.json").read_text(
                encoding="utf-8"
            )
        )
        archive_replay = selection["forward_tests"][0][
            "archive_replay"
        ]
        self.assertEqual(archive_replay["status"], "PASS")
        self.assertEqual(
            set(archive_replay),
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
        )
        gate_state = json.loads(
            (assets / "gate-state.template.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(gate_state["schema_version"], "1.2")
        self.assertIn("archive_set_sha256", gate_state)
        receipt = json.loads(
            (assets / "outcome-receipt.template.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(receipt["schema_version"], "1.1")
        self.assertEqual(
            set(receipt["checks"][0]),
            {
                "id",
                "verifier",
                "evidence_path",
                "evidence_sha256",
                "subject",
                "producer",
                "command",
                "observed_at",
                "commit",
            },
        )
        trust_policy = json.loads(
            (assets / "gate-trust-policy.template.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(
            trust_policy["kind"], "openspec-gate-trust-policy"
        )

    def test_all_new_roadmap_may_omit_main_spec_snapshots(self) -> None:
        compatible = copy.deepcopy(self.roadmap)
        compatible["main_specs_baseline"].pop("snapshots")
        compatible["main_specs_baseline"].pop("captured_at")
        self._refresh_selection(compatible)
        report = validate_roadmap(
            compatible, self.index, strict=True
        )
        self.assertTrue(report["valid"], report)

    def test_touched_existing_snapshot_contract_fails_closed(self) -> None:
        baseline = (
            "# Example Specification\n\n"
            "## Purpose\n\n"
            "Preserve the existing example behavior for snapshot validation.\n\n"
            "## Requirements\n\n"
            "### Requirement: Expose the example\n\n"
            "The system SHALL preserve the existing example behavior.\n\n"
            "#### Scenario: Existing behavior\n\n"
            "- **WHEN** the behavior is used\n"
            "- **THEN** it remains valid\n"
        )
        candidate = copy.deepcopy(self.roadmap)
        candidate["capabilities"][0]["lifecycle"] = "existing"
        candidate["capabilities"][0]["introduced_by"] = None
        impact = candidate["changes"][0]["capability_impacts"][0]
        impact["capability_effect"] = "evolve"
        impact["expected_base"]["state"] = "present"
        impact["requirement_ops"][0]["op"] = "MODIFIED"
        self._set_main_spec_snapshot(
            candidate, "example-behavior", baseline
        )

        missing = copy.deepcopy(candidate)
        missing["main_specs_baseline"]["snapshots"] = []
        missing_report = validate_roadmap(
            missing,
            self.index,
            strict=False,
            replay_forward=False,
        )
        self.assertIn(
            "main-spec-baseline-snapshot-closure",
            {issue["code"] for issue in missing_report["issues"]},
            missing_report,
        )

        digest_drift = copy.deepcopy(candidate)
        digest_drift["main_specs_baseline"]["snapshots"][0][
            "sha256"
        ] = "0" * 64
        digest_report = validate_roadmap(
            digest_drift,
            self.index,
            strict=False,
            replay_forward=False,
        )
        self.assertIn(
            "main-spec-baseline-snapshot-digest",
            {issue["code"] for issue in digest_report["issues"]},
            digest_report,
        )

        padded = copy.deepcopy(candidate)
        padded["main_specs_baseline"]["snapshots"][0][
            "content_base64"
        ] += " "
        padded_report = validate_roadmap(
            padded,
            self.index,
            strict=False,
            replay_forward=False,
        )
        self.assertIn(
            "main-spec-baseline-snapshot-format",
            {issue["code"] for issue in padded_report["issues"]},
            padded_report,
        )

    def test_source_change_is_freshness_failure(self) -> None:
        self.source.write_text(
            self.source.read_text(encoding="utf-8")
            + "\nChanged after indexing.\n",
            encoding="utf-8",
        )
        payload = resolve(
            self.root, self.roadmap, self.index, "add-example-behavior"
        )
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error_type"], "freshness_failure")

    def test_live_main_spec_precondition_fails_closed(self) -> None:
        spec = self.root / "openspec/specs/example-behavior/spec.md"
        spec.parent.mkdir(parents=True)
        spec.write_text(
            "# Example\n\n### Requirement: Existing behavior\n",
            encoding="utf-8",
        )
        payload = resolve(
            self.root, self.roadmap, self.index, "add-example-behavior"
        )
        self.assertFalse(payload["ok"])
        self.assertEqual(
            payload["error_type"], "main_specs_precondition_failure"
        )

    def test_same_stage_behavior_dependency_requires_exact_archive(
        self,
    ) -> None:
        roadmap, target = self._same_stage_overlay_roadmap()
        main = (
            self.root
            / "openspec"
            / "specs"
            / "example-behavior"
            / "spec.md"
        )
        main.parent.mkdir(parents=True, exist_ok=True)
        fabricated = (
            "# example-behavior Specification\n\n"
            "## Purpose\n\n"
            "Expose one observable and testable example behavior.\n\n"
            "## Requirements\n\n"
            "### Requirement: Expose the example\n\n"
            "The system SHALL expose a fabricated baseline.\n\n"
            "#### Scenario: Fabricated baseline\n\n"
            "- **WHEN** the behavior is requested\n"
            "- **THEN** the fabricated result is returned\n"
        )
        main.write_text(fabricated, encoding="utf-8")
        missing = resolve(
            self.root, roadmap, self.index, target
        )
        self.assertFalse(missing["ok"], missing)
        self.assertEqual(
            missing["error_type"],
            "ordinary_dependency_precondition_failure",
        )

        archive = self._materialize_base_archive(roadmap)
        for filename in (
            ".openspec.yaml",
            "proposal.md",
            "design.md",
            "tasks.md",
        ):
            (archive / filename).unlink()
        minimal_archive = resolve(
            self.root, roadmap, self.index, target
        )
        self.assertFalse(minimal_archive["ok"], minimal_archive)
        self.assertIn(
            "archived-artifact-closure",
            {
                failure["code"]
                for failure in minimal_archive["failures"]
            },
            minimal_archive,
        )

        shutil.rmtree(archive)
        archive = self._materialize_base_archive(roadmap)
        delta = (
            archive
            / "specs"
            / "example-behavior"
            / "spec.md"
        )
        delta.write_text(
            delta.read_text(encoding="utf-8").replace(
                "Expose the example", "Wrong requirement"
            ),
            encoding="utf-8",
        )
        wrong = resolve(self.root, roadmap, self.index, target)
        self.assertFalse(wrong["ok"], wrong)
        self.assertEqual(
            wrong["error_type"],
            "ordinary_dependency_precondition_failure",
        )
        self.assertIn(
            "archived-delta-operation-mismatch",
            {failure["code"] for failure in wrong["failures"]},
            wrong,
        )

        shutil.rmtree(archive)
        self._materialize_base_archive(roadmap)
        legal = resolve(self.root, roadmap, self.index, target)
        self.assertTrue(legal["ok"], legal)
        dependency = legal["ordinary_dependency_snapshot"][
            "direct_dependencies"
        ][0]
        self.assertEqual(dependency["status"], "PASS")
        self.assertEqual(dependency["scope"], "propose-time")

    def test_dependency_scopes_surface_apply_blockers(self) -> None:
        implemented = [
            {
                "change": "implementation-{}".format(index),
                "type": "implementation",
                "gate": "implemented",
            }
            for index in range(20)
        ]
        behaviors = [
            {
                "change": "behavior-{}".format(index),
                "type": "behavior-baseline",
                "gate": "specs-synced",
            }
            for index in range(8)
        ]
        phases = [
            {
                "change": "phase-{}".format(index),
                "type": "phase-gate",
                "gate": "outcome-verified",
            }
            for index in range(4)
        ]
        self.assertEqual(
            sum(
                resolve_packet_module._ordinary_dependency_scope(
                    dependency
                )
                == "apply-time"
                for dependency in implemented
            ),
            20,
        )
        self.assertEqual(
            sum(
                resolve_packet_module._ordinary_dependency_scope(
                    dependency
                )
                == "propose-time"
                for dependency in behaviors
            ),
            8,
        )
        self.assertTrue(
            all(
                dependency["type"] == "phase-gate"
                for dependency in phases
            )
        )

        roadmap = copy.deepcopy(self.roadmap)
        target = self._add_p1_change(roadmap)
        target_change = next(
            item
            for item in roadmap["changes"]
            if item["name"] == target
        )
        target_change["stage"] = "p0"
        target_change["depends_on"] = [
            {
                "change": "add-example-behavior",
                "type": "implementation",
                "gate": "implemented",
                "rationale": (
                    "The generated contract is consumed during apply."
                ),
            }
        ]
        roadmap["stage_gates"] = []
        roadmap["milestones"] = [roadmap["milestones"][0]]
        roadmap["milestones"][0]["changes"].append(target)
        self._refresh_selection(roadmap)
        payload = resolve(self.root, roadmap, self.index, target)
        self.assertTrue(payload["ok"], payload)
        self.assertTrue(payload["propose_eligible"])
        self.assertFalse(payload["apply_eligible"])
        self.assertEqual(
            payload["apply_preconditions"][0]["status"],
            "UNVERIFIED",
        )
        self.assertEqual(
            payload["artifacts"]["tasks"]["apply_preconditions"],
            payload["apply_preconditions"],
        )
        rendered = as_markdown(payload)
        self.assertIn("## Apply-time preconditions", rendered)
        self.assertIn("### Apply blockers", rendered)

    def test_artifacts_complete_binds_active_tree_and_strict_cli(
        self,
    ) -> None:
        roadmap = copy.deepcopy(self.roadmap)
        target = self._add_p1_change(roadmap)
        target_change = next(
            item
            for item in roadmap["changes"]
            if item["name"] == target
        )
        target_change["stage"] = "p0"
        target_change["depends_on"] = [
            {
                "change": "add-example-behavior",
                "type": "decision",
                "gate": "artifacts-complete",
                "rationale": (
                    "The later proposal consumes the completed design "
                    "artifacts."
                ),
            }
        ]
        roadmap["stage_gates"] = []
        roadmap["milestones"] = [roadmap["milestones"][0]]
        roadmap["milestones"][0]["changes"].append(target)
        self._refresh_selection(roadmap)

        forward = next(
            entry
            for entry in roadmap["selection_evidence"][
                "forward_tests"
            ]
            if entry["phase"] == "revised-expansion"
            and entry["change"] == "add-example-behavior"
        )
        for artifact in forward["artifacts"]:
            path = self.root / artifact["path"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(artifact["content"], encoding="utf-8")

        valid = resolve(self.root, roadmap, self.index, target)
        self.assertTrue(valid["ok"], valid)
        dependency = valid["ordinary_dependency_snapshot"][
            "direct_dependencies"
        ][0]
        self.assertEqual(dependency["status"], "PASS")
        self.assertIsNotNone(dependency["active_artifacts"])

        tasks_path = (
            self.root
            / "openspec"
            / "changes"
            / "add-example-behavior"
            / "tasks.md"
        )
        tasks_content = tasks_path.read_text(encoding="utf-8")
        tasks_path.unlink()
        missing = resolve(self.root, roadmap, self.index, target)
        self.assertFalse(missing["ok"], missing)
        self.assertIn(
            "ordinary-artifacts-complete-closure",
            {failure["code"] for failure in missing["failures"]},
            missing,
        )

        tasks_path.write_text(tasks_content, encoding="utf-8")
        delta_path = (
            self.root
            / "openspec"
            / "changes"
            / "add-example-behavior"
            / "specs"
            / "example-behavior"
            / "spec.md"
        )
        delta_path.write_text(
            "## ADDED Requirements\n\n"
            "### Requirement: Expose the example\n\n"
            "This prose has neither a normative keyword nor a Scenario.\n",
            encoding="utf-8",
        )
        strict_invalid = resolve(
            self.root, roadmap, self.index, target
        )
        self.assertFalse(strict_invalid["ok"], strict_invalid)
        self.assertIn(
            "ordinary-artifacts-strict-validation-failed",
            {
                failure["code"]
                for failure in strict_invalid["failures"]
            },
            strict_invalid,
        )

    def test_source_terminal_fence_rejects_post_freshness_swap(
        self,
    ) -> None:
        original_fresh_index = resolve_packet_module._fresh_index

        def fresh_then_swap(*args, **kwargs):
            result = original_fresh_index(*args, **kwargs)
            self.source.write_text(
                self.source.read_text(encoding="utf-8").replace(
                    "observable example behavior",
                    "swapped behavior after freshness",
                ),
                encoding="utf-8",
            )
            return result

        with mock.patch.object(
            resolve_packet_module,
            "_fresh_index",
            side_effect=fresh_then_swap,
        ):
            payload = resolve(
                self.root,
                self.roadmap,
                self.index,
                "add-example-behavior",
            )
        self.assertFalse(payload["ok"], payload)
        self.assertEqual(
            payload["error_type"], "terminal_revision_failure"
        )
        self.assertIn(
            "source-terminal-revision-drift",
            {failure["code"] for failure in payload["failures"]},
            payload,
        )

    def test_main_and_target_terminal_fences_reject_late_swaps(
        self,
    ) -> None:
        baseline = (
            "# Example Behavior Specification\n\n"
            "## Purpose\n\n"
            "Describe the existing observable behavior for authorized "
            "clients.\n\n"
            "## Requirements\n\n"
            "### Requirement: Expose the example\n\n"
            "The system SHALL preserve the captured behavior.\n\n"
            "#### Scenario: Captured behavior succeeds\n\n"
            "- **WHEN** the behavior is requested\n"
            "- **THEN** the captured result is returned\n"
        )
        roadmap = copy.deepcopy(self.roadmap)
        roadmap["capabilities"][0]["lifecycle"] = "existing"
        roadmap["capabilities"][0]["introduced_by"] = None
        impact = roadmap["changes"][0]["capability_impacts"][0]
        impact["capability_effect"] = "evolve"
        impact["expected_base"]["state"] = "present"
        impact["requirement_ops"][0]["op"] = "MODIFIED"
        self._set_main_spec_snapshot(
            roadmap, "example-behavior", baseline
        )
        self._refresh_selection(roadmap)
        main = (
            self.root
            / "openspec"
            / "specs"
            / "example-behavior"
            / "spec.md"
        )
        main.parent.mkdir(parents=True, exist_ok=True)
        main.write_text(baseline, encoding="utf-8")
        original_resolve_main = (
            resolve_packet_module._resolve_main_specs
        )

        def main_then_swap(*args, **kwargs):
            result = original_resolve_main(*args, **kwargs)
            main.write_text(
                baseline.replace(
                    "captured behavior",
                    "late swapped behavior",
                ),
                encoding="utf-8",
            )
            return result

        with mock.patch.object(
            resolve_packet_module,
            "_resolve_main_specs",
            side_effect=main_then_swap,
        ):
            main_swap = resolve(
                self.root,
                roadmap,
                self.index,
                "add-example-behavior",
            )
        self.assertFalse(main_swap["ok"], main_swap)
        self.assertEqual(
            main_swap["error_type"], "terminal_revision_failure"
        )
        self.assertIn(
            "main-spec-terminal-revision-drift",
            {
                failure["code"]
                for failure in main_swap["failures"]
            },
            main_swap,
        )

        main.unlink()

        def main_then_archive(*args, **kwargs):
            result = original_resolve_main(*args, **kwargs)
            (
                self.root
                / "openspec"
                / "changes"
                / "archive"
                / "2026-07-27-add-example-behavior"
            ).mkdir(parents=True)
            return result

        with mock.patch.object(
            resolve_packet_module,
            "_resolve_main_specs",
            side_effect=main_then_archive,
        ):
            target_swap = resolve(
                self.root,
                self.roadmap,
                self.index,
                "add-example-behavior",
            )
        self.assertFalse(target_swap["ok"], target_swap)
        self.assertEqual(
            target_swap["error_type"], "terminal_revision_failure"
        )
        self.assertIn(
            "target-terminal-archive-state-drift",
            {
                failure["code"]
                for failure in target_swap["failures"]
            },
            target_swap,
        )

    def test_target_terminal_fence_runs_after_terminal_strict(
        self,
    ) -> None:
        original_strict = (
            resolve_packet_module
            ._authoritative_spec_validation_failures
        )
        calls = 0

        def strict_then_archive(*args, **kwargs):
            nonlocal calls
            failures = original_strict(*args, **kwargs)
            calls += 1
            if calls == 2:
                (
                    self.root
                    / "openspec"
                    / "changes"
                    / "archive"
                    / "2026-07-27-add-example-behavior"
                ).mkdir(parents=True)
            return failures

        with mock.patch.object(
            resolve_packet_module,
            "_authoritative_spec_validation_failures",
            side_effect=strict_then_archive,
        ):
            payload = resolve(
                self.root,
                self.roadmap,
                self.index,
                "add-example-behavior",
            )
        self.assertEqual(calls, 2)
        self.assertFalse(payload["ok"], payload)
        self.assertEqual(
            payload["error_type"], "terminal_revision_failure"
        )
        self.assertIn(
            "target-terminal-archive-state-drift",
            {
                failure["code"]
                for failure in payload["failures"]
            },
            payload,
        )

    def test_archive_parse_and_digest_share_one_terminal_snapshot(
        self,
    ) -> None:
        roadmap, target = self._same_stage_overlay_roadmap()
        archive = self._materialize_base_archive(roadmap)
        delta = (
            archive
            / "specs"
            / "example-behavior"
            / "spec.md"
        )
        original_verify = resolve_packet_module._verify_archived_delta
        calls = 0

        def verify_then_swap(*args, **kwargs):
            nonlocal calls
            result = original_verify(*args, **kwargs)
            calls += 1
            if calls == 1:
                delta.write_text(
                    delta.read_text(encoding="utf-8").replace(
                        "documented outcome",
                        "different archive version",
                    ),
                    encoding="utf-8",
                )
            return result

        with mock.patch.object(
            resolve_packet_module,
            "_verify_archived_delta",
            side_effect=verify_then_swap,
        ):
            payload = resolve(
                self.root, roadmap, self.index, target
            )
        self.assertFalse(payload["ok"], payload)
        self.assertEqual(
            payload["error_type"], "terminal_revision_failure"
        )
        self.assertTrue(
            {
                "cumulative-archive-requirement-drift",
                "archive-terminal-revision-drift",
            }
            & {
                failure["code"]
                for failure in payload["failures"]
            },
            payload,
        )

    def test_root_propose_runs_pinned_strict_main_validation(
        self,
    ) -> None:
        invalid = (
            self.root
            / "openspec"
            / "specs"
            / "invalid-probe"
            / "spec.md"
        )
        invalid.parent.mkdir(parents=True, exist_ok=True)
        invalid.write_text(
            "# invalid-probe Specification\n\n"
            "## Purpose\n\n"
            "Describe a substantive invalid strict-validation probe.\n\n"
            "## Requirements\n\n"
            "### Requirement: Invalid prose\n\n"
            "This body has no normative keyword and no Scenario.\n",
            encoding="utf-8",
        )
        payload = resolve(
            self.root,
            self.roadmap,
            self.index,
            "add-example-behavior",
        )
        self.assertFalse(payload["ok"], payload)
        self.assertEqual(
            payload["error_type"],
            "authoritative_spec_validation_failure",
        )
        self.assertIn(
            "authoritative-spec-validation-failed",
            {failure["code"] for failure in payload["failures"]},
            payload,
        )

    def test_resolver_handoff_carries_live_modified_block_and_post_state(self) -> None:
        roadmap = copy.deepcopy(self.roadmap)
        roadmap["capabilities"][0]["lifecycle"] = "existing"
        roadmap["capabilities"][0]["introduced_by"] = None
        impact = roadmap["changes"][0]["capability_impacts"][0]
        impact["capability_effect"] = "evolve"
        impact["expected_base"]["state"] = "present"
        impact["requirement_ops"] = [
            {
                "op": "MODIFIED",
                "requirement": "Expose the example",
            }
        ]
        baseline_content = (
            "# Example Behavior Specification\n\n"
            "## Purpose\n\n"
            "Describe the existing observable example behavior for all authorized clients.\n\n"
            "## Requirements\n\n"
            "### Requirement: Expose the example\n\n"
            "The system SHALL preserve the current example behavior.\n\n"
            "#### Scenario: A valid use succeeds\n\n"
            "- **WHEN** a valid use occurs\n"
            "- **THEN** it succeeds\n\n"
            "#### Scenario: An invalid use is rejected\n\n"
            "- **WHEN** an invalid use occurs\n"
            "- **THEN** it is rejected\n"
        )
        self._set_main_spec_snapshot(
            roadmap, "example-behavior", baseline_content
        )
        self._refresh_selection(roadmap)
        spec = self.root / "openspec/specs/example-behavior/spec.md"
        spec.parent.mkdir(parents=True)
        spec.write_text(baseline_content, encoding="utf-8")
        payload = resolve(
            self.root, roadmap, self.index, "add-example-behavior"
        )
        self.assertTrue(payload["ok"], payload)
        handoff = payload["operation_handoffs"][0]
        self.assertIn(
            "The system SHALL preserve the current example behavior.",
            handoff["current_requirement_block"],
        )
        self.assertEqual(
            handoff["current_scenario_names"],
            ["A valid use succeeds", "An invalid use is rejected"],
        )
        self.assertEqual(
            handoff["expected_post_state"]["body_source"],
            "requirement-seed",
        )
        rendered = as_markdown(payload)
        self.assertIn("## Exact operation handoffs", rendered)
        self.assertIn(
            "The system SHALL preserve the current example behavior.",
            rendered,
        )
        self.assertIn("A valid use succeeds", rendered)
        self.assertEqual(
            handoff["purpose_seed"],
            roadmap["capabilities"][0]["purpose"],
        )
        spec.write_text(
            baseline_content.replace(
                "current example behavior",
                "drifted example behavior",
                1,
            ),
            encoding="utf-8",
        )
        drifted = resolve(
            self.root, roadmap, self.index, "add-example-behavior"
        )
        self.assertFalse(drifted["ok"], drifted)
        self.assertIn(
            "main-spec-initial-baseline-drift",
            {failure["code"] for failure in drifted["failures"]},
            drifted,
        )

    def test_no_delta_change_fails_fast(self) -> None:
        invalid = copy.deepcopy(self.roadmap)
        invalid["changes"][0]["capability_impacts"] = []
        report = validate_roadmap(invalid, self.index, strict=False)
        self.assertIn("no-delta-change", {i["code"] for i in report["issues"]})

    def test_impact_effect_ops_and_snapshot_are_validated(self) -> None:
        invalid = copy.deepcopy(self.roadmap)
        impact = invalid["changes"][0]["capability_impacts"][0]
        impact["capability_effect"] = "introduce"
        impact["requirement_ops"] = [
            {"op": "MODIFIED", "requirement": "Expose the example"}
        ]
        invalid["main_specs_baseline"]["mode"] = "snapshot"
        invalid["main_specs_baseline"]["captured_at"] = "2026-07-27T00:00:00Z"
        impact["expected_base"]["state"] = "present"
        report = validate_roadmap(invalid, self.index, strict=False)
        codes = {issue["code"] for issue in report["issues"]}
        self.assertIn("introduce-op-mismatch", codes)
        self.assertIn("capability-base-state", codes)
        self.assertIn("missing-main-spec-snapshot", codes)

    def test_seed_requires_direct_source_refs(self) -> None:
        invalid = copy.deepcopy(self.roadmap)
        seed = invalid["changes"][0]["artifact_brief"]["specs"][0][
            "requirement_seeds"
        ][0]
        seed["source_refs"] = []
        report = validate_roadmap(invalid, self.index, strict=False)
        self.assertIn("missing-source-ref", {i["code"] for i in report["issues"]})

    def test_source_contract_read_class_is_enforced(self) -> None:
        invalid = copy.deepcopy(self.roadmap)
        ref = invalid["changes"][0]["artifact_brief"]["proposal"][
            "source_contract"
        ]["related_read"][0]
        ref["read_class"] = "must-read"
        report = validate_roadmap(invalid, self.index, strict=False)
        self.assertIn("wrong-read-class", {i["code"] for i in report["issues"]})

    def test_later_capability_touch_requires_baseline_gate(self) -> None:
        invalid = copy.deepcopy(self.roadmap)
        second = copy.deepcopy(invalid["changes"][0])
        second["name"] = "extend-example-behavior"
        second["order"] = 2
        second["title"] = "Extend example behavior"
        second["intent"] = "Extend the behavior."
        second["depends_on"] = [
            {
                "change": "add-example-behavior",
                "type": "implementation",
                "gate": "implemented",
                "rationale": "The base is implemented.",
            }
        ]
        impact = second["capability_impacts"][0]
        impact["capability_effect"] = "evolve"
        impact["requirement_ops"] = [
            {"op": "MODIFIED", "requirement": "Expose the example"}
        ]
        impact["expected_base"]["state"] = "present"
        second["enablers"] = []
        invalid["changes"].append(second)
        invalid["milestones"][0]["changes"].append(second["name"])
        report = validate_roadmap(invalid, self.index, strict=False)
        self.assertIn(
            "capability-evolution-gate", {i["code"] for i in report["issues"]}
        )

    def test_transitive_dependency_edge_is_rejected(self) -> None:
        invalid = copy.deepcopy(self.roadmap)
        for number in (2, 3):
            capability_id = "example-behavior-{}".format(number)
            change = copy.deepcopy(invalid["changes"][0])
            change["name"] = "add-example-behavior-{}".format(number)
            change["title"] = "Add example behavior {}".format(number)
            change["order"] = number
            change["capability_impacts"][0]["capability"] = capability_id
            change["capability_impacts"][0]["expected_base"][
                "spec_path"
            ] = "openspec/specs/{}/spec.md".format(capability_id)
            change["artifact_brief"]["specs"][0]["capability"] = capability_id
            change["enablers"] = []
            invalid["capabilities"].append(
                {
                    **copy.deepcopy(invalid["capabilities"][0]),
                    "id": capability_id,
                    "title": "Example {}".format(number),
                    "introduced_by": change["name"],
                }
            )
            invalid["changes"].append(change)
        invalid["changes"][1]["depends_on"] = [
            {
                "change": "add-example-behavior",
                "type": "implementation",
                "gate": "implemented",
                "rationale": "Direct prerequisite.",
            }
        ]
        invalid["changes"][2]["depends_on"] = [
            {
                "change": "add-example-behavior-2",
                "type": "implementation",
                "gate": "implemented",
                "rationale": "Direct prerequisite.",
            },
            {
                "change": "add-example-behavior",
                "type": "implementation",
                "gate": "implemented",
                "rationale": "Redundant transitive prerequisite.",
            },
        ]
        report = validate_roadmap(invalid, self.index, strict=False)
        self.assertIn(
            "transitive-dependency-edge",
            {i["code"] for i in report["issues"]},
        )

    def test_non_last_touch_behavior_baseline_does_not_gain_exception(self) -> None:
        invalid = copy.deepcopy(self.roadmap)
        self._add_p1_change(invalid)
        dependency = invalid["changes"][1]["depends_on"][0]
        dependency["type"] = "behavior-baseline"
        dependency["gate"] = "specs-synced"
        dependency[
            "rationale"
        ] = "A forged baseline label must not bypass graph validation."
        report = validate_roadmap(invalid, self.index, strict=True)
        self.assertIn(
            "unexpected-behavior-baseline-edge",
            {issue["code"] for issue in report["issues"]},
        )

    def test_dependency_type_is_required_and_bounded(self) -> None:
        invalid = copy.deepcopy(self.roadmap)
        invalid["changes"][0]["depends_on"] = [
            {
                "change": "unknown-change",
                "type": "temporal",
                "gate": "implemented",
                "rationale": "Unsupported dependency type.",
            }
        ]
        report = validate_roadmap(invalid, self.index, strict=False)
        codes = {issue["code"] for issue in report["issues"]}
        self.assertIn("invalid-dependency-type", codes)
        self.assertIn("unknown-change-dependency", codes)

    def test_sizing_exception_and_hard_cap(self) -> None:
        oversized = copy.deepcopy(self.roadmap)
        change = oversized["changes"][0]
        base_capability = oversized["capabilities"][0]
        base_spec = change["artifact_brief"]["specs"][0]
        for number in range(2, 5):
            capability_id = "example-behavior-{}".format(number)
            oversized["capabilities"].append(
                {
                    **copy.deepcopy(base_capability),
                    "id": capability_id,
                    "title": "Example {}".format(number),
                    "introduced_by": change["name"],
                }
            )
            impact = copy.deepcopy(change["capability_impacts"][0])
            impact["capability"] = capability_id
            impact["expected_base"][
                "spec_path"
            ] = "openspec/specs/{}/spec.md".format(capability_id)
            change["capability_impacts"].append(impact)
            spec = copy.deepcopy(base_spec)
            spec["capability"] = capability_id
            change["artifact_brief"]["specs"].append(spec)
        report = validate_roadmap(oversized, self.index, strict=True)
        self.assertIn(
            "sizing-exception-required", {i["code"] for i in report["issues"]}
        )
        change["sizing_exception"] = {
            "rationale": "A single end-to-end contract is inseparable.",
            "validation_strategy": ["Forward-test every capability delta."],
        }
        self._refresh_selection(oversized)
        self.assertTrue(
            validate_roadmap(oversized, self.index, strict=True)["valid"]
        )
        for number in (5, 6):
            capability_id = "example-behavior-{}".format(number)
            oversized["capabilities"].append(
                {
                    **copy.deepcopy(base_capability),
                    "id": capability_id,
                    "title": "Example {}".format(number),
                    "introduced_by": change["name"],
                }
            )
            impact = copy.deepcopy(change["capability_impacts"][0])
            impact["capability"] = capability_id
            impact["expected_base"][
                "spec_path"
            ] = "openspec/specs/{}/spec.md".format(capability_id)
            change["capability_impacts"].append(impact)
            spec = copy.deepcopy(base_spec)
            spec["capability"] = capability_id
            change["artifact_brief"]["specs"].append(spec)
        report = validate_roadmap(oversized, self.index, strict=False)
        self.assertIn("oversized-change", {i["code"] for i in report["issues"]})

    def test_unassigned_in_scope_section_is_rejected(self) -> None:
        invalid = copy.deepcopy(self.roadmap)
        assignment = next(
            item
            for item in invalid["coverage"]["assignments"]
            if item["classification"] == "required"
        )
        assignment["classification"] = "unassigned"
        report = validate_roadmap(invalid, self.index, strict=False)
        self.assertIn(
            "unassigned-in-scope-section",
            {i["code"] for i in report["issues"]},
        )

    def test_outline_blindness_and_selection_digest(self) -> None:
        outline = copy.deepcopy(
            self.roadmap["selection_evidence"]["outlines"][0]
        )
        outline["lens"] = "vertical-slice"
        report = validate_outline(outline, self.index, strict=True)
        self.assertIn("blindness-leak", {i["code"] for i in report["issues"]})
        invalid = copy.deepcopy(self.roadmap)
        invalid["selection_evidence"]["winner"]["outline_sha256"] = "0" * 64
        report = validate_roadmap(invalid, self.index, strict=False)
        self.assertIn(
            "winner-outline-digest", {i["code"] for i in report["issues"]}
        )

    def test_unknown_openspec_metadata_dependency_fails(self) -> None:
        invalid = copy.deepcopy(self.roadmap)
        invalid["changes"][0]["depends_on"] = [
            {
                "change": "unknown-change",
                "type": "implementation",
                "gate": "implemented",
                "rationale": "Invalid test dependency.",
                "metadata_path": ".openspec.yaml",
            }
        ]
        report = validate_roadmap(invalid, self.index, strict=False)
        codes = {issue["code"] for issue in report["issues"]}
        self.assertIn("unsupported-openspec-metadata", codes)
        self.assertIn("unknown-change-dependency", codes)

    def test_unknown_selection_winner_exploit_fails_closed(self) -> None:
        invalid = copy.deepcopy(self.roadmap)
        evaluation = invalid["selection_evidence"]["evaluation"]
        evaluation["selected_candidate"] = "Z"
        winner = invalid["selection_evidence"]["winner"]
        winner["anonymous_id"] = "Z"
        winner["outline_sha256"] = "not-a-digest"
        report = validate_roadmap(invalid, self.index, strict=True)
        codes = {issue["code"] for issue in report["issues"]}
        self.assertFalse(report["valid"])
        self.assertTrue(
            {
                "unknown-selected-candidate",
                "selected-outline-missing",
                "unknown-winner-candidate",
                "unknown-winner-outline",
                "winner-outline-digest-format",
            }.issubset(codes),
            report,
        )
        roadmap_path = self.root / "invalid-roadmap.json"
        index_path = self.root / "source-index.json"
        roadmap_path.write_text(json.dumps(invalid), encoding="utf-8")
        index_path.write_text(json.dumps(self.index), encoding="utf-8")
        with self.assertRaises(ValueError):
            render(roadmap_path, index_path, self.root / "invalid-out")

    def test_winner_projection_normalizes_only_order_insensitive_fields(self) -> None:
        reordered = copy.deepcopy(self.roadmap)
        second_capability = copy.deepcopy(reordered["capabilities"][0])
        second_capability.update(
            {
                "id": "example-observation",
                "title": "Example observation",
                "purpose": "Expose a second observable example outcome.",
                "introduced_by": "add-example-observation",
            }
        )
        reordered["capabilities"].append(second_capability)

        second_change = copy.deepcopy(reordered["changes"][0])
        second_change.update(
            {
                "name": "add-example-observation",
                "order": 2,
                "title": "Add example observation",
                "intent": "Deliver a second observable example outcome.",
            }
        )
        second_change["forward_test_roles"] = []
        second_impact = second_change["capability_impacts"][0]
        second_impact["capability"] = "example-observation"
        second_impact["requirement_ops"][0][
            "requirement"
        ] = "Expose the observation"
        second_impact["expected_base"][
            "spec_path"
        ] = "openspec/specs/example-observation/spec.md"
        second_spec = second_change["artifact_brief"]["specs"][0]
        second_spec["capability"] = "example-observation"
        second_spec["requirement_seeds"][0]["name"] = "Expose the observation"
        reordered["changes"].append(second_change)
        reordered["enablers"][0]["supports_changes"].append(
            "add-example-observation"
        )
        reordered["milestones"][0]["changes"].append(
            "add-example-observation"
        )
        for assignment in reordered["coverage"]["assignments"]:
            if assignment["classification"] == "required":
                assignment["capabilities"].append("example-observation")
        self._refresh_selection(reordered)

        preserved = reordered["selection_evidence"]["outlines"][0]
        projection_digest = _canonical_digest(preserved)
        preserved["capabilities"].reverse()
        preserved["changes"].reverse()
        for change in preserved["changes"]:
            change["evidence_sections"].reverse()
            change["depends_on"].reverse()
        for category in ("required", "related", "deferred", "unassigned"):
            preserved["coverage_summary"][category].reverse()
        for links in preserved["coverage_summary"][
            "capability_links"
        ].values():
            links.reverse()

        preserved_digest = _canonical_digest(preserved)
        self.assertNotEqual(projection_digest, preserved_digest)
        validation = next(
            item
            for item in reordered["selection_evidence"]["validations"]
            if item["anonymous_id"] == "A"
        )
        validation["outline_sha256"] = preserved_digest
        validation["report"] = validate_outline(
            preserved, self.index, strict=True
        )
        reordered["selection_evidence"]["winner"][
            "outline_sha256"
        ] = preserved_digest
        reordered["selection_evidence"]["outline_compatibility"][
            "outline_sha256"
        ] = preserved_digest
        for change in reordered["changes"]:
            for impact in change["capability_impacts"]:
                for refinement in impact[
                    "requirement_refinements"
                ]:
                    refinement["outline_sha256"] = preserved_digest
        evidence_by_key = {}
        for entry in reordered["selection_evidence"]["forward_tests"]:
            if entry["anonymous_id"] == "A":
                entry["outline_sha256"] = preserved_digest
                if entry["phase"] == "revised-expansion":
                    entry["expansion_binding"] = revised_expansion_binding(
                        reordered,
                        next(
                            change
                            for change in reordered["changes"]
                            if change["name"] == entry["change"]
                        ),
                    )
                entry["evidence_sha256"] = _forward_test_digest(entry)
            evidence_by_key[
                (entry["phase"], entry["anonymous_id"], entry["role"])
            ] = entry["evidence_sha256"]
        forward_evaluation = reordered["selection_evidence"][
            "forward_test_evaluation"
        ]
        for result in forward_evaluation["results"]:
            result["evidence_sha256"] = evidence_by_key[
                (
                    result["phase"],
                    result["anonymous_id"],
                    result["role"],
                )
            ]
            result["result_sha256"] = _canonical_digest(
                {
                    key: value
                    for key, value in result.items()
                    if key != "result_sha256"
                }
            )
        forward_evaluation["evaluation_sha256"] = _canonical_digest(
            {
                key: value
                for key, value in forward_evaluation.items()
                if key != "evaluation_sha256"
            }
        )

        report = validate_roadmap(reordered, self.index, strict=True)
        self.assertTrue(report["valid"], report)

    def test_directory_discovery_detects_added_and_removed_members(self) -> None:
        directory_index = build_source_index_from_inputs(
            self.root,
            ["docs"],
            [("docs/old-source.md", "docs/source.md")],
        )
        self.assertEqual(
            directory_index["source_inputs"][0]["kind"], "directory"
        )
        _, failures = _fresh_index(self.root, directory_index)
        self.assertEqual(failures, [])

        added = self.root / "docs/new.md"
        added.write_text("# New source\n\nNew authority.\n", encoding="utf-8")
        _, failures = _fresh_index(self.root, directory_index)
        self.assertIn(
            "source-membership-added",
            {failure["code"] for failure in failures},
        )

        added.unlink()
        self.source.unlink()
        _, failures = _fresh_index(self.root, directory_index)
        self.assertIn(
            "source-membership-removed",
            {failure["code"] for failure in failures},
        )

    def test_source_discovery_descriptors_are_digest_bound(self) -> None:
        tampered_index = copy.deepcopy(self.index)
        tampered_index["source_inputs"] = [
            {
                "kind": "directory",
                "path": "docs",
                "pattern": "**/*.md",
                "portable": True,
            }
        ]
        report = validate_roadmap(
            self.roadmap, tampered_index, strict=False
        )
        self.assertIn(
            "source-index-digest",
            {issue["code"] for issue in report["issues"]},
        )
        outline_report = validate_outline(
            self.roadmap["selection_evidence"]["outlines"][0],
            tampered_index,
            strict=True,
        )
        self.assertFalse(outline_report["valid"])
        self.assertIn(
            "source-index-digest",
            {issue["code"] for issue in outline_report["issues"]},
        )

    def test_coverage_spoof_metadata_cannot_create_provenance(self) -> None:
        invalid = copy.deepcopy(self.roadmap)
        assignment = next(
            item
            for item in invalid["coverage"]["assignments"]
            if item["classification"] == "unassigned"
        )
        assignment["classification"] = "related"
        invalid["coverage_spoof"] = {
            "section_id": assignment["section_id"],
            "read_class": "related-read",
        }
        report = validate_roadmap(invalid, self.index, strict=False)
        codes = {issue["code"] for issue in report["issues"]}
        self.assertIn("unknown-field", codes)
        self.assertIn("coverage-read-class-conflict", codes)

    def test_supporting_objects_may_supply_related_provenance(self) -> None:
        unassigned = next(
            item
            for item in self.roadmap["coverage"]["assignments"]
            if item["classification"] == "unassigned"
        )
        section_id = unassigned["section_id"]
        document = self.index["documents"][0]
        section = next(
            item
            for item in document["sections"]
            if item["section_id"] == section_id
        )
        for owner_group, use_for in (
            ("capabilities", "capability"),
            ("enablers", "enabler"),
            ("milestones", "milestone"),
        ):
            with self.subTest(owner_group=owner_group):
                supporting = copy.deepcopy(self.roadmap)
                supporting_ref = {
                    "doc_id": document["doc_id"],
                    "section_id": section_id,
                    "content_sha256": section["content_sha256"],
                    "use_for": use_for,
                    "read_class": "related-read",
                    "rationale": "Supporting context outside change evidence.",
                }
                supporting[owner_group][0]["source_refs"].append(
                    supporting_ref
                )
                assignment = next(
                    item
                    for item in supporting["coverage"]["assignments"]
                    if item["section_id"] == section_id
                )
                assignment["classification"] = "related"
                assignment["capabilities"] = []
                self._refresh_selection(supporting)
                projected_evidence = {
                    evidence
                    for change in supporting["selection_evidence"][
                        "outlines"
                    ][0]["changes"]
                    for evidence in change["evidence_sections"]
                }
                self.assertNotIn(section_id, projected_evidence)
                report = validate_roadmap(
                    supporting, self.index, strict=True
                )
                self.assertTrue(report["valid"], report)

        invalid_deferred = copy.deepcopy(self.roadmap)
        invalid_deferred["deferred"] = [
            {
                "id": "later-supporting-context",
                "title": "Later supporting context",
                "reason": "Keep deferred provenance class-fixed.",
                "source_refs": [
                    {
                        "doc_id": document["doc_id"],
                        "section_id": section_id,
                        "content_sha256": section["content_sha256"],
                        "use_for": "deferred",
                        "read_class": "related-read",
                        "rationale": "Adversarial deferred read class.",
                    }
                ],
            }
        ]
        report = validate_roadmap(
            invalid_deferred, self.index, strict=False
        )
        self.assertIn(
            "wrong-read-class",
            {issue["code"] for issue in report["issues"]},
        )

    def test_deferred_section_cannot_also_seed_must_read_behavior(self) -> None:
        invalid = copy.deepcopy(self.roadmap)
        negative_ref = self.ref(
            "Current behavior",
            "deferred",
            "negative-and-deferred-read",
        )
        invalid["deferred"] = [
            {
                "id": "later-current-behavior",
                "title": "Later current behavior",
                "reason": "Adversarial classification conflict.",
                "source_refs": [negative_ref],
            }
        ]
        assignment = next(
            item
            for item in invalid["coverage"]["assignments"]
            if item["section_id"] == negative_ref["section_id"]
        )
        assignment["classification"] = "deferred"
        assignment["capabilities"] = []
        report = validate_roadmap(invalid, self.index, strict=False)
        self.assertIn(
            "coverage-read-class-conflict",
            {issue["code"] for issue in report["issues"]},
        )

    def test_requirement_operations_and_seeds_are_bidirectional(self) -> None:
        invalid = copy.deepcopy(self.roadmap)
        invalid["changes"][0]["capability_impacts"][0][
            "requirement_ops"
        ][0]["requirement"] = "Different operation target"
        report = validate_roadmap(invalid, self.index, strict=False)
        codes = {issue["code"] for issue in report["issues"]}
        self.assertIn("requirement-op-seed-missing", codes)
        self.assertIn("seed-without-requirement-op", codes)

    def test_requirement_operation_identities_are_mutually_exclusive(self) -> None:
        rename = lambda source, target: {
            "op": "RENAMED",
            "from": source,
            "to": target,
            "migration_constraint": "Preserve compatibility during migration.",
        }
        cases = [
            (
                "modify-remove",
                [
                    {"op": "MODIFIED", "requirement": "Expose the example"},
                    {
                        "op": "REMOVED",
                        "requirement": "Expose the example",
                        "reason": "The capability is retired.",
                        "migration": "Clients stop using the example behavior.",
                    },
                ],
                ["Expose the example"],
                "requirement-operation-identity-collision",
            ),
            (
                "rename-modify-source",
                [
                    rename("Expose the example", "Renamed example"),
                    {"op": "MODIFIED", "requirement": "Expose the example"},
                ],
                ["Renamed example", "Expose the example"],
                "requirement-operation-identity-collision",
            ),
            (
                "duplicate-rename-source",
                [
                    rename("Expose the example", "Renamed example"),
                    rename("Expose the example", "Second renamed example"),
                ],
                ["Renamed example", "Second renamed example"],
                "requirement-operation-identity-collision",
            ),
            (
                "rename-noop",
                [rename("Expose the example", "Expose the example")],
                ["Expose the example"],
                "requirement-rename-noop",
            ),
            (
                "target-collision",
                [
                    {"op": "ADDED", "requirement": "Renamed example"},
                    rename("Expose the example", "Renamed example"),
                ],
                ["Renamed example"],
                "requirement-operation-identity-collision",
            ),
            (
                "reverse-rename-modify",
                [
                    {
                        "op": "MODIFIED",
                        "requirement": "Renamed example",
                    },
                    rename("Expose the example", "Renamed example"),
                ],
                ["Renamed example"],
                "requirement-rename-modify-order",
            ),
            (
                "separated-rename-modify",
                [
                    rename("Expose the example", "Renamed example"),
                    {
                        "op": "ADDED",
                        "requirement": "Independent example",
                    },
                    {
                        "op": "MODIFIED",
                        "requirement": "Renamed example",
                    },
                ],
                ["Renamed example", "Independent example"],
                "requirement-rename-modify-order",
            ),
            (
                "third-claim-after-rename-modify",
                [
                    rename("Expose the example", "Renamed example"),
                    {
                        "op": "MODIFIED",
                        "requirement": "Renamed example",
                    },
                    {
                        "op": "REMOVED",
                        "requirement": "Renamed example",
                        "reason": "The chained identity is retired.",
                        "migration": "Clients stop using the chained identity.",
                    },
                ],
                ["Renamed example"],
                "requirement-operation-identity-collision",
            ),
        ]
        for label, operations, seed_names, expected_code in cases:
            with self.subTest(label=label):
                invalid = copy.deepcopy(self.roadmap)
                invalid["capabilities"][0]["lifecycle"] = "existing"
                invalid["capabilities"][0]["introduced_by"] = None
                change = invalid["changes"][0]
                impact = change["capability_impacts"][0]
                impact["capability_effect"] = "evolve"
                impact["expected_base"]["state"] = "present"
                impact["requirement_ops"] = operations
                spec = change["artifact_brief"]["specs"][0]
                seed_template = spec["requirement_seeds"][0]
                spec["requirement_seeds"] = []
                for seed_name in seed_names:
                    seed = copy.deepcopy(seed_template)
                    seed["name"] = seed_name
                    spec["requirement_seeds"].append(seed)
                report = validate_roadmap(invalid, self.index, strict=True)
                self.assertFalse(report["valid"])
                self.assertIn(
                    expected_code,
                    {issue["code"] for issue in report["issues"]},
                    report,
                )

    def test_resolver_defensively_rejects_operation_identity_collision(self) -> None:
        invalid = copy.deepcopy(self.roadmap)
        change = invalid["changes"][0]
        impact = change["capability_impacts"][0]
        impact["capability_effect"] = "evolve"
        impact["expected_base"]["state"] = "present"
        impact["requirement_ops"] = [
            {"op": "MODIFIED", "requirement": "Expose the example"},
            {
                "op": "REMOVED",
                "requirement": "Expose the example",
                "reason": "The capability is retired.",
                "migration": "Clients stop using the example behavior.",
            },
        ]
        spec_path = self.root / impact["expected_base"]["spec_path"]
        spec_path.parent.mkdir(parents=True)
        spec_path.write_text(
            "# Example\n\n### Requirement: Expose the example\n",
            encoding="utf-8",
        )
        _, failures = _resolve_main_specs(self.root, invalid, change)
        self.assertIn(
            "requirement-operation-identity-collision",
            {failure["code"] for failure in failures},
        )

        reverse = copy.deepcopy(invalid)
        reverse["changes"][0]["capability_impacts"][0][
            "requirement_ops"
        ] = [
            {"op": "MODIFIED", "requirement": "Renamed example"},
            {
                "op": "RENAMED",
                "from": "Expose the example",
                "to": "Renamed example",
                "migration_constraint": "Preserve compatibility while renaming.",
            },
        ]
        _, reverse_failures = _resolve_main_specs(
            self.root, reverse, reverse["changes"][0]
        )
        self.assertIn(
            "requirement-rename-modify-order",
            {failure["code"] for failure in reverse_failures},
        )

    def test_rename_requires_migration_and_target_seed(self) -> None:
        invalid = copy.deepcopy(self.roadmap)
        invalid["changes"][0]["capability_impacts"][0]["requirement_ops"] = [
            {
                "op": "RENAMED",
                "from": "Old requirement name",
                "to": "New requirement name",
            }
        ]
        report = validate_roadmap(invalid, self.index, strict=False)
        codes = {issue["code"] for issue in report["issues"]}
        self.assertIn("required-text", codes)
        self.assertIn("requirement-op-seed-missing", codes)
        self.assertIn("seed-without-requirement-op", codes)

    def test_rename_then_modify_new_name_is_one_legal_chain(self) -> None:
        chained = copy.deepcopy(self.roadmap)
        chained["capabilities"][0]["lifecycle"] = "existing"
        chained["capabilities"][0]["introduced_by"] = None
        impact = chained["changes"][0]["capability_impacts"][0]
        impact["capability_effect"] = "evolve"
        impact["expected_base"]["state"] = "present"
        impact["requirement_ops"] = [
            {
                "op": "RENAMED",
                "from": "Legacy example",
                "to": "Expose the example",
                "migration_constraint": "Preserve the current scenario identities while renaming.",
            },
            {
                "op": "MODIFIED",
                "requirement": "Expose the example",
            },
        ]
        baseline_content = (
            "# Example Behavior Specification\n\n"
            "## Purpose\n\n"
            "Describe the legacy example behavior before its ordered rename "
            "and modification are proposed.\n\n"
            "## Requirements\n\n"
            "### Requirement: Legacy example\n\n"
            "The system SHALL preserve the legacy example baseline.\n\n"
            "#### Scenario: A valid use succeeds\n\n"
            "- **WHEN** a valid use occurs\n"
            "- **THEN** it succeeds\n\n"
            "#### Scenario: An invalid use is rejected\n\n"
            "- **WHEN** an invalid use occurs\n"
            "- **THEN** it is rejected\n"
        )
        self._set_main_spec_snapshot(
            chained, "example-behavior", baseline_content
        )
        self._refresh_selection(chained)
        report = validate_roadmap(chained, self.index, strict=True)
        self.assertTrue(report["valid"], report)
        spec_path = self.root / impact["expected_base"]["spec_path"]
        spec_path.parent.mkdir(parents=True, exist_ok=True)
        spec_path.write_text(baseline_content, encoding="utf-8")
        payload = resolve(
            self.root, chained, self.index, "add-example-behavior"
        )
        self.assertTrue(payload["ok"], payload)
        modified_handoff = next(
            handoff
            for handoff in payload["operation_handoffs"]
            if handoff["operation"]["op"] == "MODIFIED"
        )
        self.assertEqual(
            modified_handoff["base_requirement"], "Legacy example"
        )
        self.assertEqual(
            modified_handoff["rename_then_modify"],
            {"from": "Legacy example", "to": "Expose the example"},
        )
        self.assertIn(
            "### Requirement: Legacy example",
            modified_handoff["current_requirement_block"],
        )
        self.assertEqual(
            modified_handoff["current_scenario_names"],
            [
                "A valid use succeeds",
                "An invalid use is rejected",
            ],
        )
        self.assertIn(
            "Ordered chain: `RENAMED(Legacy example→Expose the example)`",
            as_markdown(payload),
        )

    def test_pure_rename_preserves_live_body_and_scenarios(self) -> None:
        renamed = copy.deepcopy(self.roadmap)
        renamed["capabilities"][0]["lifecycle"] = "existing"
        renamed["capabilities"][0]["introduced_by"] = None
        impact = renamed["changes"][0]["capability_impacts"][0]
        impact["capability_effect"] = "evolve"
        impact["expected_base"]["state"] = "present"
        impact["requirement_ops"] = [
            {
                "op": "RENAMED",
                "from": "Legacy example",
                "to": "Expose the example",
                "migration_constraint": (
                    "Preserve behavior and Scenario identities exactly."
                ),
            }
        ]
        baseline_content = (
            "# Example Behavior Specification\n\n"
            "## Purpose\n\n"
            "Preserve the existing example behavior through a heading-only rename.\n\n"
            "## Requirements\n\n"
            "### Requirement: Legacy example\n\n"
            "The system SHALL expose the documented outcome.\n\n"
            "#### Scenario: A valid use succeeds\n\n"
            "- **WHEN** a valid use occurs\n"
            "- **THEN** it succeeds\n\n"
            "#### Scenario: An invalid use is rejected\n\n"
            "- **WHEN** an invalid use occurs\n"
            "- **THEN** it is rejected\n"
        )
        self._set_main_spec_snapshot(
            renamed, "example-behavior", baseline_content
        )
        self._refresh_selection(renamed)
        report = validate_roadmap(renamed, self.index, strict=True)
        self.assertTrue(report["valid"], report)
        spec_path = self.root / impact["expected_base"]["spec_path"]
        spec_path.parent.mkdir(parents=True, exist_ok=True)
        spec_path.write_text(baseline_content, encoding="utf-8")
        payload = resolve(
            self.root, renamed, self.index, "add-example-behavior"
        )
        self.assertTrue(payload["ok"], payload)
        self.assertEqual(
            payload["operation_handoffs"][0]["expected_post_state"][
                "body_source"
            ],
            "preserve-current-block",
        )

        divergent = copy.deepcopy(renamed)
        divergent["changes"][0]["artifact_brief"]["specs"][0][
            "requirement_seeds"
        ][0]["behavior"] = (
            "The system SHALL silently change behavior during a rename."
        )
        _, failures = _resolve_main_specs(
            self.root, divergent, divergent["changes"][0]
        )
        self.assertIn(
            "requirement-pure-rename-seed-drift",
            {failure["code"] for failure in failures},
            failures,
        )

    def test_forward_replay_contract_rejects_reverse_rename_modify(
        self,
    ) -> None:
        impact = {
            "capability": "example-behavior",
            "capability_effect": "evolve",
            "requirement_ops": [
                {
                    "op": "MODIFIED",
                    "requirement": "Renamed example",
                },
                {
                    "op": "RENAMED",
                    "from": "Legacy example",
                    "to": "Renamed example",
                    "migration_constraint": "Preserve compatibility while renaming.",
                },
            ],
        }
        delta = (
            "## MODIFIED Requirements\n\n"
            "### Requirement: Renamed example\n\n"
            "The system SHALL expose the renamed example.\n\n"
            "#### Scenario: Renamed behavior succeeds\n\n"
            "- **WHEN** the renamed behavior is requested\n"
            "- **THEN** it succeeds\n\n"
            "## RENAMED Requirements\n\n"
            "- FROM: `### Requirement: Legacy example`\n"
            "- TO: `### Requirement: Renamed example`\n"
        )
        issues = self._forward_delta_contract_issues(
            "revised-expansion", impact, impact, delta
        )
        self.assertIn(
            "forward-test-requirement-operation-conflict",
            {issue["code"] for issue in issues},
            issues,
        )

    def test_openspec_1_6_rejects_retire_and_last_requirement_removal(
        self,
    ) -> None:
        baseline_one = (
            "# Example Specification\n\n"
            "## Purpose\n\n"
            "Preserve a substantive brownfield capability while removal "
            "semantics are validated.\n\n"
            "## Requirements\n\n"
            "### Requirement: Expose the example\n\n"
            "The system SHALL preserve the current example behavior.\n\n"
            "#### Scenario: Existing behavior\n\n"
            "- **WHEN** the behavior is used\n"
            "- **THEN** it remains valid\n"
        )
        baseline_two = (
            baseline_one
            + "\n### Requirement: Keep the example\n\n"
            "The system SHALL retain an unaffected example behavior.\n\n"
            "#### Scenario: Retained behavior\n\n"
            "- **WHEN** the other behavior is removed\n"
            "- **THEN** this behavior remains valid\n"
        )

        def removal_roadmap(effect, baseline):
            candidate = copy.deepcopy(self.roadmap)
            capability = candidate["capabilities"][0]
            capability["lifecycle"] = "existing"
            capability["introduced_by"] = None
            impact = candidate["changes"][0]["capability_impacts"][0]
            impact["capability_effect"] = effect
            impact["requirement_ops"] = [
                {
                    "op": "REMOVED",
                    "requirement": "Expose the example",
                    "reason": "The capability behavior is superseded.",
                    "migration": "Clients use the retained replacement.",
                }
            ]
            impact["expected_base"]["state"] = "present"
            candidate["changes"][0]["artifact_brief"]["specs"][0][
                "requirement_seeds"
            ] = []
            self._set_main_spec_snapshot(
                candidate, "example-behavior", baseline
            )
            return candidate

        last_retire = removal_roadmap("retire", baseline_one)
        last_retire_report = validate_roadmap(
            last_retire, self.index, strict=False
        )
        self.assertIn(
            "retire-last-requirement-unsupported",
            {
                issue["code"]
                for issue in last_retire_report["issues"]
            },
            last_retire_report,
        )

        partial_retire = removal_roadmap("retire", baseline_two)
        partial_retire_report = validate_roadmap(
            partial_retire, self.index, strict=False
        )
        self.assertIn(
            "retire-partial-removal-unsupported",
            {
                issue["code"]
                for issue in partial_retire_report["issues"]
            },
            partial_retire_report,
        )

        last_evolve = removal_roadmap("evolve", baseline_one)
        last_evolve_report = validate_roadmap(
            last_evolve, self.index, strict=False
        )
        self.assertIn(
            "last-requirement-removal-unsupported",
            {
                issue["code"]
                for issue in last_evolve_report["issues"]
            },
            last_evolve_report,
        )
        for version in ("1.6.0-rc.1", "1.6.0+build.1"):
            with self.subTest(version=version):
                versioned_retire = removal_roadmap(
                    "retire", baseline_one
                )
                versioned_retire["openspec"]["version"] = version
                report = validate_roadmap(
                    versioned_retire,
                    self.index,
                    strict=False,
                    replay_forward=False,
                )
                self.assertIn(
                    "retire-last-requirement-unsupported",
                    {issue["code"] for issue in report["issues"]},
                    report,
                )

    def test_openspec_version_requires_canonical_semver(self) -> None:
        outline_template = copy.deepcopy(
            self.roadmap["selection_evidence"]["outlines"][0]
        )
        for version in (
            " 1.6.0",
            "1.6.0 ",
            "v1.6.0",
            "1.6.0-rc.01",
            "1.06.0",
            "1.6.1٢",
            "１.6.0",
        ):
            with self.subTest(version=version):
                invalid = copy.deepcopy(self.roadmap)
                invalid["openspec"]["version"] = version
                report = validate_roadmap(
                    invalid,
                    self.index,
                    strict=False,
                    replay_forward=False,
                )
                self.assertIn(
                    "openspec-version-semver",
                    {issue["code"] for issue in report["issues"]},
                    report,
                )
                outline = copy.deepcopy(outline_template)
                outline["openspec"]["version"] = version
                outline_report = validate_outline(
                    outline, self.index, strict=False
                )
                self.assertIn(
                    "openspec-version-semver",
                    {
                        issue["code"]
                        for issue in outline_report["issues"]
                    },
                    outline_report,
                )
        for version in ("1.6.0-rc.1", "1.6.0+build.1"):
            with self.subTest(canonical=version):
                valid = copy.deepcopy(self.roadmap)
                valid["openspec"]["version"] = version
                report = validate_roadmap(
                    valid,
                    self.index,
                    strict=False,
                    replay_forward=False,
                )
                self.assertNotIn(
                    "openspec-version-semver",
                    {issue["code"] for issue in report["issues"]},
                    report,
                )

    def test_retire_still_rejects_non_removed_ops_and_seeds(self) -> None:
        invalid = copy.deepcopy(self.roadmap)
        capability = invalid["capabilities"][0]
        capability["lifecycle"] = "existing"
        capability["introduced_by"] = None
        impact = invalid["changes"][0]["capability_impacts"][0]
        impact["capability_effect"] = "retire"
        impact["requirement_ops"] = [
            {
                "op": "REMOVED",
                "requirement": "Expose the example",
                "reason": "The capability is retired.",
                "migration": "Clients stop using the example behavior.",
            }
        ]
        impact["expected_base"]["state"] = "present"
        report = validate_roadmap(invalid, self.index, strict=False)
        codes = {issue["code"] for issue in report["issues"]}
        self.assertIn("retire-requirement-seeds", codes)
        self.assertIn("seed-without-requirement-op", codes)

    def test_removed_reason_migration_real_archive_and_post_state(self) -> None:
        removed = copy.deepcopy(self.roadmap)
        removed["capabilities"][0]["lifecycle"] = "existing"
        removed["capabilities"][0]["introduced_by"] = None
        change = removed["changes"][0]
        impact = change["capability_impacts"][0]
        impact["capability_effect"] = "evolve"
        impact["expected_base"]["state"] = "present"
        impact["requirement_ops"] = [
            {
                "op": "REMOVED",
                "requirement": "Expose the example",
                "reason": "The legacy behavior is superseded.",
                "migration": "Clients use the retained baseline behavior.",
            }
        ]
        change["artifact_brief"]["specs"][0][
            "requirement_seeds"
        ] = []
        baseline_content = (
            "# example-behavior Specification\n\n"
            "## Purpose\n\n"
            "This forward-test baseline verifies strict OpenSpec validation "
            "and archive replay without weakening the production contract.\n\n"
            "## Requirements\n\n"
            "### Requirement: Expose the example\n\n"
            "The system SHALL preserve the existing baseline.\n\n"
            "#### Scenario: Existing baseline\n\n"
            "- **WHEN** the baseline is exercised\n"
            "- **THEN** it remains valid\n\n"
            "### Requirement: Retained baseline\n\n"
            "The system SHALL retain an unaffected baseline requirement.\n\n"
            "#### Scenario: Retain unaffected behavior\n\n"
            "- **WHEN** the removed behavior is archived\n"
            "- **THEN** the unaffected behavior remains\n"
        )
        self._set_main_spec_snapshot(
            removed, "example-behavior", baseline_content
        )
        self._refresh_selection(removed)
        report = validate_roadmap(removed, self.index, strict=True)
        self.assertTrue(report["valid"], report)

        entry = next(
            item
            for item in removed["selection_evidence"]["forward_tests"]
            if item["phase"] == "revised-expansion"
        )
        delta = next(
            artifact
            for artifact in entry["artifacts"]
            if artifact["kind"] == "delta-spec"
        )
        self.assertIn(
            "**Reason**: The legacy behavior is superseded.",
            delta["content"],
        )
        self.assertIn(
            "**Migration**: Clients use the retained baseline behavior.",
            delta["content"],
        )
        replayed = replay_forward_workspace(
            entry["artifacts"],
            entry["artifact_set_sha256"],
            entry["change"],
            removed["openspec"]["version"],
            self._archive_contract_for_entry(removed, entry),
        )
        requirements = replayed["expected_post_state"][
            "capabilities"
        ]["example-behavior"]["requirements"]
        self.assertNotIn("Expose the example", requirements)
        self.assertIn("Retained baseline", requirements)
        self.assertEqual(
            replayed["purpose_remediation_required"], []
        )
        last_requirement_artifacts = copy.deepcopy(entry["artifacts"])
        last_requirement_main = next(
            artifact
            for artifact in last_requirement_artifacts
            if artifact["kind"] == "main-spec"
        )
        last_requirement_main["content"] = (
            baseline_content.split(
                "\n\n### Requirement: Retained baseline", 1
            )[0]
            + "\n"
        )
        last_requirement_main["content_sha256"] = _content_sha256(
            last_requirement_main["content"]
        )
        with self.assertRaises(OpenSpecExecutionError) as caught:
            replay_forward_workspace(
                last_requirement_artifacts,
                _forward_artifact_set_digest(
                    last_requirement_artifacts
                ),
                entry["change"],
                removed["openspec"]["version"],
                self._archive_contract_for_entry(removed, entry),
            )
        self.assertIn(
            "archive_spec_validation_failed", str(caught.exception)
        )

        malformed_artifacts = copy.deepcopy(entry["artifacts"])
        malformed_delta = next(
            artifact
            for artifact in malformed_artifacts
            if artifact["kind"] == "delta-spec"
        )
        malformed_delta["content"] = malformed_delta["content"].replace(
            "**Reason**: The legacy behavior is superseded.\n\n"
            "**Migration**: Clients use the retained baseline behavior.",
            "Removal metadata is intentionally non-canonical.",
        )
        malformed_delta["content_sha256"] = _content_sha256(
            malformed_delta["content"]
        )
        with self.assertRaises(OpenSpecExecutionError):
            replay_forward_workspace(
                malformed_artifacts,
                _forward_artifact_set_digest(malformed_artifacts),
                entry["change"],
                removed["openspec"]["version"],
                self._archive_contract_for_entry(removed, entry),
            )

    def test_archived_removed_metadata_is_exact_and_order_independent(
        self,
    ) -> None:
        capability = "metadata-probe"
        roadmap_change = {
            "name": "remove-metadata-probe",
            "capability_impacts": [
                {
                    "capability": capability,
                    "requirement_ops": [
                        {
                            "op": "REMOVED",
                            "requirement": "Legacy one",
                            "reason": "The first behavior is superseded.",
                            "migration": "Clients use replacement one.",
                        },
                        {
                            "op": "REMOVED",
                            "requirement": "Legacy two",
                            "reason": "Café behavior is superseded.",
                            "migration": "Clients use replacement two.",
                        },
                    ],
                }
            ],
        }
        archive = (
            self.root
            / "openspec"
            / "changes"
            / "archive"
            / "2026-07-27-remove-metadata-probe"
        )
        delta_path = archive / "specs" / capability / "spec.md"
        delta_path.parent.mkdir(parents=True)
        exact_reordered = (
            "## REMOVED Requirements\n\n"
            "### Requirement: Legacy two\n\n"
            "**Reason**: Café behavior is superseded.\n\n"
            "**Migration**: Clients use replacement two.\n\n"
            "### Requirement: Legacy one\n\n"
            "**Reason**: The first behavior is superseded.\n\n"
            "**Migration**: Clients use replacement one.\n"
        )
        delta_path.write_text(exact_reordered, encoding="utf-8")
        _, exact_failures = _verify_archived_delta(
            self.root, roadmap_change, archive
        )
        self.assertEqual(exact_failures, [])

        delta_path.write_text(
            exact_reordered.replace(
                "Café behavior", "Cafe\u0301 behavior"
            ),
            encoding="utf-8",
        )
        _, unicode_failures = _verify_archived_delta(
            self.root, roadmap_change, archive
        )
        unicode_mismatches = [
            failure
            for failure in unicode_failures
            if failure["code"]
            == "archived-removed-metadata-mismatch"
        ]
        self.assertEqual(len(unicode_mismatches), 1, unicode_failures)
        self.assertEqual(unicode_mismatches[0]["field"], "reason")

        delta_path.write_text(
            exact_reordered.replace(
                "replacement one.", "replacement one!"
            ),
            encoding="utf-8",
        )
        _, character_failures = _verify_archived_delta(
            self.root, roadmap_change, archive
        )
        self.assertIn(
            "archived-removed-metadata-mismatch",
            {failure["code"] for failure in character_failures},
            character_failures,
        )

        invalid = copy.deepcopy(self.roadmap)
        operation = invalid["changes"][0]["capability_impacts"][0][
            "requirement_ops"
        ][0]
        operation.clear()
        operation.update(
            {
                "op": "REMOVED",
                "requirement": "Expose the example",
                "reason": " Leading whitespace is not canonical.",
                "migration": "Clients\nuse a replacement.",
            }
        )
        report = validate_roadmap(invalid, self.index, strict=False)
        self.assertIn(
            "removed-metadata-format",
            {issue["code"] for issue in report["issues"]},
            report,
        )

    def test_archive_discovery_stat_races_are_structured_failures(
        self,
    ) -> None:
        change_name = "race-probe"
        archive = (
            self.root
            / "openspec"
            / "changes"
            / "archive"
            / "2026-07-27-race-probe"
        )
        capability_directory = archive / "specs" / "race-capability"
        capability_directory.mkdir(parents=True)
        real_lstat = Path.lstat

        def archive_entry_race(path):
            if path == archive:
                raise FileNotFoundError("archive entry disappeared")
            return real_lstat(path)

        with mock.patch.object(
            Path, "lstat", autospec=True, side_effect=archive_entry_race
        ):
            discovered, failures = _archived_change_directory(
                self.root, change_name
            )
        self.assertIsNone(discovered)
        self.assertIn(
            "archive-directory-entry-unreadable",
            {failure["code"] for failure in failures},
            failures,
        )

        roadmap_change = {
            "name": change_name,
            "capability_impacts": [
                {
                    "capability": "race-capability",
                    "requirement_ops": [
                        {
                            "op": "ADDED",
                            "requirement": "Race behavior",
                        }
                    ],
                }
            ],
        }

        def delta_entry_race(path):
            if path == capability_directory:
                raise FileNotFoundError(
                    "delta capability entry disappeared"
                )
            return real_lstat(path)

        with mock.patch.object(
            Path, "lstat", autospec=True, side_effect=delta_entry_race
        ):
            _, delta_failures = _verify_archived_delta(
                self.root, roadmap_change, archive
            )
        self.assertIn(
            "archived-delta-unreadable",
            {failure["code"] for failure in delta_failures},
            delta_failures,
        )

    def test_delta_structure_and_removed_metadata_are_fence_aware(self) -> None:
        fenced_metadata = parse_delta_spec(
            "## REMOVED Requirements\n\n"
            "### Requirement: Retire the legacy behavior\n\n"
            "```markdown\n"
            "**Reason**: This fenced sentence is not metadata.\n\n"
            "**Migration**: This fenced sentence is not metadata.\n"
            "```\n\n"
            "#### Scenario: Legacy use\n\n"
            "- **WHEN** a legacy client calls the behavior\n"
            "- **THEN** the migration is required\n"
        )
        self.assertTrue(fenced_metadata["errors"])
        self.assertEqual(
            fenced_metadata["REMOVED"][0]["reason"], ""
        )
        self.assertEqual(
            fenced_metadata["REMOVED"][0]["migration"], ""
        )

        for malformed_body in (
            (
                "**Reason**: First reason.\n\n"
                "**Reason**: Duplicate reason.\n\n"
                "**Migration**: Use the replacement."
            ),
            (
                "**Reason**: Retire the old behavior.\n\n"
                "**Migration**: Use the replacement.\n\n"
                "**Migration**: Duplicate migration."
            ),
            (
                "#### Scenario: Legacy use\n\n"
                "- **WHEN** it is called\n"
                "- **THEN** it is retired\n\n"
                "**Reason**: Too late.\n\n"
                "**Migration**: Too late."
            ),
            (
                "**reason**: Lowercase is not canonical.\n\n"
                "**Migration**: Use the replacement."
            ),
            (
                "**Reason**: Canonical reason.\n\n"
                "**migration**: Lowercase is not canonical."
            ),
            (
                " **Reason**: Leading space is forbidden.\n\n"
                "**Migration**: Use the replacement."
            ),
            (
                "\t**Reason**: Leading tab is forbidden.\n\n"
                "**Migration**: Use the replacement."
            ),
        ):
            with self.subTest(body=malformed_body):
                parsed = parse_delta_spec(
                    "## REMOVED Requirements\n\n"
                    "### Requirement: Retire the legacy behavior\n\n"
                    "{}\n".format(malformed_body)
                )
                self.assertTrue(parsed["errors"], parsed)
        canonical_removed = parse_delta_spec(
            "## REMOVED Requirements\n\n"
            "### Requirement: Retire the legacy behavior\n\n"
            "**Reason**: Retire the obsolete behavior.\n\n"
            "**Migration**: Use the replacement behavior.\n"
        )
        self.assertEqual(canonical_removed["errors"], [])

        fenced_structure = parse_delta_spec(
            "```markdown\n"
            "## REMOVED Requirements\n\n"
            "### Requirement: Fenced fake requirement\n"
            "```\n\n"
            "## ADDED Requirements\n\n"
            "### Requirement: Real behavior\n\n"
            "The system SHALL preserve fenced examples as body text.\n\n"
            "```markdown\n"
            "### Requirement: Nested fake requirement\n\n"
            "#### Scenario: Nested fake scenario\n"
            "```\n\n"
            "#### Scenario: Real scenario\n\n"
            "- **WHEN** the behavior is used\n"
            "- **THEN** it succeeds\n"
        )
        self.assertEqual(fenced_structure["errors"], [])
        self.assertEqual(fenced_structure["sections"], ["ADDED"])
        self.assertEqual(
            [item["name"] for item in fenced_structure["ADDED"]],
            ["Real behavior"],
        )
        self.assertEqual(
            fenced_structure["ADDED"][0]["scenarios"],
            ["Real scenario"],
        )
        self.assertIn(
            "### Requirement: Nested fake requirement",
            fenced_structure["ADDED"][0]["raw"],
        )
        fenced_rename = parse_delta_spec(
            "## RENAMED Requirements\n\n"
            "```markdown\n"
            "FROM: `### Requirement: Fenced old`\n"
            "TO: `### Requirement: Fenced new`\n"
            "```\n\n"
            "FROM: `### Requirement: Real old`\n"
            "TO: `### Requirement: Real new`\n"
        )
        self.assertEqual(fenced_rename["errors"], [])
        self.assertEqual(
            fenced_rename["RENAMED"],
            [{"from": "Real old", "to": "Real new"}],
        )
        fenced_main = parse_main_spec(
            "```markdown\n"
            "# Fenced fake title\n"
            "## Purpose\n\nFenced fake purpose.\n"
            "## Requirements\n\n"
            "### Requirement: Fenced fake requirement\n"
            "```\n\n"
            "# Real Specification\n\n"
            "## Purpose\n\n"
            "Describe the real capability and its observable behavior.\n\n"
            "## Requirements\n\n"
            "### Requirement: Real requirement\n\n"
            "The system SHALL preserve the real behavior.\n\n"
            "#### Scenario: Real main scenario\n\n"
            "- **WHEN** it is used\n"
            "- **THEN** it succeeds\n"
        )
        self.assertEqual(fenced_main["errors"], [])
        self.assertEqual(fenced_main["title"], "Real Specification")
        self.assertEqual(
            [item["name"] for item in fenced_main["requirements"]],
            ["Real requirement"],
        )
        for label, fenced_prefix in (
            (
                "tilde",
                "~~~markdown\n"
                "## REMOVED Requirements\n"
                "### Requirement: Tilde fake\n"
                "~~~\n",
            ),
            (
                "long-backtick",
                "````markdown\n"
                "## REMOVED Requirements\n"
                "```\n"
                "### Requirement: Inner-three-backtick fake\n"
                "```\n"
                "````\n",
            ),
        ):
            with self.subTest(fence=label):
                parsed = parse_delta_spec(
                    fenced_prefix
                    + "\n## ADDED Requirements\n\n"
                    "### Requirement: Outside real\n\n"
                    "The system SHALL preserve the outside behavior.\n\n"
                    "#### Scenario: Outside scenario\n\n"
                    "- **WHEN** it is used\n"
                    "- **THEN** it succeeds\n"
                )
                self.assertEqual(parsed["errors"], [])
                self.assertEqual(parsed["sections"], ["ADDED"])
                self.assertEqual(
                    [item["name"] for item in parsed["ADDED"]],
                    ["Outside real"],
                )

    def test_purpose_quality_is_canonical_across_all_boundaries(self) -> None:
        rejected = [
            "",
            "TBD",
            "TODO",
            "TBA",
            "TBC",
            "FIXME",
            "N/A",
            "placeholder",
            "<insert purpose here>",
            "Update Purpose after archive.",
            (
                "FIXME: replace this placeholder Purpose with a real "
                "capability description before proposing production artifacts."
            ),
            (
                "TODO: write a source-backed Purpose before using this "
                "capability in production."
            ),
            "XXX: write a real purpose here.",
            (
                "TBD - replace this template Purpose with a complete "
                "capability description before proposing."
            ),
            (
                "Template: insert the capability Purpose here before "
                "proposing production artifacts."
            ),
            (
                "TBD - created by archiving change add-example. "
                "Update Purpose after archive."
            ),
        ]
        for value in rejected:
            with self.subTest(value=value):
                self.assertTrue(is_placeholder_purpose(value))
        substantive = (
            "Reject TODO markers supplied by clients while preserving "
            "substantive descriptions of behavior."
        )
        self.assertFalse(is_placeholder_purpose(substantive))
        self.assertFalse(
            is_openspec_generated_placeholder_purpose(substantive)
        )
        self.assertTrue(
            is_openspec_generated_placeholder_purpose(rejected[-1])
        )

        invalid_roadmap = copy.deepcopy(self.roadmap)
        invalid_roadmap["capabilities"][0]["purpose"] = "FIXME"
        report = validate_roadmap(
            invalid_roadmap,
            self.index,
            strict=False,
            replay_forward=False,
        )
        self.assertIn(
            "placeholder-capability-purpose",
            {issue["code"] for issue in report["issues"]},
        )

        invalid_outline = copy.deepcopy(
            self.roadmap["selection_evidence"]["outlines"][0]
        )
        invalid_outline["capabilities"][0][
            "purpose"
        ] = "<insert purpose here>"
        outline_report = validate_outline(
            invalid_outline, self.index, strict=False
        )
        self.assertIn(
            "placeholder-capability-purpose",
            {issue["code"] for issue in outline_report["issues"]},
        )

        live = copy.deepcopy(self.roadmap)
        live["capabilities"][0]["lifecycle"] = "existing"
        live["capabilities"][0]["introduced_by"] = None
        impact = live["changes"][0]["capability_impacts"][0]
        impact["capability_effect"] = "evolve"
        impact["expected_base"]["state"] = "present"
        impact["requirement_ops"][0]["op"] = "MODIFIED"
        spec_path = self.root / impact["expected_base"]["spec_path"]
        spec_path.parent.mkdir(parents=True, exist_ok=True)
        spec_path.write_text(
            "# Example Specification\n\n"
            "## Purpose\n\nFIXME\n\n"
            "## Requirements\n\n"
            "### Requirement: Expose the example\n\n"
            "The system SHALL expose the example.\n\n"
            "#### Scenario: Use the example\n\n"
            "- **WHEN** it is used\n"
            "- **THEN** it succeeds\n",
            encoding="utf-8",
        )
        snapshots, failures = _resolve_main_specs(
            self.root, live, live["changes"][0]
        )
        self.assertEqual(snapshots[0]["purpose"], "FIXME")
        self.assertIn(
            "placeholder-main-spec-purpose",
            {failure["code"] for failure in failures},
        )

        entry = next(
            item
            for item in self.roadmap["selection_evidence"][
                "forward_tests"
            ]
            if item["phase"] == "revised-expansion"
        )
        contract = self._archive_contract_for_entry(
            self.roadmap, entry
        )
        contract["purpose_seeds"]["example-behavior"] = (
            "FIXME: replace this placeholder Purpose with a real "
            "capability description before proposing production artifacts."
        )
        with self.assertRaises(OpenSpecExecutionError):
            replay_forward_workspace(
                entry["artifacts"],
                entry["artifact_set_sha256"],
                entry["change"],
                self.roadmap["openspec"]["version"],
                contract,
            )

    def test_nonempty_document_preamble_becomes_coverage_section(self) -> None:
        preamble_source = self.root / "docs/preamble.md"
        preamble_source.write_text(
            "---\ntitle: Source authority\n---\n# First heading\n\nBody.\n",
            encoding="utf-8",
        )
        index = build_source_index(self.root, [preamble_source])
        sections = index["documents"][0]["sections"]
        self.assertTrue(sections[0]["synthetic"])
        self.assertEqual(sections[0]["title"], "Document preamble")
        self.assertEqual((sections[0]["line_start"], sections[0]["line_end"]), (1, 3))
        self.assertEqual(index["documents"][0]["section_count"], 2)

    def test_decision_engine_phase_boundary_is_structured_and_ordered(self) -> None:
        invalid = copy.deepcopy(self.roadmap)
        invalid["planning_profile"] = "decision-engine"
        boundary_ref = self.ref(
            "Product baseline",
            "deferred",
            "negative-and-deferred-read",
        )
        invalid["phase_guardrails"] = [
            {
                "id": "p0-list-fixture-boundary",
                "current_stage": "p0",
                "deferred_stage": "p0",
                "allowed": ["Read-only fixture consumption."],
                "deferred": ["Interactive list mutation."],
                "high_risk_permissions": ["Credential changes."],
                "fixture_policy": {
                    "resource": "list",
                    "mode": "interactive",
                    "interactive_maintenance": True,
                },
                "permission_boundary": {
                    "stage": "p0",
                    "protected_operations": ["list-mutation"],
                },
                "source_refs": [boundary_ref],
            }
        ]
        assignment = next(
            item
            for item in invalid["coverage"]["assignments"]
            if item["section_id"] == boundary_ref["section_id"]
        )
        assignment["classification"] = "deferred"
        report = validate_roadmap(invalid, self.index, strict=False)
        codes = {issue["code"] for issue in report["issues"]}
        self.assertTrue(
            {
                "invalid-stage-boundary",
                "decision-engine-stage-boundary",
                "decision-engine-fixture-policy",
                "decision-engine-permission-boundary",
            }.issubset(codes),
            report,
        )

    def test_renderer_removes_only_owned_unchanged_stale_files(self) -> None:
        roadmap_path = self.root / "roadmap.json"
        index_path = self.root / "source-index.json"
        output = self.root / "rendered"
        roadmap_path.write_text(json.dumps(self.roadmap), encoding="utf-8")
        index_path.write_text(json.dumps(self.index), encoding="utf-8")
        render(roadmap_path, index_path, output)

        obsolete = output / "packets/99-obsolete.md"
        obsolete.write_text("obsolete generated packet\n", encoding="utf-8")
        user_file = output / "packets/user-note.md"
        user_file.write_text("preserve me\n", encoding="utf-8")
        manifest_path = output / "render-manifest.json"
        previous = json.loads(manifest_path.read_text(encoding="utf-8"))
        previous["generated_files"].append(
            {
                "path": "packets/99-obsolete.md",
                "sha256": hashlib.sha256(obsolete.read_bytes()).hexdigest(),
            }
        )
        manifest_path.write_text(json.dumps(previous), encoding="utf-8")

        manifest = render(roadmap_path, index_path, output)
        self.assertFalse(obsolete.exists())
        self.assertTrue(user_file.exists())
        self.assertNotIn(
            "packets/99-obsolete.md",
            {record["path"] for record in manifest["generated_files"]},
        )

    def test_renderer_stale_leaf_symlink_never_deletes_target(self) -> None:
        roadmap_path = self.root / "roadmap.json"
        index_path = self.root / "source-index.json"
        output = self.root / "symlink-render"
        roadmap_path.write_text(json.dumps(self.roadmap), encoding="utf-8")
        index_path.write_text(json.dumps(self.index), encoding="utf-8")
        render(roadmap_path, index_path, output)

        old_packet = output / "packets/01-add-example-behavior.md"
        user_copy = output / "packets/user-copy.md"
        user_copy.write_bytes(old_packet.read_bytes())
        expected_user_bytes = user_copy.read_bytes()
        old_packet.unlink()
        old_packet.symlink_to(user_copy.name)

        updated = copy.deepcopy(self.roadmap)
        new_name = "add-renamed-example-behavior"
        updated["changes"][0]["name"] = new_name
        updated["capabilities"][0]["introduced_by"] = new_name
        updated["enablers"][0]["supports_changes"] = [new_name]
        updated["milestones"][0]["changes"] = [new_name]
        self._refresh_selection(updated)
        roadmap_path.write_text(json.dumps(updated), encoding="utf-8")
        render(roadmap_path, index_path, output)

        self.assertTrue(
            (output / "packets/01-add-renamed-example-behavior.md").is_file()
        )
        self.assertTrue(old_packet.is_symlink())
        self.assertEqual(user_copy.read_bytes(), expected_user_bytes)

    def test_renderer_rejects_stale_paths_below_symlink_parent(self) -> None:
        roadmap_path = self.root / "roadmap.json"
        index_path = self.root / "source-index.json"
        output = self.root / "parent-symlink-render"
        roadmap_path.write_text(json.dumps(self.roadmap), encoding="utf-8")
        index_path.write_text(json.dumps(self.index), encoding="utf-8")
        render(roadmap_path, index_path, output)

        outside_file = self.root / "outside-user-copy.md"
        outside_file.write_text(
            "same digest user-owned content\n", encoding="utf-8"
        )
        legacy_parent = output / "legacy"
        legacy_parent.symlink_to(self.root, target_is_directory=True)
        manifest_path = output / "render-manifest.json"
        previous = json.loads(manifest_path.read_text(encoding="utf-8"))
        previous["generated_files"].append(
            {
                "path": "legacy/outside-user-copy.md",
                "sha256": hashlib.sha256(
                    outside_file.read_bytes()
                ).hexdigest(),
            }
        )
        manifest_path.write_text(json.dumps(previous), encoding="utf-8")

        render(roadmap_path, index_path, output)
        self.assertTrue(legacy_parent.is_symlink())
        self.assertEqual(
            outside_file.read_text(encoding="utf-8"),
            "same digest user-owned content\n",
        )

    def test_renderer_stale_delete_pins_ancestors_during_replacement(self) -> None:
        roadmap_path = self.root / "race-roadmap.json"
        index_path = self.root / "race-index.json"
        output = self.root / "race-render"
        roadmap_path.write_text(json.dumps(self.roadmap), encoding="utf-8")
        index_path.write_text(json.dumps(self.index), encoding="utf-8")
        render(roadmap_path, index_path, output)

        stale = output / "legacy/nested/obsolete.md"
        stale.parent.mkdir(parents=True)
        stale.write_text("owned stale bytes\n", encoding="utf-8")
        outside = self.root / "outside-race"
        outside_stale = outside / "nested/obsolete.md"
        outside_stale.parent.mkdir(parents=True)
        outside_stale.write_bytes(stale.read_bytes())
        manifest_path = output / "render-manifest.json"
        previous = json.loads(manifest_path.read_text(encoding="utf-8"))
        previous["generated_files"].append(
            {
                "path": "legacy/nested/obsolete.md",
                "sha256": hashlib.sha256(stale.read_bytes()).hexdigest(),
            }
        )
        manifest_path.write_text(json.dumps(previous), encoding="utf-8")

        legacy = output / "legacy"
        detached = output / "detached-legacy"
        original_open = os.open
        raced = {"done": False}

        def replace_ancestor_before_descend(
            path, flags, mode=0o777, *, dir_fd=None
        ):
            if path == "nested" and dir_fd is not None and not raced["done"]:
                raced["done"] = True
                legacy.rename(detached)
                legacy.symlink_to(outside, target_is_directory=True)
            return original_open(path, flags, mode, dir_fd=dir_fd)

        with mock.patch(
            "safe_output.os.open",
            side_effect=replace_ancestor_before_descend,
        ):
            render(roadmap_path, index_path, output)

        self.assertTrue(raced["done"])
        self.assertTrue(legacy.is_symlink())
        self.assertFalse((detached / "nested/obsolete.md").exists())
        self.assertEqual(
            outside_stale.read_text(encoding="utf-8"),
            "owned stale bytes\n",
        )

    def test_renderer_rejects_current_leaf_symlink_and_hardlink(self) -> None:
        roadmap_path = self.root / "safe-roadmap.json"
        index_path = self.root / "safe-index.json"
        roadmap_path.write_text(json.dumps(self.roadmap), encoding="utf-8")
        index_path.write_text(json.dumps(self.index), encoding="utf-8")
        for link_kind in ("symlink", "hardlink"):
            with self.subTest(link_kind=link_kind):
                output = self.root / ("current-" + link_kind)
                output.mkdir()
                victim = self.root / ("victim-" + link_kind + ".md")
                victim.write_text("DO NOT MODIFY\n", encoding="utf-8")
                leaf = output / "roadmap.md"
                if link_kind == "symlink":
                    leaf.symlink_to(victim)
                else:
                    os.link(victim, leaf)
                with self.assertRaises((OSError, ValueError)):
                    render(roadmap_path, index_path, output)
                self.assertEqual(
                    victim.read_text(encoding="utf-8"),
                    "DO NOT MODIFY\n",
                )

    def test_renderer_rejects_output_root_and_current_parent_symlink(self) -> None:
        roadmap_path = self.root / "root-roadmap.json"
        index_path = self.root / "root-index.json"
        roadmap_path.write_text(json.dumps(self.roadmap), encoding="utf-8")
        index_path.write_text(json.dumps(self.index), encoding="utf-8")
        victim_directory = self.root / "outside-render-target"
        victim_directory.mkdir()
        marker = victim_directory / "marker.txt"
        marker.write_text("outside\n", encoding="utf-8")

        root_link = self.root / "render-root-link"
        root_link.symlink_to(victim_directory, target_is_directory=True)
        with self.assertRaises((OSError, ValueError)):
            render(roadmap_path, index_path, root_link)
        self.assertEqual(marker.read_text(encoding="utf-8"), "outside\n")

        output = self.root / "parent-link-output"
        output.mkdir()
        (output / "packets").symlink_to(
            victim_directory, target_is_directory=True
        )
        with self.assertRaises((OSError, ValueError)):
            render(roadmap_path, index_path, output)
        self.assertEqual(marker.read_text(encoding="utf-8"), "outside\n")
        self.assertFalse((victim_directory / "01-add-example-behavior.md").exists())

    def test_safe_writer_detects_concurrent_leaf_replacement(self) -> None:
        output = self.root / "concurrent-output"
        output.mkdir()
        leaf = output / "roadmap.md"
        leaf.write_text("old\n", encoding="utf-8")
        victim = self.root / "concurrent-victim.md"
        victim.write_text("DO NOT MODIFY\n", encoding="utf-8")
        original_leaf_stat = SafeOutputTree._leaf_stat
        calls = {"count": 0}

        def replace_on_second_stat(parent_fd, leaf_name):
            calls["count"] += 1
            if calls["count"] == 2:
                leaf.unlink()
                leaf.symlink_to(victim)
            return original_leaf_stat(parent_fd, leaf_name)

        with SafeOutputTree(output) as writer:
            with mock.patch.object(
                SafeOutputTree,
                "_leaf_stat",
                side_effect=replace_on_second_stat,
            ):
                with self.assertRaises(ValueError):
                    writer.write_text("roadmap.md", "new\n")
        self.assertEqual(
            victim.read_text(encoding="utf-8"), "DO NOT MODIFY\n"
        )
        self.assertTrue(leaf.is_symlink())

    def test_stage_gate_requires_complete_milestone_and_direct_root_edge(self) -> None:
        gated = copy.deepcopy(self.roadmap)
        self._add_p1_change(gated)
        self.assertTrue(
            validate_roadmap(gated, self.index, strict=True)["valid"]
        )
        roadmap_path = self.root / "gated-roadmap.json"
        index_path = self.root / "gated-index.json"
        output = self.root / "gated-render"
        roadmap_path.write_text(json.dumps(gated), encoding="utf-8")
        index_path.write_text(json.dumps(self.index), encoding="utf-8")
        manifest = render(roadmap_path, index_path, output)
        self.assertEqual(manifest["stage_gates"][0]["id"], "p0-to-p1")
        packet = (
            output / "packets/02-add-example-observation.md"
        ).read_text(encoding="utf-8")
        self.assertIn("Stage gate inheritance", packet)
        self.assertIn("direct gate", packet)
        self.assertIn("--gate-state <gate-state-dir>/p0-to-p1.json", packet)

        missing_requirement = copy.deepcopy(gated)
        missing_requirement["stage_gates"][0]["requirements"] = []
        report = validate_roadmap(
            missing_requirement, self.index, strict=True
        )
        self.assertIn(
            "stage-gate-requirement-closure",
            {issue["code"] for issue in report["issues"]},
        )

        missing_edge = copy.deepcopy(gated)
        missing_edge["changes"][1]["depends_on"] = []
        report = validate_roadmap(
            missing_edge, self.index, strict=True
        )
        self.assertIn(
            "missing-stage-gate-edge",
            {issue["code"] for issue in report["issues"]},
        )

        self_attested = copy.deepcopy(gated)
        self_attested["stage_gates"][0][
            "required_evidence"
        ] = ["strict-validation"]
        report = validate_roadmap(
            self_attested, self.index, strict=True
        )
        self.assertIn(
            "stage-gate-authoritative-evidence-reserved",
            {issue["code"] for issue in report["issues"]},
        )

    def test_resolver_recomputes_complete_gate_state_and_evidence(self) -> None:
        gated = copy.deepcopy(self.roadmap)
        target = self._add_p1_change(gated)

        missing = resolve(self.root, gated, self.index, target)
        self.assertFalse(missing["ok"])
        self.assertEqual(
            missing["error_type"], "phase_gate_precondition_failure"
        )
        self.assertIn(
            "missing-gate-state",
            {failure["code"] for failure in missing["failures"]},
        )

        complete = self._make_gate_state(gated)
        passed = resolve(
            self.root,
            gated,
            self.index,
            target,
            [complete],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertTrue(passed["ok"], passed)
        passed_markdown = as_markdown(passed)
        self.assertIn("milestone `p0-end-to-end`: **PASS**", passed_markdown)
        self.assertIn("anchor `add-example-behavior`", passed_markdown)
        self.assertIn("1 required changes", passed_markdown)

        no_policy = resolve(
            self.root, gated, self.index, target, [complete]
        )
        self.assertFalse(no_policy["ok"])
        self.assertIn(
            "gate-trust-policy-missing",
            {failure["code"] for failure in no_policy["failures"]},
        )

        stale = copy.deepcopy(complete)
        stale["roadmap_sha256"] = "0" * 64
        stale["gate_state_sha256"] = _gate_state_digest(stale)
        result = resolve(
            self.root,
            gated,
            self.index,
            target,
            [stale],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertIn(
            "gate-state-binding-mismatch",
            {failure["code"] for failure in result["failures"]},
        )

        duplicate = resolve(
            self.root,
            gated,
            self.index,
            target,
            [complete, copy.deepcopy(complete)],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertIn(
            "duplicate-gate-state",
            {failure["code"] for failure in duplicate["failures"]},
        )
        unexpected_state = copy.deepcopy(complete)
        unexpected_state["stage_gate_id"] = "not-applicable"
        unexpected_state["gate_state_sha256"] = _gate_state_digest(
            unexpected_state
        )
        unexpected = resolve(
            self.root,
            gated,
            self.index,
            target,
            [complete, unexpected_state],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertIn(
            "unexpected-gate-state",
            {failure["code"] for failure in unexpected["failures"]},
        )

        incomplete = copy.deepcopy(complete)
        incomplete["outcome_receipts"] = []
        incomplete["gate_state_sha256"] = _gate_state_digest(
            incomplete
        )
        result = resolve(
            self.root,
            gated,
            self.index,
            target,
            [incomplete],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertIn(
            "gate-receipt-closure",
            {failure["code"] for failure in result["failures"]},
        )

        receipt_reference = complete["outcome_receipts"][0]
        receipt_path = self.root / receipt_reference["path"]
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        receipt["checks"][0]["status"] = "FAIL"
        receipt["receipt_sha256"] = _outcome_receipt_digest(receipt)
        failed_receipt_bytes = (
            json.dumps(receipt, ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8")
        receipt_path.write_bytes(failed_receipt_bytes)
        failed_state = copy.deepcopy(complete)
        failed_state["outcome_receipts"][0][
            "sha256"
        ] = hashlib.sha256(failed_receipt_bytes).hexdigest()
        failed_state["gate_state_sha256"] = _gate_state_digest(
            failed_state
        )
        result = resolve(
            self.root,
            gated,
            self.index,
            target,
            [failed_state],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertIn(
            "gate-receipt-check-failed",
            {failure["code"] for failure in result["failures"]},
        )

        complete = self._make_gate_state(gated)
        receipt_path = (
            self.root / complete["outcome_receipts"][0]["path"]
        )
        receipt_path.write_bytes(
            b'{"ok":false}\n'
        )
        result = resolve(
            self.root,
            gated,
            self.index,
            target,
            [complete],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertIn(
            "gate-receipt-byte-drift",
            {failure["code"] for failure in result["failures"]},
        )

        sha256_revision = self._make_gate_state(
            gated, revision="b" * 64
        )
        result = resolve(
            self.root,
            gated,
            self.index,
            target,
            [sha256_revision],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertTrue(result["ok"], result)

    def test_gate_archive_sync_uses_cumulative_last_touch_state(self) -> None:
        gated = copy.deepcopy(self.roadmap)
        target, overlay = self._add_required_modified_predecessor(
            gated
        )
        capability = "example-behavior"
        version_two = self._seed_requirement_raw(
            gated, overlay, capability
        )
        main_specs = {
            capability: self._main_spec_content(
                gated, capability, version_two
            )
        }
        complete = self._make_gate_state(
            gated, main_spec_overrides=main_specs
        )
        result = resolve(
            self.root,
            gated,
            self.index,
            target,
            [complete],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertTrue(result["ok"], result)

        main_path = (
            self.root
            / "openspec"
            / "specs"
            / capability
            / "spec.md"
        )
        version_one = self._seed_requirement_raw(
            gated, "add-example-behavior", capability
        )
        main_path.write_text(
            self._main_spec_content(
                gated, capability, version_one
            ),
            encoding="utf-8",
        )
        stale = resolve(
            self.root,
            gated,
            self.index,
            target,
            [complete],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertIn(
            "cumulative-archive-requirement-drift",
            {failure["code"] for failure in stale["failures"]},
            stale,
        )

        main_path.write_text(
            self._main_spec_content(
                gated,
                capability,
                version_two.replace(
                    "authorized clients", "manually drifted clients"
                ),
            ),
            encoding="utf-8",
        )
        drifted = resolve(
            self.root,
            gated,
            self.index,
            target,
            [complete],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertIn(
            "cumulative-archive-requirement-drift",
            {failure["code"] for failure in drifted["failures"]},
            drifted,
        )

        main_path.write_text(main_specs[capability], encoding="utf-8")
        missing_archive = (
            self.root
            / "openspec"
            / "changes"
            / "archive"
            / "2026-07-27-{}".format(overlay)
        )
        shutil.rmtree(missing_archive)
        missing = resolve(
            self.root,
            gated,
            self.index,
            target,
            [complete],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertIn(
            "archive-directory-closure",
            {failure["code"] for failure in missing["failures"]},
            missing,
        )

    def test_gate_removed_overlay_retains_untouched_main_spec(self) -> None:
        gated = copy.deepcopy(self.roadmap)
        target, _ = self._add_required_removed_predecessor(gated)
        retained = self._seed_requirement_raw(
            gated,
            "add-example-behavior",
            "example-behavior",
            "Retain the unaffected example",
        )
        main_specs = {
            "example-behavior": self._main_spec_content(
                gated, "example-behavior", retained
            )
        }
        complete = self._make_gate_state(
            gated, main_spec_overrides=main_specs
        )
        passed = resolve(
            self.root,
            gated,
            self.index,
            target,
            [complete],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertTrue(passed["ok"], passed)

        (
            self.root
            / "openspec"
            / "specs"
            / "example-behavior"
            / "spec.md"
        ).unlink()
        missing_main = resolve(
            self.root,
            gated,
            self.index,
            target,
            [complete],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertIn(
            "synced-main-spec-unreadable",
            {
                failure["code"]
                for failure in missing_main["failures"]
            },
            missing_main,
        )

    def test_gate_first_brownfield_removal_closes_untouched_baseline(
        self,
    ) -> None:
        gated = copy.deepcopy(self.roadmap)
        target = self._add_p1_change(gated)
        capability = gated["capabilities"][0]
        capability["lifecycle"] = "existing"
        capability["introduced_by"] = None
        base = next(
            change
            for change in gated["changes"]
            if change["name"] == "add-example-behavior"
        )
        impact = base["capability_impacts"][0]
        impact["capability_effect"] = "evolve"
        impact["expected_base"]["state"] = "present"
        impact["requirement_ops"] = [
            {
                "op": "REMOVED",
                "requirement": "Expose the example",
                "reason": "The legacy example behavior is superseded.",
                "migration": "Clients use the retained baseline behavior.",
            }
        ]
        base["artifact_brief"]["specs"][0][
            "requirement_seeds"
        ] = []
        removed_raw = (
            "### Requirement: Expose the example\n\n"
            "The system SHALL preserve the existing baseline.\n\n"
            "#### Scenario: Existing baseline\n\n"
            "- **WHEN** the baseline is exercised\n"
            "- **THEN** it remains valid\n"
        )
        retained_raw = (
            "### Requirement: Retained baseline\n\n"
            "The system SHALL retain an unaffected baseline requirement.\n\n"
            "#### Scenario: Retain unaffected behavior\n\n"
            "- **WHEN** the removed behavior is archived\n"
            "- **THEN** the unaffected behavior remains\n"
        )
        self._set_main_spec_snapshot(
            gated,
            "example-behavior",
            self._main_spec_content(
                gated,
                "example-behavior",
                removed_raw + "\n" + retained_raw,
            ),
        )
        self._refresh_selection(gated)
        final_main = self._main_spec_content(
            gated, "example-behavior", retained_raw
        )
        complete = self._make_gate_state(
            gated,
            main_spec_overrides={
                "example-behavior": final_main,
            },
        )
        passed = resolve(
            self.root,
            gated,
            self.index,
            target,
            [complete],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertTrue(passed["ok"], passed)

        drifted_main = final_main.replace(
            "unaffected baseline requirement",
            "silently drifted baseline requirement",
        )
        main_path = (
            self.root
            / "openspec"
            / "specs"
            / "example-behavior"
            / "spec.md"
        )
        main_path.write_text(drifted_main, encoding="utf-8")
        drifted = resolve(
            self.root,
            gated,
            self.index,
            target,
            [complete],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertIn(
            "cumulative-archive-untouched-requirement-drift",
            {failure["code"] for failure in drifted["failures"]},
            drifted,
        )

        replacement_raw = retained_raw.replace(
            "Retained baseline", "Unplanned replacement"
        )
        main_path.write_text(
            self._main_spec_content(
                gated, "example-behavior", replacement_raw
            ),
            encoding="utf-8",
        )
        replaced = resolve(
            self.root,
            gated,
            self.index,
            target,
            [complete],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        replaced_codes = {
            failure["code"] for failure in replaced["failures"]
        }
        self.assertIn(
            "cumulative-archive-untouched-requirement-drift",
            replaced_codes,
            replaced,
        )
        self.assertIn(
            "cumulative-archive-unexpected-requirement",
            replaced_codes,
            replaced,
        )

    def test_cumulative_rename_branches_close_exactly(self) -> None:
        capability = "rename-probe"
        old_name = "Legacy behavior"
        new_name = "Renamed behavior"
        keep_name = "Untouched behavior"
        purpose = (
            "Preserve a substantive capability purpose while cumulative "
            "rename semantics are verified."
        )

        def requirement(name, behavior):
            return (
                "### Requirement: {}\n\n{}\n\n"
                "#### Scenario: Behavior succeeds\n\n"
                "- **WHEN** the behavior is requested\n"
                "- **THEN** it succeeds\n".format(name, behavior)
            )

        def parsed(delta):
            result = parse_delta_spec(delta)
            self.assertFalse(result["errors"], result)
            return {capability: result}

        def change(name, operations):
            return {
                "name": name,
                "capability_impacts": [
                    {
                        "capability": capability,
                        "requirement_ops": operations,
                    }
                ],
            }

        def main_content(raw):
            return (
                "# rename-probe Specification\n\n"
                "## Purpose\n\n{}\n\n"
                "## Requirements\n\n{}".format(purpose, raw)
            )

        def write_main(raw):
            path = (
                self.root
                / "openspec"
                / "specs"
                / capability
                / "spec.md"
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(main_content(raw), encoding="utf-8")
            return path

        def roadmap(lifecycle):
            return {
                "capabilities": [
                    {
                        "id": capability,
                        "lifecycle": lifecycle,
                        "purpose": purpose,
                    }
                ],
                "main_specs_baseline": {
                    "spec_root": "openspec/specs",
                    "snapshots": [],
                },
            }

        version_one_old = requirement(
            old_name,
            "The system SHALL preserve the version-one behavior.",
        )
        version_one_new = requirement(
            new_name,
            "The system SHALL preserve the version-one behavior.",
        )
        version_two_new = requirement(
            new_name,
            "The system SHALL preserve the exact version-two behavior.",
        )
        untouched = requirement(
            keep_name,
            "The system SHALL preserve this untouched baseline exactly.",
        )
        added = change(
            "add-legacy",
            [{"op": "ADDED", "requirement": old_name}],
        )
        renamed = change(
            "rename-legacy",
            [
                {
                    "op": "RENAMED",
                    "from": old_name,
                    "to": new_name,
                }
            ],
        )
        added_delta = parsed(
            "## ADDED Requirements\n\n{}".format(version_one_old)
        )
        renamed_delta = parsed(
            "## RENAMED Requirements\n\n"
            "- FROM: `### Requirement: {}`\n"
            "- TO: `### Requirement: {}`\n".format(
                old_name, new_name
            )
        )

        main_path = write_main(version_one_new)
        greenfield = roadmap("new")
        known = _verify_cumulative_archived_sync(
            self.root,
            greenfield,
            [(added, added_delta), (renamed, renamed_delta)],
        )
        self.assertEqual(known, [])
        envelope_variants = [
            (
                main_content(version_one_new).replace(
                    "# rename-probe Specification",
                    "# Arbitrary Specification",
                ),
                "cumulative-main-spec-title-drift",
            ),
            (
                main_content(version_one_new).replace(
                    purpose,
                    "A different substantive purpose is not authorized.",
                ),
                "cumulative-main-spec-purpose-drift",
            ),
            (
                main_content(version_one_new)
                + "\n## Undeclared Contract\n\n"
                "This normative section was never authorized.\n",
                "cumulative-main-spec-section-order-drift",
            ),
            (
                main_content(version_one_new).replace(
                    "## Requirements\n\n",
                    (
                        "## Requirements\n\n"
                        "This unmodeled normative prelude MUST remain "
                        "visible.\n\n"
                    ),
                ),
                "cumulative-main-spec-requirements-prefix-drift",
            ),
        ]
        for content, expected_code in envelope_variants:
            with self.subTest(envelope=expected_code):
                main_path.write_text(content, encoding="utf-8")
                envelope_failures = (
                    _verify_cumulative_archived_sync(
                        self.root,
                        greenfield,
                        [
                            (added, added_delta),
                            (renamed, renamed_delta),
                        ],
                    )
                )
                self.assertIn(
                    expected_code,
                    {
                        failure["code"]
                        for failure in envelope_failures
                    },
                    envelope_failures,
                )
        write_main(version_one_new)
        main_path.write_text(
            main_path.read_text(encoding="utf-8").replace(
                "version-one behavior", "drifted behavior"
            ),
            encoding="utf-8",
        )
        known_drift = _verify_cumulative_archived_sync(
            self.root,
            greenfield,
            [(added, added_delta), (renamed, renamed_delta)],
        )
        self.assertIn(
            "cumulative-archive-requirement-drift",
            {failure["code"] for failure in known_drift},
            known_drift,
        )

        write_main(version_one_new + "\n" + untouched)
        unexpected = _verify_cumulative_archived_sync(
            self.root,
            greenfield,
            [(added, added_delta), (renamed, renamed_delta)],
        )
        self.assertIn(
            "cumulative-archive-unexpected-requirement",
            {failure["code"] for failure in unexpected},
            unexpected,
        )

        unbound_brownfield = roadmap("existing")
        write_main(version_one_new)
        unknown = _verify_cumulative_archived_sync(
            self.root,
            unbound_brownfield,
            [(renamed, renamed_delta)],
        )
        self.assertIn(
            "cumulative-archive-baseline-unbound",
            {failure["code"] for failure in unknown},
            unknown,
        )

        brownfield = roadmap("existing")
        self._set_main_spec_snapshot(
            brownfield,
            capability,
            main_content(version_one_old + "\n" + untouched),
        )
        write_main(untouched + "\n" + version_one_new)
        pure_rename = _verify_cumulative_archived_sync(
            self.root,
            brownfield,
            [(renamed, renamed_delta)],
        )
        self.assertEqual(pure_rename, [])
        main_path.write_text(
            main_path.read_text(encoding="utf-8").replace(
                purpose,
                "A different brownfield purpose is unauthorized.",
            ),
            encoding="utf-8",
        )
        brownfield_purpose_drift = (
            _verify_cumulative_archived_sync(
                self.root,
                brownfield,
                [(renamed, renamed_delta)],
            )
        )
        self.assertIn(
            "cumulative-main-spec-purpose-drift",
            {
                failure["code"]
                for failure in brownfield_purpose_drift
            },
            brownfield_purpose_drift,
        )

        write_main(untouched + "\n" + version_one_new.replace(
            "version-one behavior", "drifted behavior"
        ))
        renamed_body_drift = _verify_cumulative_archived_sync(
            self.root,
            brownfield,
            [(renamed, renamed_delta)],
        )
        self.assertIn(
            "cumulative-archive-requirement-drift",
            {failure["code"] for failure in renamed_body_drift},
            renamed_body_drift,
        )

        write_main(version_one_new)
        untouched_missing = _verify_cumulative_archived_sync(
            self.root,
            brownfield,
            [(renamed, renamed_delta)],
        )
        self.assertIn(
            "cumulative-archive-untouched-requirement-drift",
            {failure["code"] for failure in untouched_missing},
            untouched_missing,
        )

        write_main(version_one_new + "\n" + untouched)
        wrong_order = _verify_cumulative_archived_sync(
            self.root,
            brownfield,
            [(renamed, renamed_delta)],
        )
        self.assertIn(
            "cumulative-archive-requirement-order-mismatch",
            {failure["code"] for failure in wrong_order},
            wrong_order,
        )

        rename_modified = change(
            "rename-and-modify",
            [
                {
                    "op": "RENAMED",
                    "from": old_name,
                    "to": new_name,
                },
                {"op": "MODIFIED", "requirement": new_name},
            ],
        )
        rename_modified_delta = parsed(
            "## MODIFIED Requirements\n\n{}"
            "\n## RENAMED Requirements\n\n"
            "- FROM: `### Requirement: {}`\n"
            "- TO: `### Requirement: {}`\n".format(
                version_two_new, old_name, new_name
            )
        )
        write_main(version_two_new)
        converged = _verify_cumulative_archived_sync(
            self.root,
            greenfield,
            [
                (added, added_delta),
                (rename_modified, rename_modified_delta),
            ],
        )
        self.assertEqual(converged, [])
        write_main(version_one_new)
        not_converged = _verify_cumulative_archived_sync(
            self.root,
            greenfield,
            [
                (added, added_delta),
                (rename_modified, rename_modified_delta),
            ],
        )
        self.assertIn(
            "cumulative-archive-requirement-drift",
            {failure["code"] for failure in not_converged},
            not_converged,
        )

    def test_gate_includes_independent_archived_overlay_after_target_order(
        self,
    ) -> None:
        gated = copy.deepcopy(self.roadmap)
        target, anchor, overlay = (
            self._add_independent_high_order_overlay(gated)
        )
        self.assertGreater(
            next(
                item["order"]
                for item in gated["changes"]
                if item["name"] == overlay
            ),
            next(
                item["order"]
                for item in gated["changes"]
                if item["name"] == target
            ),
        )
        example_raw = self._seed_requirement_raw(
            gated, overlay, "example-behavior"
        )
        anchor_raw = self._seed_requirement_raw(
            gated, anchor, "gate-anchor"
        )
        complete = self._make_gate_state(
            gated,
            archive_changes=[
                "add-example-behavior",
                anchor,
                overlay,
            ],
            main_spec_overrides={
                "example-behavior": self._main_spec_content(
                    gated, "example-behavior", example_raw
                ),
                "gate-anchor": self._main_spec_content(
                    gated, "gate-anchor", anchor_raw
                ),
            },
        )
        result = resolve(
            self.root,
            gated,
            self.index,
            target,
            [complete],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertTrue(result["ok"], result)
        receipt = json.loads(
            (
                self.root
                / complete["outcome_receipts"][0]["path"]
            ).read_text(encoding="utf-8")
        )
        self.assertEqual(
            receipt["archive_set_sha256"],
            complete["archive_set_sha256"],
        )

        shutil.rmtree(
            self.root
            / "openspec"
            / "changes"
            / "archive"
            / "2026-07-27-add-example-behavior"
        )
        unmet = resolve(
            self.root,
            gated,
            self.index,
            target,
            [complete],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertIn(
            "archived-overlay-dependency-unmet",
            {failure["code"] for failure in unmet["failures"]},
            unmet,
        )

    def test_gate_rejects_already_archived_propose_target(self) -> None:
        gated = copy.deepcopy(self.roadmap)
        target = self._add_p1_change(gated)
        complete = self._make_gate_state(gated)
        (
            self.root
            / "openspec"
            / "changes"
            / "archive"
            / "2026-07-27-{}".format(target)
        ).mkdir(parents=True)
        result = resolve(
            self.root,
            gated,
            self.index,
            target,
            [complete],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertIn(
            "target-change-already-archived",
            {failure["code"] for failure in result["failures"]},
            result,
        )

    def test_first_stage_ordinary_propose_rejects_archived_target(
        self,
    ) -> None:
        target = "add-example-behavior"
        (
            self.root
            / "openspec"
            / "changes"
            / "archive"
            / "2026-07-27-{}".format(target)
        ).mkdir(parents=True)
        ordinary = resolve(
            self.root, self.roadmap, self.index, target
        )
        self.assertFalse(ordinary["ok"], ordinary)
        self.assertEqual(
            ordinary["error_type"],
            "target_state_precondition_failure",
        )
        self.assertIn(
            "target-change-already-archived",
            {failure["code"] for failure in ordinary["failures"]},
            ordinary,
        )

        bootstrap = resolve(
            self.root,
            self.roadmap,
            self.index,
            target,
            bootstrap_forward_test=True,
        )
        self.assertTrue(bootstrap["ok"], bootstrap)
        self.assertEqual(
            bootstrap["kind"], "forward-test-bootstrap-workspace"
        )

    def test_gate_revision_is_bound_across_receipt_evidence_and_verifier(
        self,
    ) -> None:
        gated = copy.deepcopy(self.roadmap)
        target = self._add_p1_change(gated)

        evidence_drift = self._make_gate_state(gated)
        evidence_drift = self._rewrite_first_gate_evidence(
            evidence_drift,
            mutate_evidence=lambda evidence: evidence.__setitem__(
                "commit", "b" * 40
            ),
        )
        result = resolve(
            self.root,
            gated,
            self.index,
            target,
            [evidence_drift],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertTrue(
            any(
                failure["code"] == "gate-receipt-check-failed"
                and "receipt revision" in failure["message"]
                for failure in result["failures"]
            ),
            result,
        )

        receipt_drift = self._make_gate_state(gated)
        receipt_drift = self._rewrite_first_gate_evidence(
            receipt_drift,
            mutate_check=lambda check: check.__setitem__(
                "commit", "c" * 64
            ),
        )
        result = resolve(
            self.root,
            gated,
            self.index,
            target,
            [receipt_drift],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertIn(
            "gate-receipt-check-failed",
            {failure["code"] for failure in result["failures"]},
            result,
        )

        verifier_drift = self._make_gate_state(gated)
        policy = json.loads(
            self.gate_trust_policy_path.read_text(encoding="utf-8")
        )
        verifier_path = Path(policy["verifiers"][0]["executable"])
        verifier_text = verifier_path.read_text(encoding="utf-8")
        verifier_path.write_text(
            verifier_text.replace(
                '"revision": args.revision,',
                '"revision": "0" * 40,',
            ),
            encoding="utf-8",
        )
        policy["verifiers"][0][
            "executable_sha256"
        ] = hashlib.sha256(verifier_path.read_bytes()).hexdigest()
        self.gate_trust_policy_path.write_text(
            json.dumps(policy, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        result = resolve(
            self.root,
            gated,
            self.index,
            target,
            [verifier_drift],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertTrue(
            any(
                failure["code"] == "gate-receipt-check-failed"
                and "revision" in failure["message"]
                for failure in result["failures"]
            ),
            result,
        )

    def test_gate_synced_main_rejects_long_placeholder_purpose(self) -> None:
        gated = copy.deepcopy(self.roadmap)
        target = self._add_p1_change(gated)
        for marker in ("FIXME", "TODO", "XXX"):
            with self.subTest(marker=marker):
                complete = self._make_gate_state(gated)
                main = (
                    self.root
                    / "openspec"
                    / "specs"
                    / "example-behavior"
                    / "spec.md"
                )
                content = main.read_text(encoding="utf-8")
                main.write_text(
                    content.replace(
                        gated["capabilities"][0]["purpose"],
                        "{}: replace this placeholder Purpose with a "
                        "source-backed capability description before "
                        "proposing production artifacts.".format(marker),
                    ),
                    encoding="utf-8",
                )
                result = resolve(
                    self.root,
                    gated,
                    self.index,
                    target,
                    [complete],
                    gate_trust_policy_path=self.gate_trust_policy_path,
                )
                self.assertIn(
                    "synced-main-spec-placeholder-purpose",
                    {
                        failure["code"]
                        for failure in result["failures"]
                    },
                    result,
                )

    def test_gate_invalid_utf8_returns_structured_archive_and_main_failures(
        self,
    ) -> None:
        gated = copy.deepcopy(self.roadmap)
        target = self._add_p1_change(gated)
        complete = self._make_gate_state(gated)
        delta_path = (
            self.root
            / "openspec"
            / "changes"
            / "archive"
            / "2026-07-27-add-example-behavior"
            / "specs"
            / "example-behavior"
            / "spec.md"
        )
        delta_path.write_bytes(b"\xff\xfe")
        invalid_delta = resolve(
            self.root,
            gated,
            self.index,
            target,
            [complete],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        delta_failure = next(
            failure
            for failure in invalid_delta["failures"]
            if failure["code"] == "archived-delta-invalid-utf8"
        )
        self.assertEqual(
            {
                key: delta_failure[key]
                for key in ("change", "capability", "path")
            },
            {
                "change": "add-example-behavior",
                "capability": "example-behavior",
                "path": (
                    "openspec/changes/archive/"
                    "2026-07-27-add-example-behavior/specs/"
                    "example-behavior/spec.md"
                ),
            },
        )

        complete = self._make_gate_state(gated)
        main_path = (
            self.root
            / "openspec"
            / "specs"
            / "example-behavior"
            / "spec.md"
        )
        main_path.write_bytes(b"\xff\xfe")
        invalid_main = resolve(
            self.root,
            gated,
            self.index,
            target,
            [complete],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        main_failure = next(
            failure
            for failure in invalid_main["failures"]
            if failure["code"] == "synced-main-spec-invalid-utf8"
        )
        self.assertEqual(
            {
                key: main_failure[key]
                for key in ("change", "capability", "path")
            },
            {
                "change": "add-example-behavior",
                "capability": "example-behavior",
                "path": "openspec/specs/example-behavior/spec.md",
            },
        )

    def test_gate_verifier_and_archive_bindings_fail_closed(self) -> None:
        gated = copy.deepcopy(self.roadmap)
        target = self._add_p1_change(gated)

        malformed = self._make_gate_state(gated)
        malformed = self._rewrite_first_gate_receipt(
            malformed,
            lambda receipt: receipt["checks"].__setitem__(
                0, {"id": "end-to-end-outcome"}
            ),
        )
        result = resolve(
            self.root,
            gated,
            self.index,
            target,
            [malformed],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertFalse(result["ok"])
        self.assertIn(
            "gate-receipt-check-failed",
            {failure["code"] for failure in result["failures"]},
        )
        self.assertTrue(
            any(
                "fields are invalid" in failure["message"]
                for failure in result["failures"]
                if failure["code"] == "gate-receipt-check-failed"
            ),
            result,
        )

        drifted = self._make_gate_state(gated)
        receipt_reference = drifted["outcome_receipts"][0]
        receipt = json.loads(
            (self.root / receipt_reference["path"]).read_text(
                encoding="utf-8"
            )
        )
        evidence_path = self.root / receipt["checks"][0]["evidence_path"]
        evidence_path.write_bytes(
            evidence_path.read_bytes() + b"\n"
        )
        result = resolve(
            self.root,
            gated,
            self.index,
            target,
            [drifted],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertIn(
            "gate-receipt-check-failed",
            {failure["code"] for failure in result["failures"]},
        )
        self.assertTrue(
            any(
                "evidence artifact digest differs" in failure["message"]
                for failure in result["failures"]
                if failure["code"] == "gate-receipt-check-failed"
            ),
            result,
        )

        producer_tamper = self._make_gate_state(gated)
        producer_tamper = self._rewrite_first_gate_receipt(
            producer_tamper,
            lambda receipt: receipt["checks"][0].__setitem__(
                "producer", "self-authored-prose"
            ),
        )
        result = resolve(
            self.root,
            gated,
            self.index,
            target,
            [producer_tamper],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertIn(
            "gate-receipt-check-failed",
            {failure["code"] for failure in result["failures"]},
        )

        archive_tamper = self._make_gate_state(gated)
        archive_path = (
            self.root
            / "openspec/changes/archive/"
            "2026-07-27-add-example-behavior/proposal.md"
        )
        archive_path.write_bytes(archive_path.read_bytes() + b"\n")
        result = resolve(
            self.root,
            gated,
            self.index,
            target,
            [archive_tamper],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertIn(
            "gate-archive-set-binding-mismatch",
            {failure["code"] for failure in result["failures"]},
        )

        verifier_tamper = self._make_gate_state(gated)
        policy = json.loads(
            self.gate_trust_policy_path.read_text(encoding="utf-8")
        )
        verifier_path = Path(policy["verifiers"][0]["executable"])
        verifier_path.write_bytes(verifier_path.read_bytes() + b"\n")
        result = resolve(
            self.root,
            gated,
            self.index,
            target,
            [verifier_tamper],
            gate_trust_policy_path=self.gate_trust_policy_path,
        )
        self.assertIn(
            "gate-receipt-check-failed",
            {failure["code"] for failure in result["failures"]},
        )
        self.assertTrue(
            any(
                "verifier executable digest differs" in failure["message"]
                for failure in result["failures"]
                if failure["code"] == "gate-receipt-check-failed"
            ),
            result,
        )

        inside_project = self._make_gate_state(gated)
        project_policy = self.root / "project-authored-policy.json"
        project_policy.write_bytes(
            self.gate_trust_policy_path.read_bytes()
        )
        result = resolve(
            self.root,
            gated,
            self.index,
            target,
            [inside_project],
            gate_trust_policy_path=project_policy,
        )
        self.assertFalse(result["ok"], result)
        self.assertIn(
            "gate-trust-policy-inside-project",
            {failure["code"] for failure in result["failures"]},
        )

        outside_alias_state = self._make_gate_state(gated)
        outside_alias = self.trust_root / "alias-to-project-policy.json"
        outside_alias.symlink_to(project_policy)
        result = resolve(
            self.root,
            gated,
            self.index,
            target,
            [outside_alias_state],
            gate_trust_policy_path=outside_alias,
        )
        self.assertIn(
            "gate-trust-policy-inside-project",
            {failure["code"] for failure in result["failures"]},
        )

        inside_symlink_state = self._make_gate_state(gated)
        inside_symlink = self.root / "symlink-to-external-policy.json"
        inside_symlink.symlink_to(self.gate_trust_policy_path)
        result = resolve(
            self.root,
            gated,
            self.index,
            target,
            [inside_symlink_state],
            gate_trust_policy_path=inside_symlink,
        )
        self.assertIn(
            "gate-trust-policy-unreadable",
            {failure["code"] for failure in result["failures"]},
        )

        relative_policy_state = self._make_gate_state(gated)
        relative_policy = Path(
            os.path.relpath(self.gate_trust_policy_path, self.root)
        )
        result = resolve(
            self.root,
            gated,
            self.index,
            target,
            [relative_policy_state],
            gate_trust_policy_path=relative_policy,
        )
        self.assertIn(
            "gate-trust-policy-not-absolute",
            {failure["code"] for failure in result["failures"]},
        )

    def test_strict_spec_failure_marks_each_gate_snapshot_failed(self) -> None:
        gated = copy.deepcopy(self.roadmap)
        target = self._add_p1_change(gated)
        state = self._make_gate_state(gated)
        failed_strict = {
            "report": {
                "summary": {"totals": {"items": 1, "failed": 1}}
            }
        }
        with mock.patch.object(
            resolve_packet_module,
            "run_openspec_json",
            return_value=failed_strict,
        ):
            result = resolve(
                self.root,
                gated,
                self.index,
                target,
                [state],
                gate_trust_policy_path=self.gate_trust_policy_path,
            )
        self.assertFalse(result["ok"])
        self.assertIn(
            "authoritative-spec-validation-failed",
            {failure["code"] for failure in result["failures"]},
        )
        self.assertEqual(
            result["phase_gate_snapshot"][0]["status"], "FAIL"
        )

    def test_resolver_calls_only_authoritative_gate_resolution(self) -> None:
        gated = copy.deepcopy(self.roadmap)
        target = self._add_p1_change(gated)
        state = self._make_gate_state(gated)
        authoritative = (
            resolve_packet_module._resolve_authoritative_phase_gates
        )
        with mock.patch.object(
            resolve_packet_module,
            "_resolve_authoritative_phase_gates",
            wraps=authoritative,
        ) as trusted:
            result = resolve(
                self.root,
                gated,
                self.index,
                target,
                [state],
                gate_trust_policy_path=self.gate_trust_policy_path,
            )
        self.assertTrue(result["ok"], result)
        self.assertEqual(
            trusted.call_count,
            2,
            "authoritative phase authority is resolved initially and at the terminal fence",
        )
        self.assertFalse(
            hasattr(resolve_packet_module, "_resolve_phase_gates")
        )
        with self.assertRaises(RuntimeError):
            resolve_packet_module._disabled_legacy_phase_gates(
                self.root, gated, gated["changes"][1], [state]
            )

    def test_forward_bootstrap_is_limited_strict_and_source_fresh(self) -> None:
        bootstrapping = copy.deepcopy(self.roadmap)
        bootstrapping["selection_evidence"] = {}
        result = resolve(
            self.root,
            bootstrapping,
            self.index,
            "add-example-behavior",
            bootstrap_forward_test=True,
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(
            result["kind"], "forward-test-bootstrap-workspace"
        )
        self.assertEqual(result["mode"], "forward-test-bootstrap")
        self.assertIs(result["propose_eligible"], False)
        for forbidden in (
            "artifacts",
            "artifact_order",
            "operation_handoffs",
            "refinement_contracts",
            "forward_test_bootstrap",
        ):
            self.assertNotIn(forbidden, result)
        self.assertEqual(
            result["evidence_materialization"]["expansion_binding"],
            revised_expansion_binding(
                bootstrapping, bootstrapping["changes"][0]
            ),
        )
        self.assertEqual(
            result["evidence_materialization"][
                "fixed_replay_commands"
            ],
            [
                "openspec validate --specs --strict --json",
                (
                    "openspec validate add-example-behavior "
                    "--strict --json"
                ),
                "openspec archive add-example-behavior -y --json",
                "openspec validate --specs --strict --json",
            ],
        )
        bootstrap_markdown = as_markdown(result)
        self.assertIn("Mode: `forward-test-bootstrap`", bootstrap_markdown)
        self.assertIn("Do not invoke propose from bootstrap mode", bootstrap_markdown)
        self.assertNotIn("## 1. Proposal directives", bootstrap_markdown)
        self.assertNotIn("## 2. Specs", bootstrap_markdown)

        implemented_bootstrap = copy.deepcopy(self.roadmap)
        implemented_target = self._add_p1_change(
            implemented_bootstrap
        )
        implemented_change = next(
            item
            for item in implemented_bootstrap["changes"]
            if item["name"] == implemented_target
        )
        implemented_bootstrap["changes"][0][
            "forward_test_roles"
        ] = ["root", "high-risk"]
        implemented_change["forward_test_roles"] = ["middle"]
        implemented_change["stage"] = "p0"
        implemented_change["depends_on"] = [
            {
                "change": "add-example-behavior",
                "type": "delivery",
                "gate": "implemented",
                "rationale": (
                    "The observation consumes the implemented behavior."
                ),
            }
        ]
        implemented_bootstrap["stage_gates"] = []
        implemented_bootstrap["milestones"] = [
            implemented_bootstrap["milestones"][0]
        ]
        implemented_bootstrap["milestones"][0]["changes"].append(
            implemented_target
        )
        implemented_bootstrap["selection_evidence"] = {}
        blocked = resolve(
            self.root,
            implemented_bootstrap,
            self.index,
            implemented_target,
            bootstrap_forward_test=True,
        )
        self.assertTrue(blocked["ok"], blocked)
        self.assertIs(blocked["propose_eligible"], False)
        self.assertIs(blocked["apply_eligible"], False)
        self.assertEqual(len(blocked["apply_preconditions"]), 1)
        blocker = blocked["apply_preconditions"][0]
        self.assertEqual(
            (
                blocker["change"],
                blocker["type"],
                blocker["gate"],
                blocker["scope"],
                blocker["status"],
            ),
            (
                "add-example-behavior",
                "delivery",
                "implemented",
                "apply-time",
                "UNVERIFIED",
            ),
        )
        self.assertEqual(
            blocked["evidence_materialization"]["source_inputs"][
                "acceptance_evidence"
            ]["apply_preconditions"],
            blocked["apply_preconditions"],
        )
        blocked_markdown = as_markdown(blocked)
        self.assertIn("## Apply-time preconditions", blocked_markdown)
        self.assertIn("**UNVERIFIED**", blocked_markdown)
        self.assertIn(
            "fixed replay does not prove any `implemented` dependency",
            blocked_markdown,
        )

        ordinary_valid = resolve(
            self.root,
            self.roadmap,
            self.index,
            "add-example-behavior",
        )
        self.assertTrue(ordinary_valid["ok"], ordinary_valid)
        self.assertEqual(
            ordinary_valid["kind"], "resolved-change-packet"
        )
        self.assertIs(ordinary_valid["propose_eligible"], True)
        self.assertEqual(ordinary_valid["mode"], "propose")

        ordinary = resolve(
            self.root,
            bootstrapping,
            self.index,
            "add-example-behavior",
        )
        self.assertFalse(ordinary["ok"])
        self.assertEqual(
            ordinary["error_type"], "roadmap_validation_failure"
        )
        self.assertIn("issues", ordinary["validation"])

        non_target = copy.deepcopy(self.roadmap)
        target = self._add_p1_change(non_target)
        result = resolve(
            self.root,
            non_target,
            self.index,
            target,
            bootstrap_forward_test=True,
        )
        self.assertFalse(result["ok"])
        self.assertIn(
            "forward-bootstrap-non-target",
            {
                issue["code"]
                for issue in result["validation"]["issues"]
            },
        )

        warning = copy.deepcopy(bootstrapping)
        warning["lens"] = "unknown-bootstrap-lens"
        result = resolve(
            self.root,
            warning,
            self.index,
            "add-example-behavior",
            bootstrap_forward_test=True,
        )
        self.assertFalse(result["ok"])
        self.assertIn(
            "unknown-lens",
            {
                issue["code"]
                for issue in result["validation"]["issues"]
            },
        )

        invalid_seed = copy.deepcopy(bootstrapping)
        invalid_seed["changes"][0]["artifact_brief"]["specs"][0][
            "requirement_seeds"
        ][0]["behavior"] = "Informative only."
        result = resolve(
            self.root,
            invalid_seed,
            self.index,
            "add-example-behavior",
            bootstrap_forward_test=True,
        )
        self.assertFalse(result["ok"])
        self.assertIn(
            "non-normative-requirement-seed",
            {
                issue["code"]
                for issue in result["validation"]["issues"]
            },
        )

        self.source.write_text(
            self.source.read_text(encoding="utf-8") + "\nDrift.\n",
            encoding="utf-8",
        )
        result = resolve(
            self.root,
            bootstrapping,
            self.index,
            "add-example-behavior",
            bootstrap_forward_test=True,
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_type"], "freshness_failure")

    def test_legacy_raw_outline_bytes_tamper_fails_closed(self) -> None:
        legacy = copy.deepcopy(self.roadmap)
        self._convert_selection_to_legacy(legacy)
        self.assertTrue(
            validate_roadmap(legacy, self.index, strict=True)["valid"]
        )
        record = legacy["selection_evidence"][
            "preserved_legacy_outlines"
        ][0]
        raw = base64.b64decode(record["bytes_base64"])
        record["bytes_base64"] = base64.b64encode(
            raw + b" "
        ).decode("ascii")
        report = validate_roadmap(legacy, self.index, strict=True)
        self.assertIn(
            "preserved-legacy-outline-byte-digest",
            {issue["code"] for issue in report["issues"]},
        )

    def test_legacy_dependency_delta_missing_forged_or_tampered_fails(self) -> None:
        legacy = copy.deepcopy(self.roadmap)
        self._add_p1_change(legacy)
        self._convert_selection_to_legacy(legacy)
        self.assertTrue(
            validate_roadmap(legacy, self.index, strict=True)["valid"]
        )

        missing = copy.deepcopy(legacy)
        missing["selection_evidence"]["outline_compatibility"][
            "dependency_corrections"
        ] = []
        report = validate_roadmap(missing, self.index, strict=True)
        self.assertIn(
            "legacy-dependency-correction-closure",
            {issue["code"] for issue in report["issues"]},
        )

        forged = copy.deepcopy(legacy)
        correction = copy.deepcopy(
            forged["selection_evidence"]["outline_compatibility"][
                "dependency_corrections"
            ][0]
        )
        correction["change"] = "add-example-behavior"
        correction["delta_sha256"] = _canonical_digest(
            {
                key: value
                for key, value in correction.items()
                if key != "delta_sha256"
            }
        )
        forged["selection_evidence"]["outline_compatibility"][
            "dependency_corrections"
        ].append(correction)
        report = validate_roadmap(forged, self.index, strict=True)
        self.assertIn(
            "unexpected-legacy-dependency-correction",
            {issue["code"] for issue in report["issues"]},
        )

        tampered = copy.deepcopy(legacy)
        tampered["selection_evidence"]["outline_compatibility"][
            "dependency_corrections"
        ][0]["delta_sha256"] = "0" * 64
        report = validate_roadmap(tampered, self.index, strict=True)
        self.assertIn(
            "legacy-dependency-correction-digest",
            {issue["code"] for issue in report["issues"]},
        )

    def test_legacy_source_evidence_corrections_close_exact_additions(
        self,
    ) -> None:
        full = copy.deepcopy(self.roadmap)
        technical = next(
            section
            for document in self.index["documents"]
            for section in document["sections"]
            if section["title"] == "Technical constraints"
        )
        section_id = technical["section_id"]
        winner = roadmap_outline_projection(full, "A")
        winner["schema_version"] = "1.0"
        winner.pop("stage_order", None)
        winner.pop("stage_gates", None)
        for change in winner["changes"]:
            change.pop("forward_test_roles", None)
            change["evidence_sections"] = [
                value
                for value in change["evidence_sections"]
                if value != section_id
            ]
            for impact in change["capability_impacts"]:
                impact["requirement_ops"] = [
                    summary["op"]
                    for summary in impact.pop(
                        "requirement_summaries", []
                    )
                ]
        for assignment in full["coverage"]["assignments"]:
            if assignment["section_id"] == section_id:
                assignment["capabilities"] = ["example-behavior"]
        full["capabilities"][0]["source_refs"].append(
            self.ref(
                "Technical constraints",
                "capability",
                "related-read",
            )
        )

        correction = {
            "change": "add-example-behavior",
            "capability": "example-behavior",
            "section_id": section_id,
            "content_sha256": technical["content_sha256"],
            "read_class": "related-read",
            "uses": ["proposal", "specs", "design", "tasks"],
            "seed_names": [],
            "coverage_link_added": True,
            "rationale": (
                "Independent QA identified omitted technical context."
            ),
            "disposition": (
                "Accepted without rewriting the preserved outline."
            ),
        }
        correction["delta_sha256"] = _canonical_digest(correction)
        compatibility = {
            "source_evidence_corrections": [correction]
        }
        full["selection_evidence"]["outlines"] = [winner]
        full["selection_evidence"][
            "outline_compatibility"
        ] = compatibility

        reporter = Reporter()
        _validate_legacy_source_evidence_corrections(
            compatibility["source_evidence_corrections"],
            full,
            winner,
            self.index,
            reporter,
            (
                "selection_evidence.outline_compatibility."
                "source_evidence_corrections"
            ),
        )
        self.assertEqual(reporter.issues, [])
        self.assertEqual(
            roadmap_outline_projection(full, "A"), winner
        )

        missing = Reporter()
        _validate_legacy_source_evidence_corrections(
            [],
            full,
            winner,
            self.index,
            missing,
            "source_evidence_corrections",
        )
        self.assertIn(
            "legacy-source-evidence-correction-closure",
            {issue["code"] for issue in missing.issues},
        )

        tampered_record = copy.deepcopy(correction)
        tampered_record["delta_sha256"] = "0" * 64
        tampered = Reporter()
        _validate_legacy_source_evidence_corrections(
            [tampered_record],
            full,
            winner,
            self.index,
            tampered,
            "source_evidence_corrections",
        )
        self.assertIn(
            "legacy-source-evidence-correction-digest",
            {issue["code"] for issue in tampered.issues},
        )

        seed_full = copy.deepcopy(self.roadmap)
        current = next(
            section
            for document in self.index["documents"]
            for section in document["sections"]
            if section["title"] == "Current behavior"
        )
        seed_winner = roadmap_outline_projection(seed_full, "A")
        seed_winner["schema_version"] = "1.0"
        for change in seed_winner["changes"]:
            change["evidence_sections"].remove(
                current["section_id"]
            )
        seed_correction = {
            "change": "add-example-behavior",
            "capability": "example-behavior",
            "section_id": current["section_id"],
            "content_sha256": current["content_sha256"],
            "read_class": "must-read",
            "uses": ["specs", "design"],
            "seed_names": ["Expose the example"],
            "coverage_link_added": False,
            "rationale": "QA identified omitted direct seed authority.",
            "disposition": "Accepted as a source correction.",
        }
        seed_correction["delta_sha256"] = _canonical_digest(
            seed_correction
        )
        unbound = Reporter()
        _validate_legacy_source_evidence_corrections(
            [seed_correction],
            seed_full,
            seed_winner,
            self.index,
            unbound,
            "source_evidence_corrections",
        )
        self.assertIn(
            "legacy-source-evidence-refinement-binding",
            {issue["code"] for issue in unbound.issues},
        )
        refinement = seed_full["changes"][0][
            "capability_impacts"
        ][0]["requirement_refinements"][0]
        refinement["kind"] = "source-correction"
        refinement["source_refs"] = [
            self.ref("Current behavior", "refinement")
        ]
        refinement["qa_disposition"] = (
            "Independent QA accepted the direct authority correction."
        )
        bound = Reporter()
        _validate_legacy_source_evidence_corrections(
            [seed_correction],
            seed_full,
            seed_winner,
            self.index,
            bound,
            "source_evidence_corrections",
        )
        self.assertEqual(bound.issues, [])

        link_only = copy.deepcopy(self.roadmap)
        link_winner = roadmap_outline_projection(link_only, "A")
        link_winner["schema_version"] = "1.0"
        link_winner.pop("stage_order", None)
        link_winner.pop("stage_gates", None)
        for change in link_winner["changes"]:
            change.pop("forward_test_roles", None)
            for impact in change["capability_impacts"]:
                impact["requirement_ops"] = [
                    summary["op"]
                    for summary in impact.pop(
                        "requirement_summaries", []
                    )
                ]
        for assignment in link_only["coverage"]["assignments"]:
            if assignment["section_id"] == section_id:
                assignment["capabilities"] = ["example-behavior"]
        link_only["capabilities"][0]["source_refs"].append(
            self.ref(
                "Technical constraints",
                "capability",
                "related-read",
            )
        )
        link_correction = copy.deepcopy(correction)
        link_correction["delta_sha256"] = _canonical_digest(
            {
                key: value
                for key, value in link_correction.items()
                if key != "delta_sha256"
            }
        )
        link_reporter = Reporter()
        _validate_legacy_source_evidence_corrections(
            [link_correction],
            link_only,
            link_winner,
            self.index,
            link_reporter,
            "source_evidence_corrections",
        )
        self.assertEqual(link_reporter.issues, [])
        link_only["selection_evidence"]["outlines"] = [
            link_winner
        ]
        link_only["selection_evidence"][
            "outline_compatibility"
        ] = {
            "source_evidence_corrections": [link_correction]
        }
        self.assertEqual(
            roadmap_outline_projection(link_only, "A"),
            link_winner,
        )

        forged_full = copy.deepcopy(full)
        forged_full["changes"][0]["capability_impacts"].append(
            {
                "capability": "extra-impacted-capability",
                "requirement_ops": [],
                "requirement_refinements": [],
            }
        )
        forged_record = copy.deepcopy(correction)
        forged_record["capability"] = "extra-impacted-capability"
        forged_record["seed_names"] = []
        forged_record["coverage_link_added"] = False
        forged_record["delta_sha256"] = _canonical_digest(
            {
                key: value
                for key, value in forged_record.items()
                if key != "delta_sha256"
            }
        )
        forged_owner = Reporter()
        _validate_legacy_source_evidence_corrections(
            [correction, forged_record],
            forged_full,
            winner,
            self.index,
            forged_owner,
            "source_evidence_corrections",
        )
        self.assertIn(
            "legacy-source-evidence-spec-capability-closure",
            {issue["code"] for issue in forged_owner.issues},
        )

        native = copy.deepcopy(self.roadmap)
        native["selection_evidence"]["outline_compatibility"][
            "source_evidence_corrections"
        ] = [seed_correction]
        native_report = validate_roadmap(
            native, self.index, strict=True
        )
        self.assertIn(
            "native-outline-source-evidence-corrections",
            {issue["code"] for issue in native_report["issues"]},
        )
        native_legacy_shape = copy.deepcopy(self.roadmap)
        native_legacy_shape["selection_evidence"][
            "outline_compatibility"
        ].pop("source_evidence_corrections")
        self.assertTrue(
            validate_roadmap(
                native_legacy_shape, self.index, strict=True
            )["valid"]
        )

        for invalid_corrections in (None, {}, "invalid", 1):
            invalid_ledger = copy.deepcopy(self.roadmap)
            self._convert_selection_to_legacy(invalid_ledger)
            invalid_ledger["selection_evidence"][
                "outline_compatibility"
            ]["source_evidence_corrections"] = invalid_corrections
            invalid_report = validate_roadmap(
                invalid_ledger, self.index, strict=True
            )
            self.assertFalse(invalid_report["valid"])
            self.assertIn(
                "type",
                {issue["code"] for issue in invalid_report["issues"]},
            )

        for invalid_sections in (None, {}, 1):
            invalid_evidence = copy.deepcopy(self.roadmap)
            self._convert_selection_to_legacy(invalid_evidence)
            invalid_outline = invalid_evidence[
                "selection_evidence"
            ]["outlines"][0]
            invalid_outline["changes"][0][
                "evidence_sections"
            ] = invalid_sections
            outline_report = validate_outline(
                invalid_outline, self.index, strict=True
            )
            self.assertFalse(outline_report["valid"])
            self.assertIn(
                "type",
                {
                    issue["code"]
                    for issue in outline_report["issues"]
                },
            )
            invalid_evidence_report = validate_roadmap(
                invalid_evidence, self.index, strict=True
            )
            self.assertFalse(invalid_evidence_report["valid"])
            self.assertIn(
                "invalid-outline",
                {
                    issue["code"]
                    for issue in invalid_evidence_report["issues"]
                },
            )

        malformed = copy.deepcopy(self.roadmap)
        self._convert_selection_to_legacy(malformed)
        malformed["selection_evidence"]["outlines"][0][
            "coverage_summary"
        ]["capability_links"] = []
        malformed_report = validate_roadmap(
            malformed, self.index, strict=True
        )
        self.assertFalse(malformed_report["valid"])
        self.assertTrue(malformed_report["issues"])

    def test_legacy_source_evidence_correction_integrates_strictly(
        self,
    ) -> None:
        full = copy.deepcopy(self.roadmap)
        self._convert_selection_to_legacy(full)
        technical = next(
            section
            for document in self.index["documents"]
            for section in document["sections"]
            if section["title"] == "Technical constraints"
        )
        section_id = technical["section_id"]
        capability_id = "example-behavior"
        change_name = "add-example-behavior"

        assignment = next(
            item
            for item in full["coverage"]["assignments"]
            if item["section_id"] == section_id
        )
        assignment["capabilities"].append(capability_id)
        assignment["classification"] = "required"
        capability = next(
            item
            for item in full["capabilities"]
            if item["id"] == capability_id
        )
        capability["source_refs"].append(
            self.ref(
                "Technical constraints",
                "capability",
                "must-read",
            )
        )
        full_change = next(
            change
            for change in full["changes"]
            if change["name"] == change_name
        )
        artifact_contracts = [
            full_change["artifact_brief"]["proposal"][
                "source_contract"
            ],
            full_change["artifact_brief"]["design"][
                "source_contract"
            ],
            full_change["artifact_brief"]["tasks"][
                "source_contract"
            ],
            *[
                spec["source_contract"]
                for spec in full_change["artifact_brief"]["specs"]
                if spec["capability"] == capability_id
            ],
        ]
        for contract in artifact_contracts:
            technical_ref = next(
                ref
                for ref in contract["related_read"]
                if ref["section_id"] == section_id
            )
            contract["related_read"].remove(technical_ref)
            technical_ref["read_class"] = "must-read"
            contract["must_read"].append(technical_ref)

        selection = full["selection_evidence"]
        winner = next(
            outline
            for outline in selection["outlines"]
            if outline["anonymous_id"] == "A"
        )
        winner_change = next(
            change
            for change in winner["changes"]
            if change["name"] == change_name
        )
        winner_change["evidence_sections"].remove(section_id)
        old_links = winner["coverage_summary"][
            "capability_links"
        ].get(section_id, [])
        winner["coverage_summary"]["capability_links"][
            section_id
        ] = [
            item for item in old_links if item != capability_id
        ]
        if not winner["coverage_summary"][
            "capability_links"
        ][section_id]:
            winner["coverage_summary"]["capability_links"].pop(
                section_id
            )

        winner_digest = _canonical_digest(winner)
        winner_bytes = (
            json.dumps(winner, ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8")
        selection["winner"]["outline_sha256"] = winner_digest
        selection["outline_compatibility"][
            "outline_sha256"
        ] = winner_digest
        winner_validation = next(
            item
            for item in selection["validations"]
            if item["anonymous_id"] == "A"
        )
        winner_validation["outline_sha256"] = winner_digest
        winner_validation["report"] = validate_outline(
            winner, self.index, strict=True
        )
        preserved = next(
            item
            for item in selection["preserved_legacy_outlines"]
            if item["anonymous_id"] == "A"
        )
        preserved.update(
            {
                "outline_sha256": winner_digest,
                "bytes_base64": base64.b64encode(
                    winner_bytes
                ).decode("ascii"),
                "bytes_sha256": hashlib.sha256(
                    winner_bytes
                ).hexdigest(),
            }
        )

        winner_impacts = {
            impact["capability"]: impact
            for impact in winner_change["capability_impacts"]
        }
        for impact in full_change["capability_impacts"]:
            winner_impact = winner_impacts[impact["capability"]]
            for operation_index, refinement in enumerate(
                impact["requirement_refinements"]
            ):
                refinement["outline_sha256"] = winner_digest
                refinement["summary_sha256"] = (
                    legacy_outline_slot_digest(
                        winner_digest,
                        change_name,
                        impact["capability"],
                        operation_index,
                        winner_impact["requirement_ops"][
                            operation_index
                        ],
                    )
                )

        correction = {
            "change": change_name,
            "capability": capability_id,
            "section_id": section_id,
            "content_sha256": technical["content_sha256"],
            "read_class": "must-read",
            "uses": ["proposal", "specs", "design", "tasks"],
            "seed_names": [],
            "coverage_link_added": True,
            "coverage_classification_before": "related",
            "coverage_classification_after": "required",
            "rationale": (
                "Independent QA identified omitted technical context."
            ),
            "disposition": (
                "Accepted without rewriting preserved legacy bytes."
            ),
        }
        correction["delta_sha256"] = _canonical_digest(correction)
        selection["outline_compatibility"][
            "source_evidence_corrections"
        ] = [correction]

        for entry in selection["forward_tests"]:
            if entry["anonymous_id"] != "A":
                continue
            entry["outline_sha256"] = winner_digest
            if entry["phase"] == "historical-comparison":
                entry["source_fidelity"]["checked_sections"] = [
                    item
                    for item in entry["source_fidelity"][
                        "checked_sections"
                    ]
                    if item["section_id"] != section_id
                ]
                entry["source_fidelity"][
                    "checked_sections_sha256"
                ] = _checked_sections_digest(
                    entry["source_fidelity"][
                        "checked_sections"
                    ]
                )
            else:
                entry["expansion_binding"] = (
                    revised_expansion_binding(full, full_change)
                )
            entry["evidence_sha256"] = _forward_test_digest(entry)
        self._rehash_forward_evaluation(full)

        self.assertEqual(
            roadmap_outline_projection(full, "A"), winner
        )
        report = validate_roadmap(full, self.index, strict=True)
        self.assertTrue(report["valid"], report)

        missing_pair = copy.deepcopy(full)
        missing_pair_correction = missing_pair[
            "selection_evidence"
        ]["outline_compatibility"]["source_evidence_corrections"][0]
        missing_pair_correction.pop(
            "coverage_classification_after"
        )
        missing_pair_correction["delta_sha256"] = _canonical_digest(
            {
                key: value
                for key, value in missing_pair_correction.items()
                if key != "delta_sha256"
            }
        )
        missing_pair_report = validate_roadmap(
            missing_pair, self.index, strict=True
        )
        self.assertIn(
            "legacy-source-evidence-classification-pair",
            {
                issue["code"]
                for issue in missing_pair_report["issues"]
            },
        )

        wrong_before = copy.deepcopy(full)
        wrong_before_correction = wrong_before[
            "selection_evidence"
        ]["outline_compatibility"]["source_evidence_corrections"][0]
        wrong_before_correction[
            "coverage_classification_before"
        ] = "deferred"
        wrong_before_correction["delta_sha256"] = _canonical_digest(
            {
                key: value
                for key, value in wrong_before_correction.items()
                if key != "delta_sha256"
            }
        )
        wrong_before_report = validate_roadmap(
            wrong_before, self.index, strict=True
        )
        self.assertIn(
            "legacy-source-evidence-classification-promotion",
            {
                issue["code"]
                for issue in wrong_before_report["issues"]
            },
        )

        missing_owner = copy.deepcopy(full)
        missing_owner_correction = missing_owner[
            "selection_evidence"
        ]["outline_compatibility"]["source_evidence_corrections"][0]
        missing_owner_correction.pop(
            "coverage_classification_before"
        )
        missing_owner_correction.pop(
            "coverage_classification_after"
        )
        missing_owner_correction["delta_sha256"] = _canonical_digest(
            {
                key: value
                for key, value in missing_owner_correction.items()
                if key != "delta_sha256"
            }
        )
        missing_owner_report = validate_roadmap(
            missing_owner, self.index, strict=True
        )
        self.assertIn(
            "legacy-source-evidence-classification-closure",
            {
                issue["code"]
                for issue in missing_owner_report["issues"]
            },
        )

        unlinked_owner = copy.deepcopy(full)
        unlinked_assignment = next(
            item
            for item in unlinked_owner["coverage"]["assignments"]
            if item["section_id"] == section_id
        )
        unlinked_assignment["capabilities"].remove(capability_id)
        unlinked_correction = unlinked_owner[
            "selection_evidence"
        ]["outline_compatibility"]["source_evidence_corrections"][0]
        unlinked_correction["coverage_link_added"] = False
        unlinked_correction["delta_sha256"] = _canonical_digest(
            {
                key: value
                for key, value in unlinked_correction.items()
                if key != "delta_sha256"
            }
        )
        unlinked_reporter = Reporter()
        _validate_legacy_source_evidence_corrections(
            [unlinked_correction],
            unlinked_owner,
            winner,
            self.index,
            unlinked_reporter,
            "source_evidence_corrections",
        )
        self.assertIn(
            "legacy-source-evidence-classification-owner",
            {issue["code"] for issue in unlinked_reporter.issues},
        )

        digest_tamper = copy.deepcopy(full)
        digest_tamper[
            "selection_evidence"
        ]["outline_compatibility"]["source_evidence_corrections"][0][
            "coverage_classification_after"
        ] = "related"
        digest_tamper_report = validate_roadmap(
            digest_tamper, self.index, strict=True
        )
        self.assertIn(
            "legacy-source-evidence-correction-digest",
            {
                issue["code"]
                for issue in digest_tamper_report["issues"]
            },
        )

        duplicate_owner = copy.deepcopy(full)
        duplicate_correction = copy.deepcopy(
            duplicate_owner["selection_evidence"][
                "outline_compatibility"
            ]["source_evidence_corrections"][0]
        )
        duplicate_correction["disposition"] = (
            "A forged second owner for the same promotion."
        )
        duplicate_correction["delta_sha256"] = _canonical_digest(
            {
                key: value
                for key, value in duplicate_correction.items()
                if key != "delta_sha256"
            }
        )
        duplicate_owner["selection_evidence"][
            "outline_compatibility"
        ]["source_evidence_corrections"].append(
            duplicate_correction
        )
        duplicate_owner_report = validate_roadmap(
            duplicate_owner, self.index, strict=True
        )
        self.assertIn(
            "duplicate-legacy-source-evidence-classification",
            {
                issue["code"]
                for issue in duplicate_owner_report["issues"]
            },
        )

        invalid_paths = (
            (
                ("changes", 0, "capability_impacts", 0),
                "requirement_ops",
            ),
            (
                ("changes", 0, "capability_impacts", 0),
                "requirement_refinements",
            ),
            (
                (
                    "changes",
                    0,
                    "capability_impacts",
                    0,
                    "requirement_refinements",
                    0,
                ),
                "source_refs",
            ),
            (("capabilities", 0), "source_refs"),
        )
        for parents, key in invalid_paths:
            malformed = copy.deepcopy(full)
            target: Any = malformed
            for parent in parents:
                target = target[parent]
            target[key] = None
            malformed_report = validate_roadmap(
                malformed, self.index, strict=True
            )
            self.assertFalse(malformed_report["valid"])
            self.assertTrue(malformed_report["issues"])

    def test_refinement_cross_domain_missing_seed_and_split_fail(self) -> None:
        multi = copy.deepcopy(self.roadmap)
        self._add_p1_change(multi)

        cross_domain = copy.deepcopy(multi)
        first_summary = cross_domain["changes"][0][
            "capability_impacts"
        ][0]["requirement_summaries"][0]["summary_sha256"]
        cross_domain["changes"][1]["capability_impacts"][0][
            "requirement_refinements"
        ][0]["summary_sha256"] = first_summary
        report = validate_roadmap(
            cross_domain, self.index, strict=True
        )
        self.assertTrue(
            {
                "unknown-refinement-summary",
                "cross-domain-refinement-source",
            }
            & {issue["code"] for issue in report["issues"]}
        )

        missing = copy.deepcopy(multi)
        missing["changes"][0]["capability_impacts"][0][
            "requirement_refinements"
        ] = []
        report = validate_roadmap(missing, self.index, strict=True)
        self.assertIn(
            "missing-operation-refinement",
            {issue["code"] for issue in report["issues"]},
        )

        seed_tamper = copy.deepcopy(multi)
        seed_tamper["changes"][0]["capability_impacts"][0][
            "requirement_refinements"
        ][0]["seed_sha256"] = "0" * 64
        report = validate_roadmap(
            seed_tamper, self.index, strict=True
        )
        self.assertIn(
            "refinement-seed-digest",
            {issue["code"] for issue in report["issues"]},
        )

        bad_split = copy.deepcopy(multi)
        bad_split["changes"][0]["capability_impacts"][0][
            "requirement_refinements"
        ][0]["kind"] = "split"
        report = validate_roadmap(bad_split, self.index, strict=True)
        self.assertIn(
            "split-refinement-cardinality",
            {issue["code"] for issue in report["issues"]},
        )

    def test_historical_and_revised_forward_test_closure(self) -> None:
        missing_historical = copy.deepcopy(self.roadmap)
        missing_historical["selection_evidence"]["forward_tests"] = [
            entry
            for entry in missing_historical["selection_evidence"][
                "forward_tests"
            ]
            if not (
                entry["phase"] == "historical-comparison"
                and entry["role"] == "root"
            )
        ]
        report = validate_roadmap(
            missing_historical, self.index, strict=True
        )
        self.assertIn(
            "incomplete-forward-test-roles",
            {issue["code"] for issue in report["issues"]},
        )

        missing_revised = copy.deepcopy(self.roadmap)
        missing_revised["selection_evidence"]["forward_tests"] = [
            entry
            for entry in missing_revised["selection_evidence"][
                "forward_tests"
            ]
            if not (
                entry["phase"] == "revised-expansion"
                and entry["role"] == "high-risk"
            )
        ]
        report = validate_roadmap(
            missing_revised, self.index, strict=True
        )
        self.assertIn(
            "incomplete-revised-forward-test-roles",
            {issue["code"] for issue in report["issues"]},
        )

    def test_legacy_historical_slot_allows_nonempty_same_type_fanout(self) -> None:
        delta = (
            "## ADDED Requirements\n\n"
            "### Requirement: First atomic behavior\n\n"
            "The system SHALL expose the first atomic behavior.\n\n"
            "#### Scenario: First behavior succeeds\n\n"
            "- **WHEN** the first behavior is requested\n"
            "- **THEN** it succeeds\n\n"
            "### Requirement: Second atomic behavior\n\n"
            "The system SHALL expose the second atomic behavior.\n\n"
            "#### Scenario: Second behavior succeeds\n\n"
            "- **WHEN** the second behavior is requested\n"
            "- **THEN** it succeeds\n"
        )
        legacy_impact = {
            "capability": "legacy-fanout",
            "capability_effect": "introduce",
            "requirement_ops": ["ADDED"],
        }
        issues = self._forward_delta_contract_issues(
            "historical-comparison",
            legacy_impact,
            legacy_impact,
            delta,
        )
        self.assertEqual(issues, [])

    def test_legacy_historical_rejects_missing_or_undeclared_types(self) -> None:
        added_only = (
            "## ADDED Requirements\n\n"
            "### Requirement: Declared addition\n\n"
            "The system SHALL expose the declared addition.\n\n"
            "#### Scenario: Addition succeeds\n\n"
            "- **WHEN** it is requested\n"
            "- **THEN** it succeeds\n"
        )
        missing_impact = {
            "capability": "legacy-fanout",
            "capability_effect": "introduce",
            "requirement_ops": ["ADDED", "REMOVED"],
        }
        missing = self._forward_delta_contract_issues(
            "historical-comparison",
            missing_impact,
            missing_impact,
            added_only,
        )
        self.assertTrue(
            any(
                issue["code"]
                == "forward-test-historical-operation-closure"
                and "missing ['REMOVED']" in issue["message"]
                for issue in missing
            ),
            missing,
        )

        undeclared_delta = (
            added_only
            + "\n## MODIFIED Requirements\n\n"
            "### Requirement: Undeclared modification\n\n"
            "The system SHALL preserve the modified behavior.\n\n"
            "#### Scenario: Modification succeeds\n\n"
            "- **WHEN** it is requested\n"
            "- **THEN** it succeeds\n"
        )
        declared_added = {
            "capability": "legacy-fanout",
            "capability_effect": "introduce",
            "requirement_ops": ["ADDED"],
        }
        undeclared = self._forward_delta_contract_issues(
            "historical-comparison",
            declared_added,
            declared_added,
            undeclared_delta,
        )
        self.assertTrue(
            any(
                issue["code"]
                == "forward-test-historical-operation-closure"
                and "undeclared ['MODIFIED']" in issue["message"]
                for issue in undeclared
            ),
            undeclared,
        )

    def test_legacy_historical_rejects_duplicate_parsed_identity(self) -> None:
        duplicated = (
            "## ADDED Requirements\n\n"
            "### Requirement: Duplicate identity\n\n"
            "The system SHALL expose one version.\n\n"
            "#### Scenario: First duplicate\n\n"
            "- **WHEN** it is requested\n"
            "- **THEN** it succeeds\n\n"
            "### Requirement: Duplicate identity\n\n"
            "The system SHALL expose another version.\n\n"
            "#### Scenario: Second duplicate\n\n"
            "- **WHEN** it is requested again\n"
            "- **THEN** it succeeds\n"
        )
        legacy_impact = {
            "capability": "legacy-fanout",
            "capability_effect": "introduce",
            "requirement_ops": ["ADDED"],
        }
        issues = self._forward_delta_contract_issues(
            "historical-comparison",
            legacy_impact,
            legacy_impact,
            duplicated,
        )
        codes = {issue["code"] for issue in issues}
        self.assertIn("forward-test-delta-parse", codes)
        self.assertIn(
            "forward-test-historical-identity-closure", codes
        )

    def test_native_historical_and_revised_remain_exact_not_fanout(self) -> None:
        delta = (
            "## ADDED Requirements\n\n"
            "### Requirement: First atomic behavior\n\n"
            "The system SHALL expose the first atomic behavior.\n\n"
            "#### Scenario: First behavior succeeds\n\n"
            "- **WHEN** the first behavior is requested\n"
            "- **THEN** it succeeds\n\n"
            "### Requirement: Undeclared second behavior\n\n"
            "The system SHALL expose an undeclared second behavior.\n\n"
            "#### Scenario: Second behavior succeeds\n\n"
            "- **WHEN** the second behavior is requested\n"
            "- **THEN** it succeeds\n"
        )
        native_impact = {
            "capability": "legacy-fanout",
            "capability_effect": "introduce",
            "requirement_summaries": [
                {
                    "op": "ADDED",
                    "summary": "One compact native obligation.",
                    "summary_sha256": "0" * 64,
                }
            ],
        }
        native_issues = self._forward_delta_contract_issues(
            "historical-comparison",
            native_impact,
            native_impact,
            delta,
        )
        self.assertIn(
            "forward-test-historical-operation-closure",
            {issue["code"] for issue in native_issues},
        )

        revised_impact = {
            "capability": "legacy-fanout",
            "capability_effect": "introduce",
            "requirement_ops": [
                {
                    "op": "ADDED",
                    "requirement": "First atomic behavior",
                }
            ],
        }
        revised_issues = self._forward_delta_contract_issues(
            "revised-expansion",
            native_impact,
            revised_impact,
            delta,
            seeds=[
                {
                    "name": "First atomic behavior",
                    "behavior": (
                        "The system SHALL expose the first atomic behavior."
                    ),
                    "scenario_obligations": [
                        "First behavior succeeds"
                    ],
                }
            ],
        )
        self.assertIn(
            "forward-test-operation-closure",
            {issue["code"] for issue in revised_issues},
        )

    def test_challenger_quality_fail_is_preserved_but_revised_winner_must_pass(self) -> None:
        compared = copy.deepcopy(self.roadmap)
        selection = compared["selection_evidence"]
        candidate_b = next(
            candidate
            for candidate in selection["evaluation"]["candidates"]
            if candidate["anonymous_id"] == "B"
        )
        candidate_b["scores"] = {
            key: 4.8 for key in candidate_b["scores"]
        }
        candidate_b["weighted_total"] = 96.0
        outline_b = next(
            outline
            for outline in selection["outlines"]
            if outline["anonymous_id"] == "B"
        )
        b_entries = []
        for source in [
            entry
            for entry in selection["forward_tests"]
            if entry["phase"] == "historical-comparison"
            and entry["anonymous_id"] == "A"
        ]:
            entry = copy.deepcopy(source)
            entry["anonymous_id"] = "B"
            entry["outline_sha256"] = _canonical_digest(outline_b)
            entry["evidence_sha256"] = _forward_test_digest(entry)
            b_entries.append(entry)
        selection["forward_tests"].extend(b_entries)
        evaluation = selection["forward_test_evaluation"]
        evaluation["required_historical_candidates"] = ["A", "B"]
        for entry in b_entries:
            result = {
                "phase": entry["phase"],
                "anonymous_id": "B",
                "role": entry["role"],
                "evidence_sha256": entry["evidence_sha256"],
                "strict_status": "PASS",
                "independent_quality_status": (
                    "FAIL" if entry["role"] == "root" else "PASS"
                ),
                "rationale": (
                    "Root scope leaks across capabilities."
                    if entry["role"] == "root"
                    else "Independent quality review passed."
                ),
            }
            result["result_sha256"] = _canonical_digest(result)
            evaluation["results"].append(result)
        historical_a_gap = next(
            item
            for item in evaluation["results"]
            if item["phase"] == "historical-comparison"
            and item["anonymous_id"] == "A"
            and item["role"] == "middle"
        )
        historical_a_gap["independent_quality_status"] = "FAIL"
        historical_a_gap[
            "rationale"
        ] = "Historical middle scope contains behavior moved to a later stage."
        self._rehash_forward_evaluation(compared)
        report = validate_roadmap(compared, self.index, strict=True)
        self.assertTrue(report["valid"], report)

        winner_fail = copy.deepcopy(compared)
        result = next(
            item
            for item in winner_fail["selection_evidence"][
                "forward_test_evaluation"
            ]["results"]
            if item["phase"] == "revised-expansion"
            and item["anonymous_id"] == "A"
            and item["role"] == "root"
        )
        result["independent_quality_status"] = "FAIL"
        result["rationale"] = "The revised root still leaks scope."
        self._rehash_forward_evaluation(winner_fail)
        report = validate_roadmap(
            winner_fail, self.index, strict=True
        )
        self.assertIn(
            "selected-forward-test-quality-failure",
            {issue["code"] for issue in report["issues"]},
        )

    def test_forward_artifact_and_raw_report_byte_tamper_fail_closed(self) -> None:
        artifact_tamper = copy.deepcopy(self.roadmap)
        artifact_tamper["selection_evidence"]["forward_tests"][0][
            "artifacts"
        ][0]["content"] += "tamper"
        report = validate_roadmap(
            artifact_tamper, self.index, strict=True
        )
        self.assertIn(
            "forward-test-artifact-digest",
            {issue["code"] for issue in report["issues"]},
        )

        missing_config = copy.deepcopy(self.roadmap)
        entry = missing_config["selection_evidence"][
            "forward_tests"
        ][0]
        entry["artifacts"] = [
            artifact
            for artifact in entry["artifacts"]
            if artifact["kind"] != "workspace-config"
        ]
        report = validate_roadmap(
            missing_config, self.index, strict=True
        )
        self.assertIn(
            "forward-test-artifact-completeness",
            {issue["code"] for issue in report["issues"]},
        )

        report_tamper = copy.deepcopy(self.roadmap)
        report_tamper["selection_evidence"]["forward_tests"][0][
            "validation"
        ]["raw_report_json"] += " "
        report = validate_roadmap(
            report_tamper, self.index, strict=True
        )
        self.assertIn(
            "forward-test-validation-report-digest",
            {issue["code"] for issue in report["issues"]},
        )

        semantic_tamper = copy.deepcopy(self.roadmap)
        entry = semantic_tamper["selection_evidence"][
            "forward_tests"
        ][0]
        parsed = json.loads(entry["validation"]["raw_report_json"])
        parsed["items"][0]["id"] = "wrong-change"
        raw = json.dumps(parsed, sort_keys=True, separators=(",", ":"))
        entry["validation"]["raw_report_json"] = raw
        entry["validation"]["raw_report_sha256"] = _content_sha256(raw)
        entry["evidence_sha256"] = _forward_test_digest(entry)
        self._rehash_forward_evaluation(semantic_tamper)
        report = validate_roadmap(
            semantic_tamper, self.index, strict=True
        )
        self.assertIn(
            "forward-test-validation-report",
            {issue["code"] for issue in report["issues"]},
        )

    def test_resigned_malicious_forward_artifacts_fail_closed(self) -> None:
        def revised_entry(roadmap):
            return next(
                entry
                for entry in roadmap["selection_evidence"][
                    "forward_tests"
                ]
                if entry["phase"] == "revised-expansion"
            )

        no_delta = copy.deepcopy(self.roadmap)
        entry = revised_entry(no_delta)
        delta = next(
            artifact
            for artifact in entry["artifacts"]
            if artifact["kind"] == "delta-spec"
        )
        delta["content"] = (
            "# Resigned malicious document\n\n"
            "No OpenSpec delta section exists.\n"
        )
        self._resign_forward_entry(no_delta, entry)
        report = validate_roadmap(no_delta, self.index, strict=True)
        codes = {issue["code"] for issue in report["issues"]}
        self.assertIn("forward-test-delta-parse", codes)
        self.assertIn("forward-test-replay-failed", codes)

        cross_capability = copy.deepcopy(self.roadmap)
        entry = revised_entry(cross_capability)
        delta = next(
            artifact
            for artifact in entry["artifacts"]
            if artifact["kind"] == "delta-spec"
        )
        delta["path"] = delta["path"].replace(
            "/specs/example-behavior/",
            "/specs/unrelated-capability/",
        )
        self._resign_forward_entry(cross_capability, entry)
        report = validate_roadmap(
            cross_capability, self.index, strict=True
        )
        self.assertIn(
            "forward-test-delta-capability-closure",
            {issue["code"] for issue in report["issues"]},
        )

        extra_operation = copy.deepcopy(self.roadmap)
        entry = revised_entry(extra_operation)
        delta = next(
            artifact
            for artifact in entry["artifacts"]
            if artifact["kind"] == "delta-spec"
        )
        delta["content"] += (
            "\n### Requirement: Undeclared extra behavior\n\n"
            "The system SHALL expose an undeclared behavior.\n\n"
            "#### Scenario: Undeclared scenario\n\n"
            "- **WHEN** it is exercised\n"
            "- **THEN** it appears\n"
        )
        self._resign_forward_entry(extra_operation, entry)
        report = validate_roadmap(
            extra_operation, self.index, strict=True
        )
        self.assertIn(
            "forward-test-operation-closure",
            {issue["code"] for issue in report["issues"]},
        )

        wrong_scenario = copy.deepcopy(self.roadmap)
        entry = revised_entry(wrong_scenario)
        delta = next(
            artifact
            for artifact in entry["artifacts"]
            if artifact["kind"] == "delta-spec"
        )
        delta["content"] = delta["content"].replace(
            "#### Scenario: A valid use succeeds",
            "#### Scenario: A renamed untraceable scenario",
        )
        self._resign_forward_entry(wrong_scenario, entry)
        report = validate_roadmap(
            wrong_scenario, self.index, strict=True
        )
        self.assertIn(
            "forward-test-scenario-closure",
            {issue["code"] for issue in report["issues"]},
        )

        wrong_behavior = copy.deepcopy(self.roadmap)
        entry = revised_entry(wrong_behavior)
        delta = next(
            artifact
            for artifact in entry["artifacts"]
            if artifact["kind"] == "delta-spec"
        )
        delta["content"] = delta["content"].replace(
            "The system SHALL expose the documented outcome.",
            "The system MUST expose a different undocumented outcome.",
        )
        self._resign_forward_entry(wrong_behavior, entry)
        report = validate_roadmap(
            wrong_behavior, self.index, strict=True
        )
        self.assertIn(
            "forward-test-seed-behavior",
            {issue["code"] for issue in report["issues"]},
        )

    def test_replay_cache_recomputes_artifact_set_and_cli_is_required(self) -> None:
        entry = next(
            item
            for item in self.roadmap["selection_evidence"][
                "forward_tests"
            ]
            if item["phase"] == "revised-expansion"
        )
        contract = self._archive_contract_for_entry(
            self.roadmap, entry
        )
        replayed = replay_forward_workspace(
            entry["artifacts"],
            entry["artifact_set_sha256"],
            entry["change"],
            self.roadmap["openspec"]["version"],
            contract,
        )
        self.assertEqual(
            replayed["baseline_specs_validation"]["report"]["summary"][
                "totals"
            ]["items"],
            0,
        )
        self.assertEqual(
            replayed["raw_archive_closed_world"]["paths"],
            ["openspec/specs/example-behavior/spec.md"],
        )
        self.assertEqual(
            replayed["remediated_closed_world"]["paths"],
            ["openspec/specs/example-behavior/spec.md"],
        )
        self.assertNotEqual(
            replayed["raw_archive_closed_world_sha256"],
            replayed["remediated_closed_world_sha256"],
        )
        missing_config = [
            artifact
            for artifact in entry["artifacts"]
            if artifact["kind"] != "workspace-config"
        ]
        with self.assertRaises(OpenSpecExecutionError):
            replay_forward_workspace(
                missing_config,
                entry["artifact_set_sha256"],
                entry["change"],
                self.roadmap["openspec"]["version"],
                contract,
            )
        with mock.patch(
            "openspec_runtime.shutil.which", return_value=None
        ):
            report = validate_roadmap(
                self.roadmap, self.index, strict=True
            )
        self.assertIn(
            "forward-test-replay-failed",
            {issue["code"] for issue in report["issues"]},
        )

        extra_main = copy.deepcopy(entry["artifacts"])
        unrelated_content = (
            "# Unrelated Specification\n\n"
            "## Purpose\n\n"
            "This unrelated baseline exists to test closed-world replay "
            "and must never escape the exact expected capability set.\n\n"
            "## Requirements\n\n"
            "### Requirement: Remain unrelated\n\n"
            "The system SHALL remain unrelated to the tested change.\n\n"
            "#### Scenario: Remain outside the change\n\n"
            "- **WHEN** the tested change is archived\n"
            "- **THEN** this baseline remains unrelated\n"
        )
        extra_main.append(
            {
                "kind": "main-spec",
                "path": "openspec/specs/unrelated/spec.md",
                "content": unrelated_content,
                "content_sha256": _content_sha256(unrelated_content),
            }
        )
        with self.assertRaises(OpenSpecExecutionError):
            replay_forward_workspace(
                extra_main,
                _forward_artifact_set_digest(extra_main),
                entry["change"],
                self.roadmap["openspec"]["version"],
                contract,
            )

    def test_openspec_version_cache_is_bound_to_executable_bytes(self) -> None:
        fake_openspec = self.root / "fake-openspec"
        fake_openspec.write_text(
            "#!/bin/sh\nprintf '1.6.0\\n'\n",
            encoding="utf-8",
        )
        fake_openspec.chmod(0o700)
        openspec_runtime_module._VERSION_CACHE.clear()
        openspec_runtime_module._REPLAY_CACHE.clear()
        try:
            with mock.patch(
                "openspec_runtime.shutil.which",
                return_value=str(fake_openspec),
            ):
                self.assertEqual(
                    openspec_version("1.6.0", self.root), "1.6.0"
                )
                original_fingerprint = next(
                    iter(openspec_runtime_module._VERSION_CACHE)
                )
                fake_openspec.write_text(
                    "#!/bin/sh\nprintf '9.9.9\\n'\n",
                    encoding="utf-8",
                )
                fake_openspec.chmod(0o700)
                with self.assertRaises(OpenSpecExecutionError):
                    openspec_version("1.6.0", self.root)
                self.assertEqual(
                    len(openspec_runtime_module._VERSION_CACHE), 2
                )
                self.assertIn(
                    "9.9.9",
                    set(openspec_runtime_module._VERSION_CACHE.values()),
                )
                self.assertNotEqual(
                    original_fingerprint,
                    next(
                        key
                        for key, version in (
                            openspec_runtime_module._VERSION_CACHE.items()
                        )
                        if version == "9.9.9"
                    ),
                )
        finally:
            openspec_runtime_module._VERSION_CACHE.clear()
            openspec_runtime_module._REPLAY_CACHE.clear()

    def test_challenger_only_introduced_capability_uses_outline_purpose(self) -> None:
        outline = copy.deepcopy(
            next(
                item
                for item in self.roadmap["selection_evidence"]["outlines"]
                if item["anonymous_id"] == "B"
            )
        )
        challenger_capability = "challenger-only-capability"
        challenger_purpose = (
            "Provide an independently proposed challenger capability whose "
            "Purpose exists only in the anonymous outline."
        )
        outline["capabilities"][0].update(
            {
                "id": challenger_capability,
                "title": "Challenger-only capability",
                "purpose": challenger_purpose,
            }
        )
        outline_change = outline["changes"][0]
        outline_change["capability_impacts"][0][
            "capability"
        ] = challenger_capability

        historical = next(
            item
            for item in self.roadmap["selection_evidence"][
                "forward_tests"
            ]
            if item["phase"] == "historical-comparison"
            and item["anonymous_id"] == "A"
            and item["role"] == "root"
        )
        artifacts = copy.deepcopy(historical["artifacts"])
        delta = next(
            artifact
            for artifact in artifacts
            if artifact["kind"] == "delta-spec"
        )
        delta["path"] = delta["path"].replace(
            "/specs/example-behavior/",
            "/specs/{}/".format(challenger_capability),
        )
        full_change = self.roadmap["changes"][0]
        contract = _forward_archive_contract(
            "historical-comparison",
            outline,
            outline_change,
            full_change,
            self.roadmap,
        )
        self.assertEqual(
            contract,
            {
                "capability_effects": {
                    challenger_capability: "introduce"
                },
                "purpose_seeds": {
                    challenger_capability: challenger_purpose
                },
            },
        )
        replayed = replay_forward_workspace(
            artifacts,
            _forward_artifact_set_digest(artifacts),
            outline_change["name"],
            self.roadmap["openspec"]["version"],
            contract,
        )
        self.assertEqual(
            replayed["purpose_remediation_required"],
            [challenger_capability],
        )
        self.assertEqual(
            replayed["expected_post_state"]["capabilities"][
                challenger_capability
            ]["purpose"],
            challenger_purpose,
        )

    def test_archive_target_collision_preserves_nonzero_partial_state(self) -> None:
        entry = next(
            item
            for item in self.roadmap["selection_evidence"][
                "forward_tests"
            ]
            if item["phase"] == "revised-expansion"
        )
        with tempfile.TemporaryDirectory(
            prefix="archive-collision-", dir="/tmp"
        ) as temporary:
            workspace = Path(temporary)
            with SafeOutputTree(workspace) as output:
                for artifact in entry["artifacts"]:
                    output.write_text(
                        artifact["path"], artifact["content"]
                    )
            collision = (
                workspace
                / "openspec"
                / "changes"
                / "archive"
                / "{}-{}".format(
                    datetime.now(timezone.utc).date().isoformat(),
                    entry["change"],
                )
            )
            collision.mkdir(parents=True)
            with self.assertRaises(OpenSpecExecutionError) as raised:
                run_archive_with_mutation_audit(
                    workspace,
                    entry["change"],
                    self.roadmap["openspec"]["version"],
                )
        result = raised.exception.result
        self.assertEqual(result["exit_code"], 1)
        self.assertEqual(result["stderr"], "")
        self.assertIn(
            "archive_target_exists",
            {
                item.get("code")
                for item in result["report"].get("status", [])
                if isinstance(item, dict)
            },
        )
        self.assertTrue(result["workspace_mutated"])
        self.assertNotEqual(
            result["before_tree_sha256"], result["after_tree_sha256"]
        )

    def test_seed_normative_and_scenario_contract_is_enforced(self) -> None:
        invalid = copy.deepcopy(self.roadmap)
        seed = invalid["changes"][0]["artifact_brief"]["specs"][0][
            "requirement_seeds"
        ][0]
        seed["behavior"] = "This is only an informative note."
        seed["scenario_obligations"] = [
            "valid",
            "valid",
            "  ",
            7,
        ]
        report = validate_roadmap(invalid, self.index, strict=False)
        codes = {issue["code"] for issue in report["issues"]}
        self.assertIn("non-normative-requirement-seed", codes)
        self.assertIn("invalid-scenario-obligation", codes)
        self.assertIn("duplicate-scenario-obligation", codes)

    def test_expansion_digest_covers_every_non_evidence_top_level_field(self) -> None:
        baseline = roadmap_expansion_digest(self.roadmap)
        for field in sorted(set(self.roadmap) - {"selection_evidence"}):
            with self.subTest(field=field):
                mutated = copy.deepcopy(self.roadmap)
                mutated[field] = {
                    "original": mutated[field],
                    "mutation": field,
                }
                self.assertNotEqual(
                    roadmap_expansion_digest(mutated), baseline
                )
        stale = copy.deepcopy(self.roadmap)
        stale["milestones"][0]["outcome"] += " Mutated after evidence."
        report = validate_roadmap(stale, self.index, strict=True)
        self.assertIn(
            "revised-expansion-binding",
            {issue["code"] for issue in report["issues"]},
        )

    def test_main_spec_parser_stops_at_appendix(self) -> None:
        parsed = parse_main_spec(
            "# Example Specification\n\n"
            "## Purpose\n\n"
            "This purpose is long enough to describe the example behavior precisely.\n\n"
            "## Requirements\n\n"
            "### Requirement: Example\n\n"
            "The system SHALL preserve the example.\n\n"
            "#### Scenario: Preserve it\n\n"
            "- **WHEN** it is used\n"
            "- **THEN** it remains\n\n"
            "## Appendix\n\n"
            "Appendix material must remain outside the requirement block.\n"
        )
        self.assertEqual(parsed["errors"], [])
        self.assertNotIn(
            "Appendix", parsed["requirements"][0]["raw"]
        )
        self.assertEqual(
            [section["title"] for section in parsed["sections"]],
            ["Purpose", "Requirements", "Appendix"],
        )

    def test_main_spec_envelope_spans_ignore_fenced_duplicates(self) -> None:
        content = (
            "# span-probe Specification\n\n"
            "```markdown\n"
            "## Purpose\n\n"
            "Preserve a substantive span-probe purpose exactly.\n"
            "```\n\n"
            "## Purpose\n\n"
            "Preserve a substantive span-probe purpose exactly.\n\n"
            "## Requirements\n\n"
            "The following real contract is authoritative.\n\n"
            "```markdown\n"
            "### Requirement: Real behavior\n\n"
            "The system SHALL show a fenced example.\n"
            "```\n\n"
            "### Requirement: Real behavior\n\n"
            "The system SHALL preserve the real behavior.\n\n"
            "#### Scenario: Real behavior succeeds\n\n"
            "- **WHEN** the real behavior is requested\n"
            "- **THEN** it succeeds\n"
        )
        parsed = parse_main_spec(content)
        self.assertEqual(parsed["errors"], [])
        shell = resolve_packet_module._parsed_spec_shell(
            parsed, content, rebuilt=True
        )
        self.assertIn("```markdown", shell["document_prefix"])
        self.assertIn(
            "The following real contract is authoritative.",
            shell["requirements_prefix"],
        )
        self.assertIn(
            "The system SHALL show a fenced example.",
            shell["requirements_prefix"],
        )
        drifted = content.replace(
            "The system SHALL show a fenced example.",
            "The fenced duplicate changed substantively.",
        )
        drifted_shell = resolve_packet_module._parsed_spec_shell(
            parse_main_spec(drifted), drifted, rebuilt=True
        )
        self.assertNotEqual(
            shell["requirements_prefix"],
            drifted_shell["requirements_prefix"],
        )

    def test_skill_tree_mismatch_fails_closed(self) -> None:
        tampered = copy.deepcopy(self.roadmap)
        tampered["skill_provenance"]["skill_tree_sha256"] = "0" * 64
        report = validate_roadmap(tampered, self.index, strict=True)
        self.assertIn(
            "skill-provenance-tree-mismatch",
            {issue["code"] for issue in report["issues"]},
        )

    def test_requirement_identity_outer_whitespace_is_rejected_everywhere(self) -> None:
        tampered = copy.deepcopy(self.roadmap)
        tampered["changes"][0]["capability_impacts"][0][
            "requirement_ops"
        ][0]["requirement"] = " Expose the example"
        report = validate_roadmap(tampered, self.index, strict=True)
        self.assertIn(
            "requirement-identity-whitespace",
            {issue["code"] for issue in report["issues"]},
        )
        _, failures = _resolve_main_specs(
            self.root, tampered, tampered["changes"][0]
        )
        self.assertIn(
            "requirement-identity-whitespace",
            {failure["code"] for failure in failures},
        )

    def test_atomic_fanout_exception_requires_exact_root_evidence_binding(self) -> None:
        fanout = copy.deepcopy(self.roadmap)
        impact = fanout["changes"][0]["capability_impacts"][0]
        seeds = fanout["changes"][0]["artifact_brief"]["specs"][0][
            "requirement_seeds"
        ]
        for index in range(1, 11):
            impact["requirement_ops"].append(
                {
                    "op": "ADDED",
                    "requirement": "Expose example {}".format(index),
                }
            )
            seed = copy.deepcopy(seeds[0])
            seed["name"] = "Expose example {}".format(index)
            seeds.append(seed)
        self._refresh_selection(fanout)
        report = validate_roadmap(fanout, self.index, strict=True)
        self.assertIn(
            "atomic-fanout-exception-required",
            {issue["code"] for issue in report["issues"]},
        )

        fanout["changes"][0]["atomic_fanout_exception"] = {
            "operation_count": 11,
            "validation_role": "root",
            "rationale": "The preserved atomic plan intentionally fans out into eleven source-distinct obligations.",
            "disposition": "Keep one change and require revised root forward-test evidence.",
        }
        self._refresh_selection(fanout)
        report = validate_roadmap(fanout, self.index, strict=True)
        self.assertTrue(report["valid"], report)

    def test_sources_outside_root_are_rejected_by_default(self) -> None:
        with tempfile.TemporaryDirectory(
            prefix="source-roadmap-external-", dir="/tmp"
        ) as external_dir:
            external = Path(external_dir) / "external.md"
            external.write_text("# External\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                build_source_index(self.root, [external])

    def test_resolved_markdown_uses_a_safe_outer_fence(self) -> None:
        lines = _source_markdown(
            {
                "path": "docs/source.md",
                "line_start": 1,
                "line_end": 3,
                "heading_path": ["Example"],
                "section_id": "sec-example",
                "content_sha256": "0" * 64,
                "rationale": "Exercise nested source fences.",
                "excerpt": "Before\n```json\n{}\n```\nAfter",
            }
        )
        self.assertIn("````markdown", lines)
        self.assertEqual(lines[-2], "````")


if __name__ == "__main__":
    unittest.main()
