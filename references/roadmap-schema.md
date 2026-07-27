# Canonical roadmap schema 1.2

## Contents

1. Canonical objects and provenance
2. Capability and change semantics
3. Ordered stages and outcome gates
4. Capability impacts and refinement contracts
5. Dependencies, lifecycle, and sizing
6. Source contracts and coverage
7. Native and preserved legacy outlines
8. Selection and forward-test evidence
9. Gate-state execution receipts
10. Rendering and resolver semantics

## Canonical objects and provenance

`roadmap.json` and `source-index.json` are the editable truth. Markdown packets and forward-test
workspaces are compiled views.

The full roadmap uses:

```json
{
  "schema_version": "1.2",
  "kind": "openspec-change-roadmap",
  "skill_provenance": {
    "name": "source-trans-change-roadmap",
    "nested_repo_commit": "<full lowercase 40-character commit>",
    "skill_tree_sha256": "<64-character digest>",
    "schema_version": "1.2"
  }
}
```

The validator resolves the executing nested-repository `HEAD`; a shape-correct but different
commit fails. `skill_tree_sha256` is recomputed over:

- `SKILL.md`
- every regular file below `agents/`
- every regular file below `assets/`
- every regular file below `references/`
- every regular file below `scripts/`

Sort by project-relative POSIX path. For each file, hash
`relative-path + NUL + binary-sha256(file-bytes) + LF`. VCS state, caches, `.pyc`, `.pyo`, and
generated output directories are excluded. A commit does not change the digest; changing runtime
skill bytes does.

Other required full-roadmap fields are:

- kebab-case `roadmap_id`
- `title`, selected `lens`, and `planning_profile`
- ordered, unique `stage_order`
- `stage_gates`
- canonical-SemVer `openspec.version` and local `openspec.schema`
- `main_specs_baseline`
- exact `source_set_digest` and ranked `source_authority`
- `capabilities`, `changes`, `enablers`, `milestones`
- `deferred`, `phase_guardrails`, exhaustive `coverage`
- complete `selection_evidence`

Unknown fields fail closed at every documented object boundary.

## Capability and change semantics

A capability is a durable behavior boundary that remains meaningful across releases. It is not a
phase, service, package, data store, framework, or whole-product bucket.

A change is an ordered, reviewable delivery unit with:

- one intent
- at least one behavior delta under default `spec-driven`
- explicit in/out scope
- one independently verifiable finish
- proposal/specs/design/tasks source contracts

Milestones aggregate change outcomes. Enablers are non-behavioral prerequisites embedded into
behavior changes. Neither is a substitute for a change.

## Ordered stages and outcome gates

Every populated stage after the first has exactly one gate:

```json
{
  "id": "p0-to-p1",
  "from_stage": "p0",
  "to_stage": "p1",
  "after_change": "verify-p0-outcome",
  "milestone": "p0-complete",
  "requirements": [
    {
      "change": "prepare-p0-data",
      "gate": "archived"
    },
    {
      "change": "verify-p0-outcome",
      "gate": "archived"
    }
  ],
  "dependency_type": "phase-gate",
  "gate": "outcome-verified",
  "rationale": "P1 starts only after the complete P0 milestone is evidenced.",
  "required_evidence": [
    "end-to-end-outcome"
  ]
}
```

Invariants:

- `from_stage` precedes `to_stage`; it is the preceding populated stage.
- `requirements` contains every and only change in `from_stage`, with no duplicates.
- `milestone` exists in `from_stage`.
- Milestone changes and requirement changes are the same set.
- `after_change` belongs to `from_stage` and appears in requirements.
- every requirement gate is exactly `archived`.
- `required_evidence` is a non-empty set of supplemental kebab-case outcome checks; it cannot use
  reserved authority names `strict-validation`, `implemented`, `specs-synced`, or `archived`.
- Every target-stage root directly depends on `after_change` through
  `phase-gate/outcome-verified`.
- Every target or later change transitively reaches `after_change`.
- Non-root changes inherit the gate through their same-stage DAG; extra phase edges fail.

`after_change` is the direct dependency anchor. It does not prove the milestone by itself. The
resolver requires one authoritative archive/outcome receipt for every requirement.

## Capability impacts and refinement contracts

