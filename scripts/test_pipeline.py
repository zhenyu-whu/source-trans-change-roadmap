#!/usr/bin/env python3
"""Standard-library tests for the source-roadmap packet pipeline."""

import copy
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from index_sources import (
    build_source_index,
    build_source_index_from_inputs,
)
from render_outputs import render
from resolve_packet import (
    _fresh_index,
    _resolve_main_specs,
    _source_markdown,
    resolve,
)
from validate_roadmap import (
    _canonical_digest,
    roadmap_outline_projection,
    validate_outline,
    validate_roadmap,
)


class PacketPipelineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(
            prefix="source-roadmap-test-", dir="/tmp"
        )
        self.root = Path(self.temp.name)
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
            "schema_version": "1.1",
            "kind": "openspec-change-roadmap",
            "roadmap_id": "example-roadmap",
            "title": "Example roadmap",
            "lens": "vertical-slice",
            "planning_profile": "generic",
            "stage_order": ["p0", "p1"],
            "openspec": {"version": "1.6.0", "schema": "spec-driven"},
            "main_specs_baseline": {
                "mode": "recompute-at-propose",
                "spec_root": "openspec/specs",
                "on_mismatch": "stop-and-replan",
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
                                        "behavior": "The system exposes the documented outcome.",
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

    def _refresh_selection(self, roadmap) -> None:
        winner = roadmap_outline_projection(roadmap, "A")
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
        roadmap["selection_evidence"] = {
            "protocol": "anonymous-outline-v1",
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
                "outline_sha256": _canonical_digest(winner),
                "expansion_verified": True,
            },
            "borrow_record": [],
        }

    def tearDown(self) -> None:
        self.temp.cleanup()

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
        manifest = render(roadmap_path, index_path, self.root / "out")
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
        payload = resolve(
            self.root, self.roadmap, self.index, "add-example-behavior"
        )
        self.assertTrue(payload["ok"], payload)
        seed = payload["artifacts"]["specs"][0]["requirement_seeds"][0]
        self.assertIn("observable example", seed["sources"][0]["excerpt"])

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
                    {"op": "REMOVED", "requirement": "Expose the example"},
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
            {"op": "REMOVED", "requirement": "Expose the example"},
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

    def test_retire_allows_only_removed_ops_and_no_seeds(self) -> None:
        invalid = copy.deepcopy(self.roadmap)
        capability = invalid["capabilities"][0]
        capability["lifecycle"] = "existing"
        capability["introduced_by"] = None
        impact = invalid["changes"][0]["capability_impacts"][0]
        impact["capability_effect"] = "retire"
        impact["requirement_ops"] = [
            {"op": "REMOVED", "requirement": "Expose the example"}
        ]
        impact["expected_base"]["state"] = "present"
        report = validate_roadmap(invalid, self.index, strict=False)
        codes = {issue["code"] for issue in report["issues"]}
        self.assertIn("retire-requirement-seeds", codes)
        self.assertIn("seed-without-requirement-op", codes)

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
