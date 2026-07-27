#!/usr/bin/env python3
"""Render human-readable roadmap views and per-change packets from canonical JSON."""

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from validate_roadmap import (
    _canonical_digest,
    load_json,
    operation_target,
    requirement_operation_digest,
    requirement_seed_digest,
    validate_roadmap,
    write_json,
)


def _hash_json(value: Any) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _maps(source_index: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    documents: Dict[str, Any] = {}
    sections: Dict[str, Any] = {}
    for document in source_index.get("documents", []):
        documents[document["doc_id"]] = document
        for section in document.get("sections", []):
            sections[section["section_id"]] = (document, section)
    return documents, sections


def _bullet_lines(values: Any, empty: str = "None") -> List[str]:
    if not isinstance(values, list) or not values:
        return ["- {}".format(empty)]
    return ["- {}".format(value) for value in values]


def _ref_lines(
    refs: Any, sections: Dict[str, Tuple[Dict[str, Any], Dict[str, Any]]]
) -> List[str]:
    lines: List[str] = []
    for ref in refs if isinstance(refs, list) else []:
        entry = sections.get(ref.get("section_id"))
        if not entry:
            lines.append("- UNRESOLVED `{}`".format(ref.get("section_id", "?")))
            continue
        document, section = entry
        heading = " > ".join(section["heading_path"])
        lines.extend(
            [
                "- `{}` lines {}-{} — **{}**".format(
                    document["path"],
                    section["line_start"],
                    section["line_end"],
                    heading,
                ),
                "  - section: `{}`".format(section["section_id"]),
                "  - digest: `{}`".format(section["content_sha256"]),
                "  - anchors: {} … {}".format(
                    json.dumps(section.get("start_anchor", ""), ensure_ascii=False),
                    json.dumps(section.get("end_anchor", ""), ensure_ascii=False),
                ),
                "  - why: {}".format(ref.get("rationale", "")),
            ]
        )
    return lines or ["- No source references"]


def _source_contract_lines(
    contract: Dict[str, Any],
    sections: Dict[str, Tuple[Dict[str, Any], Dict[str, Any]]],
    heading_level: int = 4,
) -> List[str]:
    prefix = "#" * heading_level
    lines: List[str] = []
    for title, key in (
        ("Must Read", "must_read"),
        ("Related Read", "related_read"),
        (
            "Negative and Deferred Read",
            "negative_and_deferred_read",
        ),
    ):
        lines.extend(["{} {}".format(prefix, title), ""])
        lines.extend(_ref_lines(contract[key], sections))
        lines.append("")
    lines.extend(["{} Resolution Notes".format(prefix), ""])
    lines.extend(_bullet_lines(contract["resolution_notes"]))
    return lines


def _dependency_path(
    roadmap: Dict[str, Any], start: str, target: str
) -> List[str]:
    graph = {
        change["name"]: [
            dependency["change"]
            for dependency in change.get("depends_on", [])
            if isinstance(dependency, dict)
        ]
        for change in roadmap.get("changes", [])
        if isinstance(change, dict)
    }
    pending: List[Tuple[str, List[str]]] = [(start, [start])]
    seen: Set[str] = set()
    while pending:
        current, path = pending.pop(0)
        if current == target:
            return path
        if current in seen:
            continue
        seen.add(current)
        for dependency in graph.get(current, []):
            pending.append((dependency, path + [dependency]))
    return []


def _applicable_stage_gates(
    roadmap: Dict[str, Any], change: Dict[str, Any]
) -> List[Dict[str, Any]]:
    positions = {
        stage: index
        for index, stage in enumerate(roadmap.get("stage_order", []))
    }
    current_position = positions.get(change.get("stage"), -1)
    return [
        gate
        for gate in roadmap.get("stage_gates", [])
        if isinstance(gate, dict)
        and positions.get(gate.get("to_stage"), 10 ** 9)
        <= current_position
    ]


def _change_packet(
    roadmap: Dict[str, Any],
    change: Dict[str, Any],
    capabilities: Dict[str, Dict[str, Any]],
    enablers: Dict[str, Dict[str, Any]],
    sections: Dict[str, Tuple[Dict[str, Any], Dict[str, Any]]],
) -> Tuple[str, str]:
    packet_payload = {
        "source_set_digest": roadmap["source_set_digest"],
        "change": change,
    }
    packet_id = "packet-" + _hash_json(packet_payload)[:16]
    lines: List[str] = [
        "# Handoff Packet: {}".format(change["title"]),
        "",
        "> Generated from canonical `roadmap.json`. Do not edit this file as a second source of truth.",
        "",
        "- Packet ID: `{}`".format(packet_id),
        "- Change: `{}`".format(change["name"]),
        "- Order: `{}`".format(change["order"]),
        "- Stage: `{}`".format(change["stage"]),
        "- Source set: `{}`".format(roadmap["source_set_digest"]),
        "- Main specs protocol: `{}`".format(
            roadmap["main_specs_baseline"]["mode"]
        ),
        "- OpenSpec: `{}` / `{}`".format(
            roadmap["openspec"]["version"], roadmap["openspec"]["schema"]
        ),
        "- Main specs: `{}`; mismatch policy `{}`".format(
            roadmap["main_specs_baseline"]["mode"],
            roadmap["main_specs_baseline"]["on_mismatch"],
        ),
        "",
        "## Propose contract",
        "",
        "Before invoking `$openspec-propose`, run the freshness resolver shown at the end of this packet.",
        "Read the resolved source excerpts in proposal → specs → design → tasks order. Do not",
        "generate artifacts from this packet summary alone. Use the exact change and capability names",
        "below. Keep dependencies in this roadmap; do not invent `.openspec.yaml` dependency fields.",
        "",
        "## Intent",
        "",
        change["intent"],
        "",
        "## Dependency gates",
        "",
    ]
    dependencies = change.get("depends_on", [])
    if dependencies:
        for dependency in dependencies:
            lines.append(
                "- `{}` must reach **{}** — {}".format(
                    dependency["change"],
                    dependency["gate"],
                    "[{}] {}".format(
                        dependency["type"], dependency["rationale"]
                    ),
                )
            )
    else:
        lines.append("- None; this is a root change.")

    lines.extend(["", "## Stage gate inheritance", ""])
    applicable_gates = _applicable_stage_gates(roadmap, change)
    if applicable_gates:
        for gate in applicable_gates:
            path_to_anchor = _dependency_path(
                roadmap, change["name"], gate["after_change"]
            )
            direct = len(path_to_anchor) == 2 and any(
                isinstance(dependency, dict)
                and dependency.get("change") == gate["after_change"]
                and dependency.get("type") == "phase-gate"
                for dependency in change.get("depends_on", [])
            )
            lines.extend(
                [
                    "### `{}` — {} gate".format(
                        gate["id"], "direct" if direct else "inherited"
                    ),
                    "",
                    "- Milestone: `{}` (`{}` → `{}`)".format(
                        gate["milestone"],
                        gate["from_stage"],
                        gate["to_stage"],
                    ),
                    "- Anchor: `{}` at `outcome-verified`".format(
                        gate["after_change"]
                    ),
                    "- Dependency path: {}".format(
                        " → ".join(
                            "`{}`".format(item) for item in path_to_anchor
                        )
                    ),
                    "- Required changes: {}".format(
                        "; ".join(
                            "{}@{}".format(
                                requirement["change"],
                                requirement["gate"],
                            )
                            for requirement in gate["requirements"]
                        )
                    ),
                    "- Evidence kinds per attestation: {}".format(
                        ", ".join(gate["required_evidence"])
                    ),
                    "- Rationale: {}".format(gate["rationale"]),
                    "",
                ]
            )
    else:
        lines.append("- No stage gate applies to this change.")

    lines.extend(["", "## Capability impact contract", ""])
    for impact in change["capability_impacts"]:
        cap_id = impact["capability"]
        capability = capabilities[cap_id]
        operations = "; ".join(
            (
                "{} {} → {} ({})".format(
                    operation["op"],
                    operation["from"],
                    operation["to"],
                    operation["migration_constraint"],
                )
                if operation["op"] == "RENAMED"
                else "{} {}".format(
                    operation["op"], operation["requirement"]
                )
            )
            for operation in impact["requirement_ops"]
        )
        lines.extend(
            [
                "### `{}` — {}".format(cap_id, capability["title"]),
                "",
                "- Effect: `{}`".format(impact["capability_effect"]),
                "- Requirement operations: {}".format(operations),
                "- Expected live base: `{}` at `{}`".format(
                    impact["expected_base"]["state"],
                    impact["expected_base"]["spec_path"],
                ),
                "",
            ]
        )
        summaries = {
            summary.get("summary_sha256"): summary
            for summary in impact.get("requirement_summaries", [])
            if isinstance(summary, dict)
        }
        seeds = {
            seed.get("name"): seed
            for spec in change["artifact_brief"]["specs"]
            if spec.get("capability") == cap_id
            for seed in spec.get("requirement_seeds", [])
            if isinstance(seed, dict)
        }
        refinements = {
            refinement.get("operation_sha256"): refinement
            for refinement in impact.get("requirement_refinements", [])
            if isinstance(refinement, dict)
        }
        lines.extend(["#### Winner refinement chain", ""])
        for operation in impact["requirement_ops"]:
            operation_digest = requirement_operation_digest(
                change["name"], cap_id, operation
            )
            refinement = refinements.get(operation_digest, {})
            target = operation_target(operation)
            seed = seeds.get(target)
            summary = summaries.get(refinement.get("summary_sha256"), {})
            seed_digest = (
                requirement_seed_digest(change["name"], cap_id, seed)
                if isinstance(seed, dict)
                else None
            )
            lines.extend(
                [
                    "- `{}` → `{}` → `{}`".format(
                        refinement.get("summary_sha256", "missing-source"),
                        operation_digest,
                        seed_digest or "no-seed",
                    ),
                    "  - `{}` / `{}`: {}".format(
                        refinement.get("kind", "unknown"),
                        operation["op"],
                        summary.get(
                            "summary",
                            "preserved legacy operation slot",
                        ),
                    ),
                    "  - Why: {}".format(
                        refinement.get("rationale", "")
                    ),
                ]
            )
        lines.append("")
    if change.get("sizing_exception"):
        lines.extend(
            [
                "## Sizing exception",
                "",
                change["sizing_exception"]["rationale"],
                "",
                "Validation strategy:",
                "",
            ]
        )
        lines.extend(
            _bullet_lines(
                change["sizing_exception"]["validation_strategy"]
            )
        )

    lines.extend(["", "## Scope", "", "### In", ""])
    lines.extend(_bullet_lines(change["scope"].get("in")))
    lines.extend(["", "### Out", ""])
    lines.extend(_bullet_lines(change["scope"].get("out")))

    lines.extend(["", "## Embedded enablers", ""])
    if change.get("enablers"):
        for enabler_id in change["enablers"]:
            enabler = enablers[enabler_id]
            lines.append(
                "- `{}` — {}: {}".format(
                    enabler_id, enabler["title"], enabler["outcome"]
                )
            )
    else:
        lines.append("- None")

    brief = change["artifact_brief"]
    lines.extend(["", "## Artifact source packet", "", "### 1. Proposal", ""])
    lines.extend(_bullet_lines(brief["proposal"].get("must_state"), "No extra directives"))
    lines.extend([""])
    lines.extend(
        _source_contract_lines(
            brief["proposal"]["source_contract"], sections
        )
    )

    lines.extend(["", "### 2. Specs", ""])
    for spec in brief["specs"]:
        lines.extend(
            [
                "#### Capability `{}`".format(spec["capability"]),
                "",
                "Requirement seeds are obligations, not prewritten requirements:",
                "",
            ]
        )
        for seed in spec["requirement_seeds"]:
            lines.extend(
                [
                    "- **{}**: {}".format(seed["name"], seed["behavior"]),
                    "  - Scenario obligations: {}".format(
                        "; ".join(seed["scenario_obligations"])
                    ),
                    "  - Direct evidence:",
                ]
            )
            lines.extend(
                [
                    "    {}".format(line)
                    for line in _ref_lines(seed["source_refs"], sections)
                ]
            )
        lines.append("")
        lines.extend(
            _source_contract_lines(
                spec["source_contract"], sections, heading_level=5
            )
        )

    lines.extend(["", "### 3. Design", ""])
    lines.extend(_bullet_lines(brief["design"].get("decisions"), "No extra directives"))
    lines.extend([""])
    lines.extend(
        _source_contract_lines(brief["design"]["source_contract"], sections)
    )

    lines.extend(["", "### 4. Tasks", ""])
    lines.extend(_bullet_lines(brief["tasks"].get("acceptance"), "No extra directives"))
    lines.extend([""])
    lines.extend(
        _source_contract_lines(brief["tasks"]["source_contract"], sections)
    )

    lines.extend(["", "## Verification", ""])
    lines.extend(_bullet_lines(change.get("verification")))
    lines.extend(["", "## Risks", ""])
    lines.extend(_bullet_lines(change.get("risks")))
    lines.extend(["", "## Open questions", ""])
    lines.extend(_bullet_lines(change.get("open_questions")))

    lines.extend(
        [
            "",
            "## Freshness resolver",
            "",
            "Run from the project repository, replacing `<skill-dir>` and `<output-dir>` with actual paths:",
            "",
            "```bash",
            "python3 <skill-dir>/scripts/resolve_packet.py \\",
            "  --root . \\",
            "  --roadmap <output-dir>/roadmap.json \\",
            "  --index <output-dir>/source-index.json \\",
            "  --change {} \\".format(change["name"]),
        ]
    )
    for gate in applicable_gates:
        lines.append(
            "  --gate-state <gate-state-dir>/{}.json \\".format(
                gate["id"]
            )
        )
    lines.extend(
        [
            "  --format markdown",
            "```",
            "",
            "Any non-zero exit is a freshness, live-spec, or phase-gate failure. Stop before propose.",
            "After artifacts are generated, run:",
            "",
            "```bash",
            "openspec validate {} --strict --json".format(change["name"]),
            "```",
            "",
        ]
    )
    return packet_id, "\n".join(lines)


def _roadmap_markdown(
    roadmap: Dict[str, Any],
    capabilities: Dict[str, Dict[str, Any]],
    enablers: Dict[str, Dict[str, Any]],
) -> str:
    lines = [
        "# {}".format(roadmap["title"]),
        "",
        "- Roadmap: `{}`".format(roadmap["roadmap_id"]),
        "- Selected lens: `{}`".format(roadmap["lens"]),
        "- Planning profile: `{}`".format(roadmap["planning_profile"]),
        "- Stage order: {}".format(" → ".join(roadmap["stage_order"])),
        "- OpenSpec: `{}` / `{}`".format(
            roadmap["openspec"]["version"], roadmap["openspec"]["schema"]
        ),
        "- Source set: `{}`".format(roadmap["source_set_digest"]),
        "- Skill: `{}` commit `{}` tree `{}`".format(
            roadmap["skill_provenance"]["name"],
            roadmap["skill_provenance"]["nested_repo_commit"],
            roadmap["skill_provenance"]["skill_tree_sha256"],
        ),
        "",
        "## Source authority",
        "",
    ]
    for item in sorted(roadmap["source_authority"], key=lambda value: value["rank"]):
        lines.append(
            "{}. `{}` — **{}**: {}".format(
                item["rank"], item["doc_id"], item["scope"], item["rationale"]
            )
        )

    lines.extend(["", "## Capability atlas", ""])
    for cap_id, capability in sorted(capabilities.items()):
        lines.extend(
            [
                "### `{}` — {}".format(cap_id, capability["title"]),
                "",
                capability["purpose"],
                "",
                "- Lifecycle: `{}`".format(capability["lifecycle"]),
                "- Introduced by: `{}`".format(capability.get("introduced_by")),
                "- Includes: {}".format("; ".join(capability["includes"])),
                "- Excludes: {}".format("; ".join(capability["excludes"])),
                "",
            ]
        )

    lines.extend(["## Stage gates", ""])
    if roadmap.get("stage_gates"):
        for gate in roadmap["stage_gates"]:
            target_changes = [
                change
                for change in roadmap["changes"]
                if change["stage"] == gate["to_stage"]
            ]
            direct_roots: List[str] = []
            inherited: List[str] = []
            for target_change in target_changes:
                path = _dependency_path(
                    roadmap,
                    target_change["name"],
                    gate["after_change"],
                )
                if len(path) == 2 and any(
                    dependency.get("change") == gate["after_change"]
                    and dependency.get("type") == "phase-gate"
                    for dependency in target_change.get("depends_on", [])
                    if isinstance(dependency, dict)
                ):
                    direct_roots.append(target_change["name"])
                else:
                    inherited.append(
                        "{} ({})".format(
                            target_change["name"],
                            " → ".join(path),
                        )
                    )
            lines.extend(
                [
                    "### `{}` — `{}` → `{}`".format(
                        gate["id"],
                        gate["from_stage"],
                        gate["to_stage"],
                    ),
                    "",
                    "- Milestone: `{}`".format(gate["milestone"]),
                    "- Anchor: `{}` / `outcome-verified`".format(
                        gate["after_change"]
                    ),
                    "- Direct target-stage roots: {}".format(
                        ", ".join(direct_roots) or "none"
                    ),
                    "- Inherited target-stage paths: {}".format(
                        "; ".join(inherited) or "none"
                    ),
                    "- Complete milestone requirements: {}".format(
                        "; ".join(
                            "{}@{}".format(
                                requirement["change"],
                                requirement["gate"],
                            )
                            for requirement in gate["requirements"]
                        )
                    ),
                    "- Required evidence: {}".format(
                        ", ".join(gate["required_evidence"])
                    ),
                    "- Rationale: {}".format(gate["rationale"]),
                    "",
                ]
            )
    else:
        lines.extend(["- None", ""])

    lines.extend(["## Change sequence", ""])
    for change in sorted(roadmap["changes"], key=lambda value: value["order"]):
        dependencies = ", ".join(
            "{} ({} / {})".format(
                item["change"], item["type"], item["gate"]
            )
            for item in change["depends_on"]
        ) or "none"
        impacts = "; ".join(
            "{}:{}".format(
                item["capability"], item["capability_effect"]
            )
            for item in change["capability_impacts"]
        )
        lines.extend(
            [
                "### {}. `{}` — {}".format(
                    change["order"], change["name"], change["title"]
                ),
                "",
                change["intent"],
                "",
                "- Stage: `{}`".format(change["stage"]),
                "- Depends on: {}".format(dependencies),
                "- Capability impacts: {}".format(impacts),
                "- Embedded enablers: {}".format(
                    ", ".join(change["enablers"]) or "none"
                ),
                "",
            ]
        )

    lines.extend(["## Enablers", ""])
    for enabler_id, enabler in sorted(enablers.items()):
        lines.extend(
            [
                "### `{}` — {}".format(enabler_id, enabler["title"]),
                "",
                enabler["outcome"],
                "",
                "- Supports: {}".format(", ".join(enabler["supports_changes"])),
                "",
            ]
        )

    lines.extend(["## Milestones", ""])
    for milestone in roadmap["milestones"]:
        lines.extend(
            [
                "### `{}` — {}".format(milestone["id"], milestone["title"]),
                "",
                milestone["outcome"],
                "",
                "- Stage: `{}`".format(milestone["stage"]),
                "- Changes: {}".format(", ".join(milestone["changes"])),
                "",
            ]
        )

    lines.extend(["## Deferred", ""])
    if roadmap["deferred"]:
        for item in roadmap["deferred"]:
            lines.append("- `{}` — {}: {}".format(item["id"], item["title"], item["reason"]))
    else:
        lines.append("- None")
    lines.append("")
    lines.extend(["## Phase guardrails", ""])
    for guardrail in roadmap["phase_guardrails"]:
        lines.extend(
            [
                "### `{}`".format(guardrail["id"]),
                "",
                "- Current stage: `{}`".format(
                    guardrail["current_stage"]
                ),
                "- Allowed: {}".format("; ".join(guardrail["allowed"])),
                "- Deferred to `{}`: {}".format(
                    guardrail["deferred_stage"],
                    "; ".join(guardrail["deferred"]),
                ),
                "- High-risk permissions: {}".format(
                    "; ".join(guardrail["high_risk_permissions"])
                ),
            ]
        )
        fixture_policy = guardrail.get("fixture_policy")
        if isinstance(fixture_policy, dict):
            lines.append(
                "- Fixture policy: `{}` / `{}` / interactive maintenance `{}`".format(
                    fixture_policy.get("resource"),
                    fixture_policy.get("mode"),
                    fixture_policy.get("interactive_maintenance"),
                )
            )
        permission_boundary = guardrail.get("permission_boundary")
        if isinstance(permission_boundary, dict):
            lines.append(
                "- Permission boundary at `{}`: {}".format(
                    permission_boundary.get("stage"),
                    ", ".join(
                        permission_boundary.get("protected_operations", [])
                    ),
                )
            )
        lines.append("")
    return "\n".join(lines)


def _collect_ref_ids(value: Any, result: Set[str]) -> None:
    if isinstance(value, dict):
        if isinstance(value.get("section_id"), str):
            result.add(value["section_id"])
        for nested in value.values():
            _collect_ref_ids(nested, result)
    elif isinstance(value, list):
        for nested in value:
            _collect_ref_ids(nested, result)


def _coverage_markdown(
    roadmap: Dict[str, Any], source_index: Dict[str, Any]
) -> str:
    used: Set[str] = set()
    _collect_ref_ids(roadmap, used)
    assignments = {
        item["section_id"]: item for item in roadmap["coverage"]["assignments"]
    }
    counts = {
        classification: sum(
            item["classification"] == classification
            for item in assignments.values()
        )
        for classification in (
            "required",
            "related",
            "deferred",
            "unassigned",
        )
    }
    lines = [
        "# Source Coverage",
        "",
        "- Referenced sections: `{}`".format(len(used)),
        "- Required sections: `{}`".format(counts["required"]),
        "- Related sections: `{}`".format(counts["related"]),
        "- Deferred sections: `{}`".format(counts["deferred"]),
        "- Unassigned sections: `{}`".format(counts["unassigned"]),
        "",
        "| Assignment | Capabilities | Source section | Location |",
        "| --- | --- | --- | --- |",
    ]
    for document in source_index["documents"]:
        for section in document["sections"]:
            section_id = section["section_id"]
            assignment = assignments[section_id]
            status = assignment["classification"]
            if section_id in used:
                status += ", referenced"
            lines.append(
                "| {} | {} | `{}` {} | `{}`:{}-{} |".format(
                    status,
                    ", ".join(assignment["capabilities"]) or "—",
                    section_id,
                    " > ".join(section["heading_path"]),
                    document["path"],
                    section["line_start"],
                    section["line_end"],
                )
            )
    lines.extend(["", "## Notes", ""])
    lines.extend(_bullet_lines(roadmap["coverage"].get("notes"), "None"))
    lines.append("")
    return "\n".join(lines)


def _copy_if_needed(source: Path, destination: Path) -> None:
    if source.resolve() == destination.resolve():
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(str(source), str(destination))


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _previous_manifest(output: Path) -> Dict[str, Any]:
    path = output / "render-manifest.json"
    if not path.is_file():
        return {}
    try:
        manifest = load_json(path)
    except (OSError, ValueError, json.JSONDecodeError):
        return {}
    if manifest.get("kind") != "roadmap-render-manifest":
        return {}
    return manifest


def _safe_generated_path(output: Path, relative: Any) -> Optional[Path]:
    if not isinstance(relative, str) or not relative:
        return None
    relative_path = Path(relative)
    if relative_path.is_absolute() or ".." in relative_path.parts:
        return None
    root = Path(os.path.abspath(os.fspath(output)))
    candidate = root / relative_path
    current = root
    for part in relative_path.parts[:-1]:
        try:
            metadata = current.lstat()
        except OSError:
            return None
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(
            metadata.st_mode
        ):
            return None
        current = current / part
    try:
        metadata = current.lstat()
    except OSError:
        return None
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        return None
    return candidate


def _unlink_owned_regular_file(path: Path, expected_sha: str) -> bool:
    no_follow = getattr(os, "O_NOFOLLOW", 0)
    if not no_follow:
        return False
    directory_flags = os.O_RDONLY | no_follow | getattr(
        os, "O_DIRECTORY", 0
    )
    file_flags = os.O_RDONLY | no_follow
    parent_fd: Optional[int] = None
    file_fd: Optional[int] = None
    try:
        parent_fd = os.open(path.parent, directory_flags)
        file_fd = os.open(path.name, file_flags, dir_fd=parent_fd)
        opened = os.fstat(file_fd)
        if not stat.S_ISREG(opened.st_mode):
            return False
        digest = hashlib.sha256()
        while True:
            chunk = os.read(file_fd, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
        if digest.hexdigest() != expected_sha:
            return False
        lexical = os.stat(
            path.name, dir_fd=parent_fd, follow_symlinks=False
        )
        if (
            not stat.S_ISREG(lexical.st_mode)
            or lexical.st_dev != opened.st_dev
            or lexical.st_ino != opened.st_ino
        ):
            return False
        os.unlink(path.name, dir_fd=parent_fd)
        return True
    except OSError:
        return False
    finally:
        if file_fd is not None:
            os.close(file_fd)
        if parent_fd is not None:
            os.close(parent_fd)


def _remove_stale_generated_files(
    output: Path,
    previous: Dict[str, Any],
    current_paths: Set[str],
) -> None:
    records = previous.get("generated_files")
    if not isinstance(records, list):
        return
    for record in records:
        if not isinstance(record, dict):
            continue
        relative = record.get("path")
        expected_sha = record.get("sha256")
        if relative in current_paths or not re.fullmatch(
            r"[0-9a-f]{64}", expected_sha if isinstance(expected_sha, str) else ""
        ):
            continue
        path = _safe_generated_path(output, relative)
        if path is not None:
            _unlink_owned_regular_file(path, expected_sha)


def render(
    roadmap_path: Path,
    index_path: Path,
    output: Path,
    allow_warnings: bool = False,
) -> Dict[str, Any]:
    roadmap = load_json(roadmap_path)
    source_index = load_json(index_path)
    report = validate_roadmap(roadmap, source_index, strict=not allow_warnings)
    if not report["valid"]:
        raise ValueError(
            "roadmap validation failed: {}".format(json.dumps(report["summary"]))
        )

    previous_manifest = _previous_manifest(output)
    output.mkdir(parents=True, exist_ok=True)
    packets_dir = output / "packets"
    packets_dir.mkdir(parents=True, exist_ok=True)
    _copy_if_needed(roadmap_path, output / "roadmap.json")
    _copy_if_needed(index_path, output / "source-index.json")

    _, sections = _maps(source_index)
    capabilities = {item["id"]: item for item in roadmap["capabilities"]}
    enablers = {item["id"]: item for item in roadmap["enablers"]}
    (output / "roadmap.md").write_text(
        _roadmap_markdown(roadmap, capabilities, enablers), encoding="utf-8"
    )
    (output / "coverage.md").write_text(
        _coverage_markdown(roadmap, source_index), encoding="utf-8"
    )

    packet_records: List[Dict[str, Any]] = []
    for change in sorted(roadmap["changes"], key=lambda value: value["order"]):
        packet_id, content = _change_packet(
            roadmap, change, capabilities, enablers, sections
        )
        filename = "{:02d}-{}.md".format(change["order"], change["name"])
        packet_path = packets_dir / filename
        packet_path.write_text(content, encoding="utf-8")
        packet_records.append(
            {
                "packet_id": packet_id,
                "change": change["name"],
                "path": packet_path.relative_to(output).as_posix(),
                "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            }
        )

    selection = roadmap["selection_evidence"]
    selection_dir = output / "selection"
    selection_records: List[Dict[str, Any]] = []
    preserved_legacy = {
        record["anonymous_id"]: record
        for record in selection.get("preserved_legacy_outlines", [])
        if isinstance(record, dict)
    }
    for outline in selection["outlines"]:
        relative = Path("selection") / "outlines" / (
            outline["anonymous_id"] + ".json"
        )
        legacy_record = preserved_legacy.get(outline["anonymous_id"])
        if legacy_record is not None:
            (output / relative).parent.mkdir(
                parents=True, exist_ok=True
            )
            (output / relative).write_bytes(
                base64.b64decode(legacy_record["bytes_base64"])
            )
        else:
            write_json(output / relative, outline)
        selection_records.append(
            {
                "kind": "outline",
                "anonymous_id": outline["anonymous_id"],
                "path": relative.as_posix(),
                "sha256": hashlib.sha256(
                    (output / relative).read_bytes()
                ).hexdigest(),
            }
        )
    for validation in selection["validations"]:
        relative = Path("selection") / "validation" / (
            validation["anonymous_id"] + ".json"
        )
        write_json(output / relative, validation)
        selection_records.append(
            {
                "kind": "validation",
                "anonymous_id": validation["anonymous_id"],
                "path": relative.as_posix(),
                "sha256": hashlib.sha256(
                    (output / relative).read_bytes()
                ).hexdigest(),
            }
        )
    for forward_test in selection["forward_tests"]:
        base = (
            Path("selection")
            / "forward-tests"
            / forward_test["phase"]
            / forward_test["anonymous_id"]
            / forward_test["role"]
        )
        evidence_relative = base / "evidence.json"
        write_json(output / evidence_relative, forward_test)
        selection_records.append(
            {
                "kind": "forward-test-evidence",
                "phase": forward_test["phase"],
                "anonymous_id": forward_test["anonymous_id"],
                "role": forward_test["role"],
                "path": evidence_relative.as_posix(),
                "sha256": _sha256_file(output / evidence_relative),
            }
        )
        validation_relative = base / "validation.json"
        validation_path = output / validation_relative
        validation_path.write_text(
            forward_test["validation"]["raw_report_json"],
            encoding="utf-8",
        )
        selection_records.append(
            {
                "kind": "forward-test-validation",
                "phase": forward_test["phase"],
                "anonymous_id": forward_test["anonymous_id"],
                "role": forward_test["role"],
                "path": validation_relative.as_posix(),
                "sha256": _sha256_file(validation_path),
            }
        )
        for artifact in forward_test["artifacts"]:
            artifact_relative = (
                base / "artifacts" / Path(artifact["path"])
            )
            artifact_path = output / artifact_relative
            artifact_path.parent.mkdir(parents=True, exist_ok=True)
            artifact_path.write_text(
                artifact["content"], encoding="utf-8"
            )
            selection_records.append(
                {
                    "kind": "forward-test-artifact",
                    "phase": forward_test["phase"],
                    "anonymous_id": forward_test["anonymous_id"],
                    "role": forward_test["role"],
                    "artifact_kind": artifact["kind"],
                    "path": artifact_relative.as_posix(),
                    "sha256": _sha256_file(artifact_path),
                }
            )
    evaluation_path = selection_dir / "evaluation.json"
    write_json(evaluation_path, selection["evaluation"])
    selection_records.append(
        {
            "kind": "evaluation",
            "path": evaluation_path.relative_to(output).as_posix(),
            "sha256": hashlib.sha256(evaluation_path.read_bytes()).hexdigest(),
        }
    )
    winner_path = selection_dir / "winner.json"
    write_json(
        winner_path,
        {
            "protocol": selection["protocol"],
            "winner": selection["winner"],
            "outline_compatibility": selection[
                "outline_compatibility"
            ],
            "forward_test_evaluation": selection.get(
                "forward_test_evaluation"
            ),
            "borrow_record": selection["borrow_record"],
        },
    )
    selection_records.append(
        {
            "kind": "winner",
            "path": winner_path.relative_to(output).as_posix(),
            "sha256": hashlib.sha256(winner_path.read_bytes()).hexdigest(),
        }
    )

    generated_paths: Set[str] = {
        "roadmap.json",
        "source-index.json",
        "roadmap.md",
        "coverage.md",
    }
    generated_paths.update(record["path"] for record in packet_records)
    generated_paths.update(record["path"] for record in selection_records)
    generated_records = [
        {"path": relative, "sha256": _sha256_file(output / relative)}
        for relative in sorted(generated_paths)
    ]
    _remove_stale_generated_files(
        output, previous_manifest, generated_paths
    )
    manifest = {
        "schema_version": "1.2",
        "kind": "roadmap-render-manifest",
        "roadmap_id": roadmap["roadmap_id"],
        "roadmap_sha256": _canonical_digest(roadmap),
        "source_set_digest": roadmap["source_set_digest"],
        "skill_provenance": roadmap["skill_provenance"],
        "stage_gates": [
            {
                "id": gate["id"],
                "sha256": _canonical_digest(gate),
            }
            for gate in roadmap.get("stage_gates", [])
        ],
        "packets": packet_records,
        "selection": selection_records,
        "generated_files": generated_records,
        "source_warnings": source_index.get("warnings", []),
    }
    write_json(output / "render-manifest.json", manifest)
    return manifest


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--roadmap", required=True)
    parser.add_argument("--index", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--allow-warnings", action="store_true")
    args = parser.parse_args(argv)
    try:
        manifest = render(
            Path(args.roadmap),
            Path(args.index),
            Path(args.output),
            allow_warnings=args.allow_warnings,
        )
        print(json.dumps({"ok": True, **manifest}, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