Keep capability lifecycle separate from requirement operations:

- `capability_effect`: `introduce`, `evolve`, `retire`
- operation: `ADDED`, `MODIFIED`, `REMOVED`, `RENAMED`

Native outline impact:

```json
{
  "capability": "example-behavior",
  "capability_effect": "introduce",
  "requirement_summaries": [
    {
      "op": "ADDED",
      "summary": "Expose the source-defined outcome.",
      "summary_sha256": "<digest>"
    }
  ]
}
```

`summary_sha256` is canonical SHA-256 of:

```json
{
  "change": "<change>",
  "capability": "<capability>",
  "op": "<operation>",
  "summary": "<exact summary>"
}
```

Full impact:

```json
{
  "capability": "example-behavior",
  "capability_effect": "introduce",
  "requirement_summaries": [],
  "requirement_ops": [
    {
      "op": "ADDED",
      "requirement": "Expose the example"
    }
  ],
  "requirement_refinements": [
    {
      "outline_sha256": "<selected outline digest>",
      "summary_sha256": "<native summary or legacy slot digest>",
      "operation_sha256": "<operation digest>",
      "seed_sha256": "<seed digest or null for REMOVED>",
      "kind": "exact",
      "rationale": "One selected obligation maps to one atomic operation.",
      "source_refs": [],
      "qa_disposition": null
    }
  ],
  "expected_base": {
    "state": "absent",
    "spec_path": "openspec/specs/example-behavior/spec.md",
    "sha256": null
  }
}
```

Operation and seed digests bind exact change, capability, and object payload. Every operation maps
once. Every native summary or preserved legacy slot maps at least once.

Refinement kinds:

- `exact`: exactly one operation uses the source.
- `split`: at least two same-operation-type atomic operations use the source.
- `source-correction`: the operation remains in the same change/capability/op domain, but direct
  Must Read refs and a non-empty QA disposition justify a source correction.

Source-correction sections must be `required` coverage linked to that capability.

Every non-removal operation has one same-name seed and the refinement stores its exact digest.
REMOVED has no seed and must carry exact, non-empty, trimmed, single-line `reason` and `migration`
strings; its emitted delta block uses exactly one canonical `**Reason**:` and one
`**Migration**:` line before the first Scenario. Archived metadata is compared by requirement
identity, independent of block order, with exact Unicode codepoints and no normalization.
Structural headings and metadata count only outside properly length-matched backtick or tilde
Markdown fences. Leading/trailing whitespace in any requirement identity fails before matching.

`retire` remains an enum value for a future OpenSpec runtime with an executable whole-capability
retirement operation. OpenSpec 1.6.x has no such operation and rejects a zero-requirement spec, so
every `retire` impact fails before artifact generation. Partial REMOVED impacts use `evolve`, and
an evolve fold that reaches zero requirements also fails.

Operation identities are exclusive except for the adjacent ordered chain
`RENAMED(old→new)` immediately followed by `MODIFIED(new)`. The baseline contains `old`, the rename
applies first, and the MODIFIED block/seed supplies the exact final body and Scenario titles for
`new`. Reverse order, separated declarations, duplicate claims, and third claims on `old` or `new`
fail in roadmap validation, resolver preconditions, and replay closure.

A RENAMED operation without adjacent MODIFIED is heading-only. At propose resolution, its target
seed's normalized behavior and exact Scenario-title sequence must equal the live source block; the
handoff carries that complete raw block as the post-rename body.

For preserved outline v1, there is no summary prose to invent. The source slot digest binds:

```json
{
  "outline_sha256": "<legacy outline digest>",
  "change": "<change>",
  "capability": "<capability>",
  "op_index": 0,
  "op": "ADDED"
}
```

In historical-comparison replay, a preserved legacy v1 slot is an operation-type presence
obligation: every declared type occurs at least once, no undeclared type occurs, and parsed
requirement identities are unique. It does not claim an exact block count, so one ADDED slot may
expand to multiple ADDED blocks. Native v1.2 historical entries and all revised-expansion entries
use exact operation closure.

## Dependencies, lifecycle, and sizing

`main_specs_baseline` binds the complete pre-roadmap state needed for brownfield replay:

