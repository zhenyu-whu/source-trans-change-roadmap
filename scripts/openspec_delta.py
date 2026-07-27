#!/usr/bin/env python3
"""Small deterministic parsers for OpenSpec delta and main requirement blocks."""

import re
from typing import Any, Dict, List, Tuple


_DELTA_SECTION_RE = re.compile(
    r"^##\s+(ADDED|MODIFIED|REMOVED|RENAMED)\s+Requirements\s*$"
)
_REQUIREMENT_RE = re.compile(r"^### Requirement:\s*(.+?)\s*$")
_SCENARIO_RE = re.compile(r"^#### Scenario:\s*(.+?)\s*$")
_RENAME_FROM_RE = re.compile(
    r"^\s*-?\s*FROM:\s*`?### Requirement:\s*(.+?)`?\s*$"
)
_RENAME_TO_RE = re.compile(
    r"^\s*-?\s*TO:\s*`?### Requirement:\s*(.+?)`?\s*$"
)


def normalize_contract_text(value: str) -> str:
    """Normalize the behavior contract while retaining punctuation/word order."""

    return " ".join(value.replace("`", "").split())


def normalize_markdown_block(value: str) -> str:
    """Normalize line endings/trailing whitespace without folding paragraphs."""

    lines = value.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).strip() + "\n"


def _requirement_blocks(lines: List[str]) -> Tuple[List[Dict[str, Any]], List[str]]:
    blocks: List[Dict[str, Any]] = []
    errors: List[str] = []
    positions = [
        index for index, line in enumerate(lines) if _REQUIREMENT_RE.match(line)
    ]
    for position_index, start in enumerate(positions):
        match = _REQUIREMENT_RE.match(lines[start])
        assert match is not None
        name = match.group(1)
        end = (
            positions[position_index + 1]
            if position_index + 1 < len(positions)
            else len(lines)
        )
        block_lines = lines[start + 1 : end]
        scenario_positions = [
            index
            for index, line in enumerate(block_lines)
            if _SCENARIO_RE.match(line)
        ]
        body_end = scenario_positions[0] if scenario_positions else len(block_lines)
        body = "\n".join(block_lines[:body_end]).strip()
        scenarios = []
        for scenario_position in scenario_positions:
            scenario_match = _SCENARIO_RE.match(
                block_lines[scenario_position]
            )
            assert scenario_match is not None
            scenarios.append(scenario_match.group(1))
        if name != name.strip() or not name.strip():
            errors.append("requirement name must be trimmed non-empty text")
        blocks.append(
            {
                "name": name.strip(),
                "body": body,
                "scenarios": scenarios,
                "raw": normalize_markdown_block(
                    "\n".join(lines[start:end])
                ),
            }
        )
    return blocks, errors


