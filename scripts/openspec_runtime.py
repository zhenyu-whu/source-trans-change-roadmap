#!/usr/bin/env python3
"""Trusted OpenSpec execution helpers shared by validation and resolution."""

import copy
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterable, List, Mapping, Sequence, Tuple

from openspec_delta import (
    is_openspec_generated_placeholder_purpose,
    is_placeholder_purpose,
    normalize_markdown_block,
    parse_delta_spec,
    parse_main_spec,
    replace_main_spec_purpose,
)
from safe_output import SafeOutputTree


NONSEMANTIC_REPORT_FIELDS = {
    "duration",
    "durationMs",
    "duration_ms",
    "root",
    "workspaceRoot",
    "workspace_root",
}
_VERSION_CACHE: Dict[str, str] = {}
_REPLAY_CACHE: Dict[
    Tuple[str, str, str, str, str], Dict[str, Any]
] = {}


class OpenSpecExecutionError(RuntimeError):
    """OpenSpec could not be executed as the fixed validation contract."""

    def __init__(
        self, message: str, result: Mapping[str, Any] = None
    ) -> None:
        super().__init__(message)
        self.result = dict(result or {})


def semantic_report(value: Any) -> Any:
    """Remove only runner-local duration/root data before report comparison."""

    if isinstance(value, dict):
        return {
            key: semantic_report(nested)
            for key, nested in value.items()
            if key not in NONSEMANTIC_REPORT_FIELDS
        }
    if isinstance(value, list):
        return [semantic_report(item) for item in value]
    return value