```json
{
  "mode": "recompute-at-propose",
  "spec_root": "openspec/specs",
  "on_mismatch": "stop-and-replan",
  "required_checks": [
    "capability-spec-existence",
    "content-sha256",
    "requirement-headings"
  ],
  "captured_at": "2026-07-27T00:00:00Z",
  "snapshots": [
    {
      "capability": "existing-capability",
      "spec_path": "openspec/specs/existing-capability/spec.md",
      "sha256": "<SHA-256 of exact decoded bytes>",
      "content_base64": "<strict Base64 of the complete UTF-8 spec.md>"
    }
  ]
}
```

`snapshots` defaults to `[]`. It contains exactly one entry for every `lifecycle: existing`
capability touched by any roadmap change, and no entry for a new or untouched capability.
`captured_at` is required only when that set is non-empty. Each decoded snapshot must match its
digest/path, parse as a canonical main spec, have a substantive Purpose, and retain requirements in
source order with their exact normalized raw blocks. A new capability has an inferred empty
ordered requirement baseline.

`recompute-at-propose` still checks live existence, SHA-256, and headings. At the first touch of an
existing capability, the live SHA-256 must equal the embedded snapshot or resolution stops and
requires replanning. Later archived touches are checked by cumulative replay rather than by
comparing the live post-state with the original snapshot. All-new roadmaps may omit both
`snapshots` and `captured_at`.

Dependency:

```json
{
  "change": "prepare-fixtures",
  "type": "implementation",
  "gate": "implemented",
  "rationale": "The target behavior consumes prepared fixtures."
}
```

Allowed types:

- `behavior-baseline`
- `implementation`
- `delivery`
- `data-migration`
- `decision`
- `test-fixture`
- `phase-gate`

Allowed ordinary gates are `artifacts-complete`, `implemented`, `specs-synced`, and `archived`.
`outcome-verified` is reserved for `phase-gate`.

Ordinary edges have two execution scopes:

- propose-time: behavior-baseline at `specs-synced`/`archived`, and non-behavior
  `artifacts-complete`;
- apply-time: every `implemented` edge, including a decision dependency.

The resolver records scope/status per direct edge. Apply-time edges emit `UNVERIFIED`
`apply_preconditions`, are copied into task handoff, and make `apply_eligible` false without making
`propose_eligible` false. Non-behavior `specs-synced`/`archived` combinations are invalid.

Propose-time behavior authority requires a unique complete dated archive. Artifact-complete may use
a complete active tree or a stronger archive. Both bind `.openspec.yaml`, proposal, design, tasks,
and exact delta closure from one stable tree snapshot; the active form additionally passes pinned
strict change validation. Archived `.openspec.yaml` binds the roadmap schema exactly.

For each capability history, a later touch has one direct edge to the immediately preceding touch.
That edge is `behavior-baseline` at `specs-synced` or `archived`. It remains direct even when
another path reaches the predecessor. No other behavior-baseline edge receives that exception.
Only validated target-stage root phase edges receive the phase exception. All ordinary transitive
edges fail.

One to three capabilities per change is normal. Four/five requires `sizing_exception`. More than
five fails.

More than ten atomic non-removal seeds is not automatically a split. Preserve a coherent selected
change only with:

```json
{
  "atomic_fanout_exception": {
    "operation_count": 14,
    "validation_role": "root",
    "rationale": "The selected atomic plan intentionally fans out.",
    "disposition": "Keep one change and require revised root evidence."
  }
}
```

The count must be exact and the change must be the root revised-test representative.

## Source contracts and coverage

`source-index.json` schema 1.1 preserves deterministic file/directory/glob discovery. The resolver
replays discovery, membership, whole-file, section, heading/anchor, and digest identity.

Every proposal/spec/design/tasks source contract contains:

- `must_read`
- `related_read`
- `negative_and_deferred_read`
- `resolution_notes`

Every seed also has direct Must Read refs. A source reference binds document, section, content
digest, use, read class, and rationale.
Source-correction refinement refs use `use_for: refinement`.

Classify every indexed section exactly once:

- `required` ↔ only Must Read provenance and at least one in-scope capability
- `related` ↔ only Related Read provenance
- `deferred` ↔ only Negative and Deferred Read provenance
- `unassigned` ↔ no validated provenance or capability link

