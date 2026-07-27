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
    load_json,
    requirement_operation_conflicts,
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


def resolve(
    root: Path,
    roadmap: Dict[str, Any],
    source_index: Dict[str, Any],
    change_name: str,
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
    return {
        "ok": True,
        "kind": "resolved-change-packet",
        "change": change_name,
        "intent": change["intent"],
        "source_set_digest": source_index["source_set_digest"],
        "warnings": source_index.get("warnings", []),
        "main_specs_snapshot": main_specs_snapshot,
        "dependency_gates": change["depends_on"],
        "capability_impacts": change["capability_impacts"],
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
        is_source_freshness = payload.get("error_type") == "freshness_failure"
        lines = [
            "# {}".format(
                "Freshness Failure"
                if is_source_freshness
                else "Main Specs Precondition Failure"
            ),
            "",
            (
                "The packet is stale. Stop and regenerate the source index and roadmap."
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
        "## Live main specs precondition",
        "",
    ]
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
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    parser.add_argument("--output")
    args = parser.parse_args(argv)

    try:
        payload = resolve(
            Path(args.root),
            load_json(Path(args.roadmap)),
            load_json(Path(args.index)),
            args.change,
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