def parse_delta_spec(content: str) -> Dict[str, Any]:
    """Parse the four OpenSpec delta sections with duplicate diagnostics."""

    lines = content.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    section_starts: List[Tuple[int, str]] = []
    errors: List[str] = []
    seen_sections = set()
    for index, line in enumerate(lines):
        match = _DELTA_SECTION_RE.match(line)
        if not match:
            continue
        operation = match.group(1)
        if operation in seen_sections:
            errors.append("duplicate {} Requirements section".format(operation))
        seen_sections.add(operation)
        section_starts.append((index, operation))
    result: Dict[str, Any] = {
        "ADDED": [],
        "MODIFIED": [],
        "REMOVED": [],
        "RENAMED": [],
        "sections": sorted(seen_sections),
        "errors": errors,
    }
    for section_index, (start, operation) in enumerate(section_starts):
        end = (
            section_starts[section_index + 1][0]
            if section_index + 1 < len(section_starts)
            else len(lines)
        )
        body_lines = lines[start + 1 : end]
        if operation in {"ADDED", "MODIFIED"}:
            blocks, block_errors = _requirement_blocks(body_lines)
            result[operation].extend(blocks)
            result["errors"].extend(block_errors)
        elif operation == "REMOVED":
            blocks, block_errors = _requirement_blocks(body_lines)
            if not blocks and any(line.strip() for line in body_lines):
                block_errors.append(
                    "REMOVED must use Requirement blocks with Reason/Migration"
                )
            for block in blocks:
                reason_match = re.search(
                    r"(?mi)^\s*\*\*Reason\*\*:\s*(\S.*?)\s*$",
                    block["body"],
                )
                migration_match = re.search(
                    r"(?mi)^\s*\*\*Migration\*\*:\s*(\S.*?)\s*$",
                    block["body"],
                )
                block["reason"] = (
                    reason_match.group(1) if reason_match else ""
                )
                block["migration"] = (
                    migration_match.group(1) if migration_match else ""
                )
                if not block["reason"] or not block["migration"]:
                    block_errors.append(
                        "REMOVED '{}' requires non-empty Reason and Migration".format(
                            block["name"]
                        )
                    )
            result[operation].extend(blocks)
            result["errors"].extend(block_errors)
        else:
            pending_from = None
            for line in body_lines:
                from_match = _RENAME_FROM_RE.match(line)
                to_match = _RENAME_TO_RE.match(line)
                if from_match:
                    if pending_from is not None:
                        result["errors"].append(
                            "RENAMED FROM must be followed by exactly one TO"
                        )
                    pending_from = from_match.group(1).strip()
                elif to_match:
                    if pending_from is None:
                        result["errors"].append(
                            "RENAMED TO is missing its preceding FROM"
                        )
                    else:
                        result["RENAMED"].append(
                            {
                                "from": pending_from,
                                "to": to_match.group(1).strip(),
                            }
                        )
                        pending_from = None
            if pending_from is not None:
                result["errors"].append(
                    "RENAMED FROM must be followed by exactly one TO"
                )
    if not section_starts:
        result["errors"].append("delta spec has no operation section")
    for operation in ("ADDED", "MODIFIED", "REMOVED", "RENAMED"):
        identities = [
            (
                item["name"]
                if operation != "RENAMED"
                else (item["from"], item["to"])
            )
            for item in result[operation]
        ]
        if len(identities) != len(set(identities)):
            result["errors"].append(
                "{} contains duplicate requirement operations".format(
                    operation
                )
            )
    return result


def parse_main_spec(content: str) -> Dict[str, Any]:
    """Parse all canonical requirement blocks from one main spec."""

    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    errors: List[str] = []
    title_matches = [
        match.group(1).strip()
        for match in re.finditer(r"(?m)^#\s+(.+?)\s*$", normalized)
    ]
    if len(title_matches) != 1:
        errors.append("main spec must contain exactly one level-1 title")
    sections = []
    section_positions = [
        (index, match.group(1).strip())
        for index, line in enumerate(lines)
        for match in [re.match(r"^##\s+(.+?)\s*$", line)]
        if match
    ]
    for section_index, (start, title) in enumerate(section_positions):
        end = (
            section_positions[section_index + 1][0]
            if section_index + 1 < len(section_positions)
            else len(lines)
        )
        sections.append(
            {
                "title": title,
                "body": "\n".join(lines[start + 1 : end]).strip(),
                "raw": normalize_markdown_block(
                    "\n".join(lines[start:end])
                ),
            }
        )
    purpose_sections = [
        section for section in sections if section["title"] == "Purpose"
    ]
    requirement_sections = [
        section
        for section in sections
        if section["title"] == "Requirements"
    ]
    if len(purpose_sections) != 1:
        errors.append("main spec must contain exactly one Purpose section")
    if len(requirement_sections) != 1:
        errors.append("main spec must contain exactly one Requirements section")
    requirement_lines = (
        requirement_sections[0]["body"].split("\n")
        if requirement_sections
        else []
    )
    blocks, block_errors = _requirement_blocks(requirement_lines)
    errors.extend(block_errors)
    names = [block["name"] for block in blocks]
    if len(names) != len(set(names)):
        errors.append("main spec contains duplicate requirement headings")
    purpose = (
        purpose_sections[0]["body"].strip()
        if purpose_sections
        else ""
    )
    if not purpose:
        errors.append("main spec is missing a non-empty Purpose section")
    return {
        "title": title_matches[0] if len(title_matches) == 1 else "",
        "purpose": purpose,
        "requirements": blocks,
        "sections": sections,
        "errors": errors,
    }


def replace_main_spec_purpose(content: str, purpose: str) -> str:
    """Replace exactly one Purpose section in an archive-generated main spec."""

    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    pattern = re.compile(
        r"(?ms)(^##\s+Purpose\s*$\n)(.*?)(?=^##\s+|\Z)"
    )
    matches = list(pattern.finditer(normalized))
    if len(matches) != 1:
        raise ValueError("main spec must contain exactly one Purpose section")
    return pattern.sub(
        lambda match: match.group(1) + purpose.strip() + "\n\n",
        normalized,
        count=1,
    )