This is a reviewed assignment, never keyword classification.

## Native and preserved legacy outlines

New runs create outline schema 1.2 with:

- `stage_order` and `stage_gates`
- exactly one root, middle, and high-risk representative across changes
- content-addressed `requirement_summaries`
- typed dependency DAG
- exact evidence section IDs
- exhaustive four-way coverage summary

Selection schema 1.2 may embed an unchanged legacy outline schema 1.0. Every legacy outline also
requires:

```json
{
  "anonymous_id": "A",
  "outline_sha256": "<canonical JSON digest>",
  "encoding": "utf-8",
  "bytes_base64": "<exact original JSON bytes>",
  "bytes_sha256": "<digest of exact original bytes>"
}
```

The decoded bytes must parse to the embedded outline exactly. Renderer writes those original bytes,
not reformatted JSON.

Winner compatibility:

```json
{
  "mode": "preserved-legacy-v1",
  "outline_sha256": "<winner digest>",
  "allowed_extensions": [
    "forward-test-evidence",
    "qa-approved-dependency-corrections",
    "qa-approved-source-evidence-corrections",
    "requirement-refinements",
    "skill-provenance",
    "stage-gates"
  ],
  "dependency_corrections": [],
  "source_evidence_corrections": [],
  "migration_verified": true
}
```

Native mode uses `native-v1.2`, no extensions, and both correction arrays are empty. For backward
compatibility with earlier schema-1.2 records, an omitted `source_evidence_corrections` field is
read as an empty array; new writers always emit it explicitly.

For legacy mode, the validator computes the exact dependency diff between the preserved winner and
full DAG, including phase-gate additions. Every diff has exactly one record:

```json
{
  "change": "start-p1-work",
  "action": "add",
  "old_edge": null,
  "new_edge": {
    "change": "verify-p0-outcome",
    "type": "phase-gate",
    "gate": "outcome-verified",
    "rationale": "P1 starts after the complete P0 milestone."
  },
  "rationale": "Apply the reviewed phase correction without rewriting legacy bytes.",
  "disposition": "Accepted by independent DAG review.",
  "delta_sha256": "<digest excluding this field>"
}
```

Actions are `add`, `remove`, and `replace`. Missing, forged, duplicate, or digest-drifted deltas
fail.

Independent QA may identify a direct source section that was omitted from a preserved legacy
winner. Keep the winner bytes immutable and record each additive evidence delta:

```json
{
  "change": "author-core-single-response-draft",
  "capability": "flow-catalog-authoring",
  "section_id": "sec-85fb4482d9c1a36e",
  "content_sha256": "<indexed section digest>",
  "read_class": "must-read",
  "uses": ["specs"],
  "seed_names": ["Maintain one editable Draft per flow"],
  "coverage_link_added": true,
  "coverage_classification_before": "related",
  "coverage_classification_after": "required",
  "rationale": "Independent QA identified omitted direct authority.",
  "disposition": "Accepted without rewriting the preserved winner.",
  "delta_sha256": "<digest excluding this field>"
}
```

The validator derives the real legacy-to-full differences. Original evidence and capability links
cannot be removed. Independent QA may promote `related` evidence to `required` by recording both
`coverage_classification_before` and
`coverage_classification_after` on exactly one accountable correction. Omitting both fields means
that section's class is unchanged; partial pairs, downgrades, duplicate owners, and unrecorded
classification changes fail. Every new evidence section and capability link must also be recorded
exactly. `uses` and `seed_names` must equal the actual artifact placements. A corrected seed must
also bind the section through its content-addressed
`source-correction` refinement and QA disposition. The projection removes only those validated
additions and restores validated pre-promotion classes before comparing with the preserved winner;
unknown, missing, duplicate, misplaced, stale, or digest-drifted records fail closed. When
`coverage_link_added` is true, the capability's own source references must bind the same section
and read class.

## Selection and forward-test evidence

`selection_evidence.protocol` is `anonymous-outline-v2`. Preserve at least three outlines, exact
strict reports, blinded scores, winner, compatibility, forward evidence/evaluation, and borrow
record.