def _executable_identity(executable: str) -> Dict[str, Any]:
    realpath = os.path.realpath(executable)
    digest = hashlib.sha256()
    with open(realpath, "rb") as handle:
        before = os.fstat(handle.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise OpenSpecExecutionError(
                "openspec executable target is not a regular file"
            )
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
        after = os.fstat(handle.fileno())
    identity = {
        "realpath": realpath,
        "device": before.st_dev,
        "inode": before.st_ino,
        "size": before.st_size,
        "mtime_ns": before.st_mtime_ns,
        "sha256": digest.hexdigest(),
    }
    if (
        before.st_dev != after.st_dev
        or before.st_ino != after.st_ino
        or before.st_size != after.st_size
        or before.st_mtime_ns != after.st_mtime_ns
    ):
        raise OpenSpecExecutionError(
            "openspec executable changed while fingerprinting"
        )
    identity["fingerprint"] = hashlib.sha256(
        json.dumps(
            identity,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return identity


def _verified_openspec(
    expected_version: str, cwd: Path
) -> Tuple[str, Dict[str, Any], str]:
    executable = shutil.which("openspec")
    if not executable:
        raise OpenSpecExecutionError(
            "openspec CLI is unavailable; strict validation fails closed"
        )
    identity = _executable_identity(executable)
    version = _VERSION_CACHE.get(identity["fingerprint"])
    if version is None:
        try:
            process = subprocess.run(
                [executable, "--version"],
                cwd=str(cwd),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise OpenSpecExecutionError(
                "cannot execute openspec --version: {}".format(error)
            ) from error
        if process.returncode != 0:
            raise OpenSpecExecutionError(
                "openspec --version exited {}: {}".format(
                    process.returncode,
                    process.stderr.decode("utf-8", errors="replace").strip(),
                )
            )
        version = process.stdout.decode("utf-8", errors="strict").strip()
        if not version:
            raise OpenSpecExecutionError(
                "openspec --version returned an empty version"
            )
        after_identity = _executable_identity(executable)
        if after_identity != identity:
            raise OpenSpecExecutionError(
                "openspec executable changed during version verification"
            )
        _VERSION_CACHE[identity["fingerprint"]] = version
    if version != expected_version:
        raise OpenSpecExecutionError(
            "roadmap requires OpenSpec {}, installed CLI is {}".format(
                expected_version, version
            )
        )
    return executable, identity, version


def openspec_version(expected_version: str, cwd: Path) -> str:
    """Resolve the installed binary and require exact version and identity."""

    return _verified_openspec(expected_version, cwd)[2]


def run_openspec_json(
    cwd: Path,
    arguments: Sequence[str],
    expected_version: str,
) -> Dict[str, Any]:
    """Run one fixed OpenSpec JSON command and require exit zero/object stdout."""

    executable, executable_identity, version = _verified_openspec(
        expected_version, cwd
    )
    command = [executable, *arguments]
    environment = dict(os.environ)
    environment["NO_COLOR"] = "1"
    try:
        process = subprocess.run(
            command,
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=60,
            env=environment,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise OpenSpecExecutionError(
            "cannot execute {}: {}".format(" ".join(arguments), error)
        ) from error
    stdout = process.stdout.decode("utf-8", errors="replace")
    stderr = process.stderr.decode("utf-8", errors="replace")
    try:
        parsed = json.loads(stdout)
    except json.JSONDecodeError as error:
        raise OpenSpecExecutionError(
            "openspec stdout is not one JSON object: {}".format(error)
        ) from error
    if not isinstance(parsed, dict):
        raise OpenSpecExecutionError(
            "openspec JSON stdout must be an object"
        )
    result = {
        "version": version,
        "command": ["openspec", *arguments],
        "exit_code": process.returncode,
        "stdout": stdout,
        "stderr": stderr,
        "report": parsed,
        "executable_identity": executable_identity,
    }
    if _executable_identity(executable) != executable_identity:
        raise OpenSpecExecutionError(
            "openspec executable changed during command execution",
            result,
        )
    if stderr:
        raise OpenSpecExecutionError(
            "openspec {} wrote unexpected stderr: {}".format(
                " ".join(arguments), stderr[:4000]
            ),
            result,
        )
    if process.returncode != 0:
        status_codes = [
            item.get("code")
            for item in parsed.get("status", [])
            if isinstance(item, dict)
        ]
        issue_summaries = [
            issue.get("message")
            for item in parsed.get("items", [])
            if isinstance(item, dict)
            for issue in item.get("issues", [])
            if isinstance(issue, dict)
            and isinstance(issue.get("message"), str)
        ]
        raise OpenSpecExecutionError(
            "openspec {} exited {} with status codes {}; issues {}".format(
                " ".join(arguments),
                process.returncode,
                status_codes,
                issue_summaries[:10],
            ),
            result,
        )
    return result


def run_archive_with_mutation_audit(
    workspace: Path,
    change_name: str,
    expected_version: str,
) -> Dict[str, Any]:
    """Run disposable archive and preserve nonzero JSON plus tree mutation."""

    before_tree = _workspace_tree_digest(workspace)
    try:
        return run_openspec_json(
            workspace,
            ["archive", change_name, "-y", "--json"],
            expected_version,
        )
    except OpenSpecExecutionError as error:
        after_tree = _workspace_tree_digest(workspace)
        error.result.update(
            {
                "before_tree_sha256": before_tree,
                "after_tree_sha256": after_tree,
                "workspace_mutated": before_tree != after_tree,
            }
        )
        raise OpenSpecExecutionError(
            "{}; disposable replay mutation={}".format(
                error, error.result["workspace_mutated"]
            ),
            error.result,
        ) from error


def replay_forward_workspace(
    artifacts: Iterable[Mapping[str, Any]],
    artifact_set_sha256: str,
    change_name: str,
    expected_version: str,
    archive_contract: Mapping[str, Any],
) -> Dict[str, Any]:
    """Validate, archive-replay, remediate Purpose, and verify exact post-state."""

    if os.name != "posix":
        raise OpenSpecExecutionError(
            "trusted replay currently supports POSIX platforms only"
        )
    artifacts = list(artifacts)
    actual_artifact_records = []
    for artifact in artifacts:
        content = artifact.get("content")
        if not isinstance(content, str):
            raise OpenSpecExecutionError(
                "forward artifact content must be text"
            )
        content_sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
        if artifact.get("content_sha256") != content_sha:
            raise OpenSpecExecutionError(
                "forward artifact content digest mismatch"
            )
        actual_artifact_records.append(
            {
                "kind": artifact.get("kind"),
                "path": artifact.get("path"),
                "content_sha256": content_sha,
            }
        )
    actual_artifact_set = hashlib.sha256(
        json.dumps(
            sorted(
                actual_artifact_records,
                key=lambda item: (
                    str(item.get("kind", "")),
                    str(item.get("path", "")),
                ),
            ),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    if actual_artifact_set != artifact_set_sha256:
        raise OpenSpecExecutionError(
            "artifact_set_sha256 does not match the supplied workspace bytes"
        )
    contract_digest = hashlib.sha256(
        json.dumps(
            archive_contract,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    _, executable_identity, _ = _verified_openspec(
        expected_version, Path.cwd()
    )
    cache_key = (
        artifact_set_sha256,
        expected_version,
        change_name,
        contract_digest,
        executable_identity["fingerprint"],
    )
    cached = _REPLAY_CACHE.get(cache_key)
    if cached is not None:
        return copy.deepcopy(cached)
    with tempfile.TemporaryDirectory(
        prefix="source-roadmap-openspec-"
    ) as temporary:
        workspace = Path(temporary)
        with SafeOutputTree(workspace) as output:
            for artifact in artifacts:
                path = artifact.get("path")
                content = artifact.get("content")
                if not isinstance(path, str) or not isinstance(content, str):
                    raise OpenSpecExecutionError(
                        "forward artifact path/content is not materializable"
                    )
                output.write_text(path, content)
        baseline_result = run_openspec_json(
            workspace,
            ["validate", "--specs", "--strict", "--json"],
            expected_version,
        )
        change_result = run_openspec_json(
            workspace,
            ["validate", change_name, "--strict", "--json"],
            expected_version,
        )
        expected_state = expected_forward_post_state(
            artifacts, change_name, archive_contract
        )
        archive_parent = workspace / "openspec" / "changes" / "archive"
        if archive_parent.exists() and list(
            archive_parent.glob("*-{}".format(change_name))
        ):
            raise OpenSpecExecutionError(
                "archive replay target already exists before execution"
            )
        archive_result = run_archive_with_mutation_audit(
            workspace, change_name, expected_version
        )
        _verify_archive_result(
            workspace,
            artifacts,
            change_name,
            archive_result["report"],
            expected_state,
        )
        raw_archive_state = _actual_post_archive_state(
            workspace,
            expected_state,
            allow_placeholders=True,
        )
        raw_archive_state_sha = hashlib.sha256(
            json.dumps(
                raw_archive_state,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        raw_closed_world = _closed_world_spec_manifest(workspace)
        remediation_records = _remediate_introduced_purposes(
            workspace, archive_contract
        )
        post_specs_result = run_openspec_json(
            workspace,
            ["validate", "--specs", "--strict", "--json"],
            expected_version,
        )
        actual_state = _actual_post_archive_state(
            workspace, expected_state
        )
        if actual_state != expected_state:
            raise OpenSpecExecutionError(
                "post-archive main-spec state differs from the exact expected manifest"
            )
        result = {
            "version": expected_version,
            "change_validation": change_result,
            "baseline_specs_validation": baseline_result,
            "archive_validation": archive_result,
            "post_specs_validation": post_specs_result,
            "raw_archive_post_state": raw_archive_state,
            "raw_archive_post_state_sha256": raw_archive_state_sha,
            "raw_archive_closed_world": raw_closed_world,
            "raw_archive_closed_world_sha256": hashlib.sha256(
                json.dumps(
                    raw_closed_world,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest(),
            "purpose_remediation": remediation_records,
            "purpose_remediation_required": [
                record["capability"] for record in remediation_records
            ],
            "expected_post_state": expected_state,
            "expected_post_state_sha256": hashlib.sha256(
                json.dumps(
                    expected_state,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest(),
            "remediated_closed_world": _closed_world_spec_manifest(
                workspace
            ),
        }
        result["remediated_closed_world_sha256"] = hashlib.sha256(
            json.dumps(
                result["remediated_closed_world"],
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
    _REPLAY_CACHE[cache_key] = copy.deepcopy(result)
    return result


def expected_forward_post_state(
    artifacts: Sequence[Mapping[str, Any]],
    change_name: str,
    archive_contract: Mapping[str, Any],
) -> Dict[str, Any]:
    """Compute the exact post-archive manifest without trusting CLI totals."""

    return _expected_post_archive_state(
        artifacts, change_name, archive_contract
    )


def expected_forward_post_state_sha256(
    artifacts: Sequence[Mapping[str, Any]],
    change_name: str,
    archive_contract: Mapping[str, Any],
) -> str:
    return hashlib.sha256(
        json.dumps(
            expected_forward_post_state(
                artifacts, change_name, archive_contract
            ),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _artifact_capability(path: str, change_name: str, main: bool) -> str:
    if "\\" in path:
        raise OpenSpecExecutionError(
            "artifact contract paths must use POSIX '/' separators"
        )
    contract_path = PurePosixPath(path)
    if (
        contract_path.is_absolute()
        or any(part in {"", ".", ".."} for part in contract_path.parts)
    ):
        raise OpenSpecExecutionError("artifact contract path is unsafe")
    parts = contract_path.parts
    if main:
        if (
            len(parts) == 4
            and parts[:2] == ("openspec", "specs")
            and parts[-1] == "spec.md"
        ):
            return parts[2]
    elif (
        len(parts) == 6
        and parts[:3] == ("openspec", "changes", change_name)
        and parts[3] == "specs"
        and parts[-1] == "spec.md"
    ):
        return parts[4]
    raise OpenSpecExecutionError(
        "artifact has an invalid capability spec path: {}".format(path)
    )


def _rename_raw_requirement(raw: str, old: str, new: str) -> str:
    lines = raw.splitlines()
    expected = "### Requirement: {}".format(old)
    if not lines or lines[0] != expected:
        raise OpenSpecExecutionError(
            "RENAMED baseline block header does not match FROM"
        )
    lines[0] = "### Requirement: {}".format(new)
    return normalize_markdown_block("\n".join(lines))


def _expected_post_archive_state(
    artifacts: Sequence[Mapping[str, Any]],
    change_name: str,
    archive_contract: Mapping[str, Any],
) -> Dict[str, Any]:
    delta_by_capability: Dict[str, Dict[str, Any]] = {}
    main_by_capability: Dict[str, Dict[str, Any]] = {}
    for artifact in artifacts:
        if artifact.get("kind") not in {"delta-spec", "main-spec"}:
            continue
        path = str(artifact.get("path"))
        capability = _artifact_capability(
            path, change_name, artifact.get("kind") == "main-spec"
        )
        parsed = (
            parse_main_spec(str(artifact.get("content", "")))
            if artifact.get("kind") == "main-spec"
            else parse_delta_spec(str(artifact.get("content", "")))
        )
        if parsed.get("errors"):
            raise OpenSpecExecutionError(
                "{} parse errors: {}".format(
                    path, "; ".join(parsed["errors"])
                )
            )
        if artifact.get("kind") == "main-spec":
            main_by_capability[capability] = parsed
        else:
            delta_by_capability[capability] = parsed
    purpose_seeds = archive_contract.get("purpose_seeds")
    effects = archive_contract.get("capability_effects")
    if not isinstance(purpose_seeds, dict) or not isinstance(effects, dict):
        raise OpenSpecExecutionError(
            "archive contract requires purpose_seeds and capability_effects"
        )
    state: Dict[str, Any] = {
        "spec_paths": [
            "openspec/specs/{}/spec.md".format(capability)
            for capability in delta_by_capability
        ],
        "capabilities": {},
    }
    state["spec_paths"].sort()
    for capability, delta in sorted(delta_by_capability.items()):
        baseline = main_by_capability.get(capability)
        requirements = {
            item["name"]: item["raw"]
            for item in (
                baseline.get("requirements", []) if baseline else []
            )
        }
        order = [
            item["name"]
            for item in (
                baseline.get("requirements", []) if baseline else []
            )
        ]
        for rename in delta["RENAMED"]:
            old = rename["from"]
            new = rename["to"]
            if old not in requirements or new in requirements:
                raise OpenSpecExecutionError(
                    "RENAMED expected state cannot apply {} -> {}".format(
                        old, new
                    )
                )
            renamed_raw = _rename_raw_requirement(
                requirements.pop(old), old, new
            )
            order.remove(old)
            requirements[new] = renamed_raw
            order.append(new)
        for removed in delta["REMOVED"]:
            name = removed["name"]
            if name not in requirements:
                raise OpenSpecExecutionError(
                    "REMOVED would be a no-op for '{}'".format(name)
                )
            requirements.pop(name)
            order.remove(name)
        for modified in delta["MODIFIED"]:
            name = modified["name"]
            if name not in requirements:
                raise OpenSpecExecutionError(
                    "MODIFIED target '{}' is absent".format(name)
                )
            requirements[name] = modified["raw"]
        for added in delta["ADDED"]:
            name = added["name"]
            if name in requirements:
                raise OpenSpecExecutionError(
                    "ADDED target '{}' already exists".format(name)
                )
            requirements[name] = added["raw"]
            order.append(name)
        purpose = (
            str(purpose_seeds.get(capability, "")).strip()
            if effects.get(capability) == "introduce"
            else str(baseline.get("purpose", "")).strip()
            if baseline
            else ""
        )
        if is_placeholder_purpose(purpose):
            raise OpenSpecExecutionError(
                "capability '{}' lacks a non-placeholder Purpose seed".format(
                    capability
                )
            )
        state["capabilities"][capability] = {
            "title": (
                baseline.get("title")
                if baseline
                else "{} Specification".format(capability)
            ),
            "purpose": purpose,
            "requirement_order": order,
            "requirements": requirements,
            "extra_sections": [
                {
                    "title": section["title"],
                    "raw": section["raw"],
                }
                for section in (
                    baseline.get("sections", []) if baseline else []
                )
                if section["title"] not in {"Purpose", "Requirements"}
            ],
        }
    return state


def _verify_archive_result(
    workspace: Path,
    artifacts: Sequence[Mapping[str, Any]],
    change_name: str,
    report: Mapping[str, Any],
    expected_state: Mapping[str, Any],
) -> None:
    archive = report.get("archive")
    if (
        not isinstance(archive, dict)
        or archive.get("change") != change_name
        or archive.get("specsUpdated") is not True
    ):
        raise OpenSpecExecutionError(
            "archive JSON does not prove the target change updated specs"
        )
    if any(
        isinstance(item, dict) and item.get("severity") == "error"
        for item in report.get("status", [])
        if isinstance(report.get("status"), list)
    ):
        raise OpenSpecExecutionError("archive JSON contains an error status")
    archive_parent = workspace / "openspec" / "changes" / "archive"
    matches = list(archive_parent.glob("*-{}".format(change_name)))
    if len(matches) != 1 or not matches[0].is_dir():
        raise OpenSpecExecutionError(
            "archive replay must create exactly one dated archive directory"
        )
    active = workspace / "openspec" / "changes" / change_name
    if active.exists():
        raise OpenSpecExecutionError(
            "active change still exists after archive replay"
        )
    archived = matches[0]
    for artifact in artifacts:
        path = str(artifact.get("path"))
        prefix = "openspec/changes/{}/".format(change_name)
        if not path.startswith(prefix):
            continue
        archived_relative = path[len(prefix) :]
        target = archived / archived_relative
        if (
            not target.is_file()
            or hashlib.sha256(target.read_bytes()).hexdigest()
            != hashlib.sha256(
                str(artifact.get("content", "")).encode("utf-8")
            ).hexdigest()
        ):
            raise OpenSpecExecutionError(
                "archived artifact bytes differ for {}".format(path)
            )
    expected_totals = {
        "added": 0,
        "modified": 0,
        "removed": 0,
        "renamed": 0,
    }
    for artifact in artifacts:
        if artifact.get("kind") != "delta-spec":
            continue
        parsed = parse_delta_spec(str(artifact.get("content", "")))
        for operation in ("ADDED", "MODIFIED", "REMOVED", "RENAMED"):
            expected_totals[operation.lower()] += len(parsed[operation])
    if archive.get("totals") != expected_totals:
        raise OpenSpecExecutionError(
            "archive totals differ from parsed operation counts"
        )


def _remediate_introduced_purposes(
    workspace: Path, archive_contract: Mapping[str, Any]
) -> Sequence[Dict[str, str]]:
    effects = archive_contract["capability_effects"]
    seeds = archive_contract["purpose_seeds"]
    remediated: List[Dict[str, str]] = []
    with SafeOutputTree(workspace) as output:
        for capability, effect in sorted(effects.items()):
            if effect != "introduce":
                continue
            relative = "openspec/specs/{}/spec.md".format(capability)
            raw = output.read_bytes(relative).decode("utf-8")
            parsed = parse_main_spec(raw)
            purpose = parsed.get("purpose", "")
            if not is_openspec_generated_placeholder_purpose(purpose):
                raise OpenSpecExecutionError(
                    "introduced capability did not expose the expected tool-generated TBD Purpose"
                )
            seed = str(seeds[capability])
            remediated_content = replace_main_spec_purpose(raw, seed)
            input_sha = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            output_sha = output.write_text(
                relative,
                remediated_content,
            )
            remediated.append(
                {
                    "capability": capability,
                    "path": relative,
                    "action": "replace-tool-generated-purpose",
                    "input_sha256": input_sha,
                    "purpose_seed_sha256": hashlib.sha256(
                        seed.strip().encode("utf-8")
                    ).hexdigest(),
                    "output_sha256": output_sha,
                }
            )
    return remediated


def _actual_post_archive_state(
    workspace: Path,
    expected_state: Mapping[str, Any],
    allow_placeholders: bool = False,
) -> Dict[str, Any]:
    spec_root = workspace / "openspec" / "specs"
    all_entries = list(spec_root.rglob("*")) if spec_root.exists() else []
    for entry in all_entries:
        if entry.is_symlink():
            raise OpenSpecExecutionError(
                "post-archive specs tree contains a symlink"
            )
    actual_files = sorted(
        str(path.relative_to(workspace))
        for path in all_entries
        if path.is_file()
    )
    actual_paths = [
        path for path in actual_files if path.endswith("/spec.md")
    ]
    expected_paths = expected_state.get("spec_paths", [])
    if actual_paths != expected_paths or actual_files != expected_paths:
        raise OpenSpecExecutionError(
            "post-archive main-spec path set is not closed; expected {}, actual {}".format(
                expected_paths, actual_paths
            )
        )
    state: Dict[str, Any] = {
        "spec_paths": actual_paths,
        "capabilities": {},
    }
    for capability in expected_state["capabilities"]:
        path = workspace / "openspec" / "specs" / capability / "spec.md"
        parsed = parse_main_spec(path.read_text(encoding="utf-8"))
        if parsed["errors"]:
            raise OpenSpecExecutionError(
                "post-archive spec parse errors for {}: {}".format(
                    capability, "; ".join(parsed["errors"])
                )
            )
        if not allow_placeholders and is_placeholder_purpose(
            parsed["purpose"]
        ):
            raise OpenSpecExecutionError(
                "post-archive Purpose still contains a placeholder"
            )
        state["capabilities"][capability] = {
            "title": parsed["title"],
            "purpose": parsed["purpose"],
            "requirement_order": [
                item["name"] for item in parsed["requirements"]
            ],
            "requirements": {
                item["name"]: item["raw"]
                for item in parsed["requirements"]
            },
            "extra_sections": [
                {
                    "title": section["title"],
                    "raw": section["raw"],
                }
                for section in parsed["sections"]
                if section["title"] not in {"Purpose", "Requirements"}
            ],
        }
    return state


def _closed_world_spec_manifest(workspace: Path) -> Dict[str, Any]:
    spec_root = workspace / "openspec" / "specs"
    files = {}
    for path in (
        sorted(spec_root.rglob("*")) if spec_root.exists() else []
    ):
        if path.is_symlink():
            raise OpenSpecExecutionError(
                "spec manifest cannot contain symlinks"
            )
        if not path.is_file():
            continue
        raw = path.read_text(encoding="utf-8")
        normalized = normalize_markdown_block(raw)
        files[str(path.relative_to(workspace))] = {
            "normalized_file_sha256": hashlib.sha256(
                normalized.encode("utf-8")
            ).hexdigest(),
            "bytes_sha256": hashlib.sha256(
                raw.encode("utf-8")
            ).hexdigest(),
        }
    return {"paths": sorted(files), "files": files}


def _workspace_tree_digest(workspace: Path) -> str:
    records = []
    for path in sorted(workspace.rglob("*")):
        relative = str(path.relative_to(workspace))
        if path.is_symlink():
            records.append((relative, "symlink", os.readlink(path)))
        elif path.is_file():
            records.append(
                (
                    relative,
                    "file",
                    hashlib.sha256(path.read_bytes()).hexdigest(),
                )
            )
        elif path.is_dir():
            records.append((relative, "directory", ""))
    return hashlib.sha256(
        json.dumps(
            records,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
