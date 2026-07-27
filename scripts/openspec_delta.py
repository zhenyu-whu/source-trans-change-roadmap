#!/usr/bin/env python3
"""Small deterministic parsers for OpenSpec delta and main requirement blocks."""

import re
from typing import Any, Dict, List, Tuple


_DELTA_SECTION_RE = re.compile(
    r"^## (ADDED|MODIFIED|REMOVED|RENAMED) Requirements$"
)
_REQUIREMENT_RE = re.compile(r"^### Requirement: (.+)$")
_SCENARIO_RE = re.compile(r"^#### Scenario: (.+)$")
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


def is_openspec_generated_placeholder_purpose(value: object) -> bool:
    """Recognize the exact placeholder family emitted by OpenSpec archive."""

    if not isinstance(value, str):
        return False
    normalized = " ".join(value.split())
    return bool(
        re.fullmatch(
            r"TBD\s*-\s*created by archiving change\b.+?"
            r"Update Purpose after archive\.?",
            normalized,
            re.IGNORECASE,
        )
    )


def is_placeholder_purpose(value: object) -> bool:
    """Reject placeholder-only Purpose values without banning prose mentions."""

    if not isinstance(value, str) or not value.strip():
        return True
    normalized = " ".join(value.split()).strip()
    if len(normalized) < 20 or len(re.findall(r"\b[\w'-]+\b", normalized)) < 3:
        return True
    if re.fullmatch(
        r"(?:TBD|TODO|TBA|TBC|FIXME|N/?A|NONE|PLACEHOLDER)[.!:]?",
        normalized,
        re.IGNORECASE,
    ):
        return True
    if re.match(
        r"^(?:TBD|TODO|TBA|TBC|FIXME|XXX|N/?A|PLACEHOLDER)"
        r"(?:\s*[:\-]\s*|\s+)",
        normalized,
        re.IGNORECASE,
    ):
        return True
    if re.match(
        r"^(?:template|placeholder|draft)\s*[:\-]\s*"
        r"(?:insert|add|write|replace|update|describe|complete)\b",
        normalized,
        re.IGNORECASE,
    ):
        return True
    if is_openspec_generated_placeholder_purpose(normalized):
        return True
    if re.fullmatch(
        r"(?:<|\[)\s*(?:insert|add|write|replace(?:\s+with)?)?"
        r"\s*(?:the\s+)?purpose(?:\s+(?:here|text|description))?\s*(?:>|\])",
        normalized,
        re.IGNORECASE,
    ):
        return True
    if re.fullmatch(
        r"(?:insert|add|write|replace)\s+(?:the\s+)?purpose(?:\s+here)?[.!]?",
        normalized,
        re.IGNORECASE,
    ):
        return True
    if re.fullmatch(
        r"(?:update|replace)\s+(?:the\s+)?purpose\s+after\s+archive[.!]?",
        normalized,
        re.IGNORECASE,
    ):
        return True
    return False


def _outside_fence_mask(lines: List[str]) -> List[bool]:
    """Mark Markdown lines that are not inside or on a fenced-code boundary."""

    outside: List[bool] = []
    fence_character = ""
    fence_length = 0
    for line in lines:
        if fence_character:
            outside.append(False)
            closing = re.match(
                r"^ {{0,3}}({}+)[ \t]*$".format(
                    re.escape(fence_character)
                ),
                line,
            )
            if closing and len(closing.group(1)) >= fence_length:
                fence_character = ""
                fence_length = 0
            continue
        opening = re.match(r"^ {0,3}(`{3,}|~{3,})(?:[^`~].*)?$", line)
        if opening:
            marker = opening.group(1)
            fence_character = marker[0]
            fence_length = len(marker)
            outside.append(False)
            continue
        outside.append(True)
    return outside