Historical evidence is required for the selected candidate. When the top-two non-vetoed weighted
score gap is below five, it is required for both. Each candidate has root, middle, and high-risk
entries.

Revised evidence is always required for the final selected candidate in all three roles.

Entry key is `(phase, anonymous_id, role)` where phase is:

- `historical-comparison`
- `revised-expansion`

Each entry preserves file-grained artifacts:

- exactly one `workspace-config` at `openspec/config.yaml`
- exactly one `change-config` at `openspec/changes/<change>/.openspec.yaml`
- exactly one proposal, design, and tasks file at their real paths
- at least one `delta-spec`, preserving every capability path
- zero or more `main-spec` files at `openspec/specs/<capability>/spec.md` when validation requires
  an existing baseline

Each artifact stores exact UTF-8 content and its SHA-256. `artifact_set_sha256` binds every
kind/path/content digest. Renderer materializes them below one evidence workspace so the recorded
command is directly replayable.

Validation stores:

```json
{
  "status": "PASS",
  "command": [
    "openspec",
    "validate",
    "<change>",
    "--strict",
    "--json"
  ],
  "artifact_set_sha256": "<tested set>",
  "raw_report_json": "<exact CLI output>",
  "raw_report_sha256": "<exact-byte digest>"
}
```

The OpenSpec 1.6 raw report must have exactly one target item with `valid: true` and `issues: []`.
`summary.totals` must report one item, one passed, and zero failed. `durationMs` is not semantic.

Every entry also has an `archive_replay` object:

```json
{
  "status": "PASS",
  "command": [
    "openspec",
    "archive",
    "<change>",
    "-y",
    "--json"
  ],
  "post_validation_command": [
    "openspec",
    "validate",
    "--specs",
    "--strict",
    "--json"
  ],
  "purpose_remediation_required": [
    "<introduced capability>"
  ],
  "purpose_remediation": [
    {
      "capability": "<introduced capability>",
      "path": "openspec/specs/<capability>/spec.md",
      "action": "replace-tool-generated-purpose",
      "input_sha256": "<raw archived spec bytes>",
      "purpose_seed_sha256": "<outline/roadmap purpose seed>",
      "output_sha256": "<remediated spec bytes>"
    }
  ],
  "raw_archive_post_state_sha256": "<structured raw state digest>",
  "raw_archive_closed_world_sha256": "<all raw main-spec paths and file hashes>",
  "remediated_closed_world_sha256": "<all remediated main-spec paths and file hashes>",
  "expected_post_state_sha256": "<independently computed exact state>"
}
```

Strict validation recomputes every artifact content digest and the artifact-set digest before cache
lookup, fingerprints the resolved OpenSpec executable by real path, device/inode, size, mtime,
content SHA-256, and exact version, materializes through the trusted no-follow writer, and executes:

1. `openspec validate --specs --strict --json`;
2. `openspec validate <change> --strict --json`;
3. `openspec archive <change> -y --json`;
4. `openspec validate --specs --strict --json`.

The archive proof requires exactly one dated archive directory, removal of the active change,
byte-identical archived artifacts, exact operation totals, exact full post-state, and a closed-world
main-spec path set. Introduced specs first expose the OpenSpec-generated TBD Purpose. Preserve that
raw state, then replace only Purpose from the correct candidate/full-roadmap capability seed and
record all hashes. Purpose quality uses one predicate at outline, roadmap, live-main-spec,
expected-state, and final-state boundaries: empty/short markers, marker-prefixed directives
(`FIXME:`, `TODO:`, `XXX:`), template insertion text, and generated placeholders fail, while
substantive prose that merely mentions TODO remains valid. Remediation replaces only the exact
OpenSpec-generated placeholder family. Non-zero JSON is retained as structured failure with status codes and
before/after workspace tree digests; the disposable workspace is rejected even if only a partial
mutation occurred.

These workspaces prove each representative against its local synthetic baseline only. They do not
prove the roadmap's cumulative order. Once real change artifacts exist, run a separate dependency-
ordered chain replay in one workspace and require each prior actual post-state to equal the next
declared baseline.

Historical `expansion_binding` is null. Revised binding contains:

- `roadmap_expansion_sha256`
- exact full `change_sha256`
- canonical `packet_sha256`
- sorted atomic `operation_sha256s`

This binds revised tests to the final roadmap without a circular digest over evidence itself.

`forward_test_evaluation.results` binds every required evidence digest and separately records:

- `strict_status` (always `PASS` for preserved validation)
- `independent_quality_status` (`PASS` or `FAIL`)
- rationale
- content-addressed result digest

Historical A or B may truthfully quality-FAIL; do not rewrite known gaps. The selected candidate's
three revised-expansion roles must all quality-PASS. `selection_lock: confirmed` and the evaluation
digest bind the final decision.

`winner.expansion_verified: true` is legal only when winner digest, projection, compatibility,
legacy bytes, refinement bijection, historical evidence, revised evidence, and independent lock
all validate.

## Gate-state execution receipts

Before gate evaluation, every ordinary propose rejects a target that already has a canonical
`openspec/changes/archive/YYYY-MM-DD-<target>` directory, including a first-stage target with no
applicable gate. Only `--forward-test-bootstrap`, which is never propose-eligible, skips this real
target-state precondition.

For every applicable stage gate, pass one `--gate-state` file based on
`assets/gate-state.template.json`; each referenced file follows
`assets/outcome-receipt.template.json`. Also pass
`--gate-trust-policy /absolute/path/outside/project/policy.json`, created from
`assets/gate-trust-policy.template.json`. The policy is an explicit external trust root, not a file
the project under test may author or replace.

The state binds:

- full canonical roadmap digest
- source-set digest
- stage gate, milestone, and anchor
- digest of exact gate requirements
- digest, in canonical roadmap order, of every discovered non-target roadmap archive path and
  closed-tree digest (required predecessors plus already archived optional overlays)
- exactly one byte-addressed outcome receipt per required change

Each outcome receipt binds roadmap/source/gate/change, the exact real
`openspec/changes/archive/YYYY-MM-DD-<change>` path, the same complete archive-set digest, milestone,
and one byte-addressed evidence artifact for every supplemental `stage_gate.required_evidence` ID.
Every check names the external verifier/producer/command, UTC observation time, and a lowercase
40- or 64-hex revision. The evidence artifact is the exact canonical gate envelope and carries the
same revision. A non-Git verifier maps its own stable revision into one of those content-addressed
forms.
The resolver reads receipt and evidence bytes through pinned no-follow descriptors, recomputes both
byte and canonical digests, and rejects unknown or malformed fields.

The external policy maps every required evidence ID to a unique verifier ID, absolute executable,
lowercase executable SHA-256, fixed command identity, and bounded timeout. The policy argument must
itself be explicitly absolute; a relative path such as `../external/policy.json` is rejected
without resolution. Resolution rehashes the executable before and after execution and invokes it
with the exact project root, evidence path, check/gate/milestone, evidence digest, archive-set
digest, and receipt revision. Only exact JSON output that binds all those values and returns the
same revision is accepted. Self-authored PASS prose is never a trust root; missing policy,
untrusted check IDs, executable replacement, evidence drift, revision drift on any side, or
verifier disagreement fails closed.

Archive authority is recomputed independently: duplicate/unexpected gate states fail; active
predecessor changes must be absent; exactly one real non-symlink dated archive must exist for each
required change; and every other real archive belonging to the roadmap is discovered even when its
canonical `order` is higher than the propose target. An already archived target fails. Optional
changes without archives are skipped, but optional archives are validated and included. Every
discovered archive independently closes its delta capability/operation set against its roadmap
change, binds each REMOVED reason/migration exactly by requirement identity, has no active twin,
contains non-empty `.openspec.yaml`, proposal, design, and tasks with an exact schema binding, and
contributes its tree digest to the complete archive-set digest. Artifact closure, delta parsing,
and that digest use the same pinned directory snapshot.
Every declared dependency of an archived overlay must also be archived, and a phase-gated overlay
cannot cross a gate that is not applicable to the current target.

The resolver starts each touched capability from its complete ordered snapshot, or from an inferred
empty sequence for a new capability. It folds discovered deltas by canonical roadmap order and the
actual OpenSpec 1.6 operation order `RENAMED → REMOVED → MODIFIED → ADDED`. RENAMED, MODIFIED, and
REMOVED require an exactly known source; unknown-baseline presence is never accepted. A pure rename
changes only the heading and moves the target to the end as OpenSpec 1.6 does; an adjacent later
MODIFIED replaces that exact renamed block.