def _requirement_blocks(lines: List[str]) -> Tuple[List[Dict[str, Any]], List[str]]:
    blocks: List[Dict[str, Any]] = []
    errors: List[str] = []
    outside = _outside_fence_mask(lines)
    positions = [
        index
        for index, line in enumerate(lines)
        if outside[index] and _REQUIREMENT_RE.match(line)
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
        block_outside = outside[start + 1 : end]
        scenario_positions = [
            index
            for index, line in enumerate(block_lines)
            if block_outside[index] and _SCENARIO_RE.match(line)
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
                "_unfenced_body": "\n".join(
                    line
                    for line_index, line in enumerate(
                        block_lines[:body_end]
                    )
                    if block_outside[line_index]
                ).strip(),
                "_unfenced_body_lines": [
                    line
                    for line_index, line in enumerate(
                        block_lines[:body_end]
                    )
                    if block_outside[line_index]
                ],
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
    outside = _outside_fence_mask(lines)
    section_starts: List[Tuple[int, str]] = []
    errors: List[str] = []
    seen_sections = set()
    for index, line in enumerate(lines):
        if not outside[index]:
            continue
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
        body_outside = outside[start + 1 : end]
        if operation in {"ADDED", "MODIFIED"}:
            blocks, block_errors = _requirement_blocks(body_lines)
            for block in blocks:
                block.pop("_unfenced_body", None)
                block.pop("_unfenced_body_lines", None)
            result[operation].extend(blocks)
            result["errors"].extend(block_errors)
        elif operation == "REMOVED":
            blocks, block_errors = _requirement_blocks(body_lines)
            if not blocks and any(line.strip() for line in body_lines):
                block_errors.append(
                    "REMOVED must use Requirement blocks with Reason/Migration"
                )
            for block in blocks:
                reason_matches = [
                    match.group(1)
                    for line in block["_unfenced_body_lines"]
                    for match in [
                        re.fullmatch(
                            r"\*\*Reason\*\*:[ \t]*(\S.*?)"
                            r"[ \t]*",
                            line,
                        )
                    ]
                    if match is not None
                ]
                migration_matches = [
                    match.group(1)
                    for line in block["_unfenced_body_lines"]
                    for match in [
                        re.fullmatch(
                            r"\*\*Migration\*\*:[ \t]*(\S.*?)"
                            r"[ \t]*",
                            line,
                        )
                    ]
                    if match is not None
                ]
                block.pop("_unfenced_body", None)
                block.pop("_unfenced_body_lines", None)
                block["reason"] = (
                    reason_matches[0] if len(reason_matches) == 1 else ""
                )
                block["migration"] = (
                    migration_matches[0]
                    if len(migration_matches) == 1
                    else ""
                )
                if (
                    len(reason_matches) != 1
                    or len(migration_matches) != 1
                ):
                    block_errors.append(
                        "REMOVED '{}' requires exactly one non-empty Reason and Migration before its first Scenario".format(
                            block["name"]
                        )
                    )
            result[operation].extend(blocks)
            result["errors"].extend(block_errors)
        else:
            pending_from = None
            for line_index, line in enumerate(body_lines):
                if not body_outside[line_index]:
                    continue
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
    outside = _outside_fence_mask(lines)
    title_matches = [
        match.group(1).strip()
        for index, line in enumerate(lines)
        if outside[index]
        for match in [re.match(r"^# (.+)$", line)]
        if match
    ]
    if len(title_matches) != 1:
        errors.append("main spec must contain exactly one level-1 title")
    sections = []
    section_positions = [
        (index, match.group(1).strip())
        for index, line in enumerate(lines)
        if outside[index]
        for match in [re.match(r"^## (.+)$", line)]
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
                "start_line": start,
                "end_line": end,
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
        lines[
            requirement_sections[0]["start_line"] + 1 :
            requirement_sections[0]["end_line"]
        ]
        if requirement_sections
        else []
    )
    blocks, block_errors = _requirement_blocks(requirement_lines)
    requirement_spans: List[Dict[str, Any]] = []
    if requirement_sections:
        requirement_section = requirement_sections[0]
        requirement_outside = _outside_fence_mask(requirement_lines)
        requirement_positions = [
            index
            for index, line in enumerate(requirement_lines)
            if requirement_outside[index]
            and _REQUIREMENT_RE.match(line)
        ]
        for position_index, start in enumerate(requirement_positions):
            end = (
                requirement_positions[position_index + 1]
                if position_index + 1 < len(requirement_positions)
                else len(requirement_lines)
            )
            match = _REQUIREMENT_RE.match(requirement_lines[start])
            assert match is not None
            requirement_spans.append(
                {
                    "name": match.group(1).strip(),
                    "start_line": (
                        requirement_section["start_line"]
                        + 1
                        + start
                    ),
                    "end_line": (
                        requirement_section["start_line"]
                        + 1
                        + end
                    ),
                }
            )
    for block in blocks:
        block.pop("_unfenced_body", None)
        block.pop("_unfenced_body_lines", None)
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
        "spans": {
            "sections": [
                {
                    "title": section["title"],
                    "start_line": section["start_line"],
                    "end_line": section["end_line"],
                }
                for section in sections
            ],
            "requirements": requirement_spans,
        },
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