The current main spec must have exactly the folded requirement order, name set, and normalized raw
blocks. Extra greenfield requirements, missing or drifted untouched brownfield requirements,
source/target rename drift, and order drift fail. Main Purpose values use the same placeholder
predicate as roadmap/live-base validation, so long `FIXME:`/`TODO:`/`XXX:` directives fail.
REMOVED authorizes absence of its named requirement, not deletion of the whole spec or untouched
requirements. Every touched capability retains a readable canonical UTF-8 main spec. Invalid
UTF-8 and archive enumerate/stat races return structured change/capability/path failures.
`openspec validate --specs --strict --json` must pass with the fixed version.
Missing state, stale roadmap, receipt/evidence/revision drift, verifier failure, operation drift,
dependency drift, or cumulative main-spec drift returns `phase_gate_precondition_failure`. The old
schema-1.0 self-attestation path is disabled.
Strict spec validation is evaluated before gate snapshots are finalized; any failure marks every
applicable snapshot `FAIL`, so the machine result cannot report PASS while returning an overall
gate failure.

First-stage changes need no gate state. A later change needs every gate whose target stage is not
later than its own stage.

## Rendering and resolver semantics

Renderer output includes roadmap/coverage Markdown, per-change packets, preserved outlines and
reports, replayable forward-test workspaces, winner record, and schema 1.2 manifest.

The manifest contains:

- canonical roadmap digest
- full skill provenance
- content digest for every stage gate
- packet and selection records
- every owned generated path/digest

Stale generated files are deleted only when the previous manifest owned the same unchanged,
single-link regular file. The renderer pins the output root, opens every parent descriptor
component-by-component with `O_NOFOLLOW`, hashes the pinned leaf, rechecks inode/link count, and
unlinks relative to that pinned parent. Concurrent ancestor replacement cannot redirect deletion
outside the output tree. The trusted output/replay backend currently supports POSIX only and fails
closed on other platforms.

The ordinary resolver first performs strict canonical validation, including zero warnings, and
validates the executing skill provenance. It then:

1. replays source discovery and freshness;
2. resolves ordinary propose-time authority and emits apply-time preconditions;
3. recomputes authoritative archive/outcome stage-gate receipts;
4. strictly validates live specs and checks each complete fence-aware main-spec envelope: document
   prefix/title, Purpose, H2 order, non-Requirements sections, Requirements prefix/interstitials/
   suffix, exact requirement order, and full current MODIFIED/RENAMED blocks;
5. resolves exact excerpts from the same stable bytes used for freshness and binds an excerpt
   digest;
6. emits ordinary/stage-gate, summary/slot → operation → seed, and exact expected-post-state
   handoffs.

Archive delta parsing and tree hashing share one stable byte snapshot. Immediately before success,
the resolver rechecks every pinned source, main spec, archive, active artifact tree, ordinary
authority, and phase authority. Its final filesystem operation is the propose target's canonical
archive precondition; no later strict/tool call may reopen a target-archive creation window.

Only while creating the initial revised root/middle/high-risk forward evidence may the caller use
`--forward-test-bootstrap`. That mode accepts exactly one uniquely declared representative and
permits only the expected missing selection/evidence closure. It still fails on all other errors or
warnings, source drift, non-normative seeds, live-main-spec drift, and role mismatch. Its output
kind is exactly `forward-test-bootstrap-workspace` with `propose_eligible: false`; it exposes only
evidence materialization inputs and the fixed baseline-spec → change → archive → post-spec replay,
never ordinary `artifacts`, `operation_handoffs`, or refinement contracts. Ordinary resolution
returns exactly `resolved-change-packet` with `propose_eligible: true`. Bootstrap output is never
valid for ordinary propose. Bootstrap does not resolve propose-time predecessor authority, but it
does statically surface every direct `implemented` edge as an `UNVERIFIED` top-level and acceptance
evidence `apply_precondition`; any such edge sets `apply_eligible: false`. The fixed replay never
counts as implementation evidence.

Any non-zero exit blocks `openspec-propose`.
