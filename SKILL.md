---
name: source-trans-change-roadmap
description: Convert authoritative source documents into a dependency-aware OpenSpec change roadmap using anonymous outline selection, stable capability impacts, typed direct dependencies, exhaustive source assignments, content-addressed evidence, and freshness-checked per-change handoff packets. Use when planning multiple OpenSpec changes from product requirements, architecture documents, design baselines, RFCs, or other source docs, especially when later openspec-propose runs must re-read exact source sections and live main specs.
---

# Source Docs to OpenSpec Change Roadmap

Build a reviewed roadmap, not OpenSpec change artifacts. Produce compact anonymous outlines first,
expand only the winner, and compile human views and packets from canonical JSON.

## Contract

- Treat `roadmap.json` and `source-index.json` as canonical.
- Keep capabilities, changes, milestones, and enablers distinct.
- Express every capability impact as `introduce`, `evolve`, or `retire`; express requirement
  operations separately as ADDED/MODIFIED/REMOVED/RENAMED.
- For every touched existing capability, embed one complete content-addressed main-spec
  before-image; infer an empty ordered baseline for new capabilities. All-new roadmaps may omit
  snapshots.
- Require canonical SemVer for `openspec.version`. Under OpenSpec 1.6.x, including prerelease and
  build forms, reject every `retire` impact and every evolve fold that removes the last
  requirement. Partial removal is `evolve`; never simulate retirement with manual spec deletion.
- Model only behavior changes under default `spec-driven`; embed no-delta work as enablers.
- Use typed direct dependencies. Reject cycles and redundant transitive edges.
- Resolve dependency authority by lifecycle: behavior baselines and artifact-complete decisions
  block propose until byte-bound artifacts are authoritative; `implemented` is always an
  externally verified apply-time precondition and is never self-certified by the packet.
- Require a direct `behavior-baseline` edge at `specs-synced` or `archived` before a later change
  touches a capability.
- Model delivery-stage transitions with `phase-gate` / `outcome-verified` edges. A later stage is
  blocked until every required predecessor is actually archived and an externally selected,
  content-pinned verifier validates evidence bound to the complete archive set and current main
  specs.
- Preserve content-addressed outline-summary → atomic operation → seed refinement links. Never
  compress several selected obligations into one broad requirement.
- Record the skill name, full nested-repository commit, schema version, and deterministic runtime
  tree digest in every canonical roadmap and render manifest.
- Never invent dependency fields in `.openspec.yaml`.
- Continue past explicit historical alias warnings.
- Stop on source or main-spec drift.
- Bind source excerpts to stable bytes and live main specs by their complete document envelope,
  not only requirement blocks. Recheck every pinned authority at the terminal fence; check target
  non-archive state last.
- Replay original file/directory/glob discovery; added or removed members are drift.
- Count only fully validated references as coverage provenance; a section cannot cross read classes.
- Require ordered stages and a structured fixture/permission boundary for decision-engine plans.
- Generate artifacts only after resolving current source excerpts and live main specs.
- Preserve historical A/B forward-test artifacts and raw CLI JSON separately from revised-winner
  expansion tests. Independent quality FAIL is evidence, not a result to rewrite as PASS.
- Replay each representative through baseline spec validation, strict change validation, real
  disposable archive, exact raw post-state capture, deterministic Purpose remediation, and strict
  post-spec validation. Cache only internally recomputed artifact bytes and an OpenSpec executable
  identity bound to real path, stat identity, content SHA-256, and exact CLI version.
- Treat this representative replay as local synthetic-baseline evidence. It does not prove the
  cumulative dependency chain; after real artifacts exist, replay the roadmap in dependency order
  so each archived post-state becomes the next change's baseline.
- The trusted renderer/replay backend is POSIX-only and fails closed elsewhere. All output writes,
  reads, and stale deletions traverse pinned directory descriptors with no-follow semantics.

## Read before work

Read:

1. [Capability, dependency, sizing, coverage, and phase rules](references/capability-change-rules.md)
2. [Canonical roadmap and outline schema](references/roadmap-schema.md)
3. Before evaluation, [blind outline evaluation rubric](references/evaluation-rubric.md)

Use `assets/roadmap-outline.template.json` for candidate outlines,
`assets/roadmap.template.json` for the winner, and the evaluation/selection templates for evidence
shape. The JSON templates contain digest/source placeholders and are shape examples, not directly
valid fixtures; replace every placeholder and close all evidence before strict validation. Scripts
are authoritative.

## Inputs

Resolve:

- Source files/directories.
- Project root for portable paths.
- Output/run directory outside `openspec/changes/`.
- Installed OpenSpec version and selected schema.
- Optional explicit aliases as `declared=resolved`.
- Optional explicit non-portable opt-in when authority is outside the project root.
- Live main-spec root, normally `openspec/specs`.

Use the local OpenSpec CLI/schema as the contract. Do not assume online-only features.

## Workflow

### 1. Index the immutable source set

```bash
python3 scripts/index_sources.py \
  --root <project-root> \
  --output <run-dir>/source-index.json \
  [--alias <declared>=<resolved>] \
  <source-file-or-directory> [...]
```

Review authority, supersession, product/technical scope, conflicts, and missing historical paths.
Record aliases; do not silently rewrite them. Stop only on unresolved authoritative conflicts.
The index preserves each input as a deterministic file, recursive Markdown directory, or
project-relative glob descriptor. Sources outside the project root fail by default; use
`--allow-outside-root` only with an explicit portability tradeoff. Treat a synthetic
`Document preamble` section like every other coverage item.

### 2. Assign evidence before decomposition

Read indexed sections and classify every section explicitly as:

- `required`
- `related`
- `deferred`
- `unassigned`

Link required sections to in-scope capabilities. This is a human assignment gate, not keyword
classification. Preserve full content-addressed references: doc ID, section ID, digest, heading
identity, read class, use, and rationale.

Assign each referenced section to exactly one evidence class: required ↔ Must Read, related ↔
Related Read, deferred ↔ Negative and Deferred Read. Unassigned sections have no validated
references. Side metadata cannot imitate source references; unknown fields fail closed.

For the decision-engine source set, make the phase boundary explicit:

- P0 list data is deterministic fixture/bootstrap input.
- Interactive list maintenance is P1.
- List mutation, credentials, and high-risk capability switches stay behind P1 permissions.

### 3. Produce at least three anonymous outlines

When the project is a Git repository, create one disposable worktree and branch per lens from the
same baseline commit. Dispatch the workers concurrently, keep candidate writes inside their own
worktrees, and give every worker the same read-only source snapshot, `source-index.json`, rules,
OpenSpec version, and schema. Do not commit, overwrite, or hide unrelated user changes to create
the worktrees.

Only for a non-Git source set may isolated directories replace worktrees; record that fallback in
the final report. Use at least:

- vertical-slice
- capability-first
- risk-first

Give each worker the same source snapshot, index, rules, and only its lens. Do not expose peer
outputs or a preferred winner. Require a compact outline containing only:

- Capability atlas and lifecycle.
- Change DAG with typed direct edges.
- Ordered stages, stage gates, and root/middle/high-risk test representatives.
- Capability-effect and content-addressed requirement summaries.
- Evidence section IDs.
- Four-way exhaustive coverage summary.

Before evaluation, anonymize each as A/B/C and remove lens, author, worker, and prompt metadata.

Validate each outline:

```bash
python3 scripts/validate_roadmap.py \
  --roadmap <candidate>/outline.json \
  --index <run-dir>/source-index.json \
  --strict \
  --output <candidate>/validation.json
```

Reject invalid outlines. Persist the anonymous outline and exact validation report immediately;
do not wait for full packet generation.

### 4. Blind-evaluate outlines

Give a fresh evaluator only source docs, index, anonymous valid outlines, and the rubric. Require:

- Vetoes before scores.
- All weighted dimensions and risks.
- Winner, rationale, corrections, confidence.
- Root, middle, and high-risk historical forward-test targets.

Materialize each required historical test as replayable OpenSpec files: workspace config, change
config, proposal, design, tasks, and one file per delta spec. Preserve exact artifact bytes and raw
`openspec validate <change> --strict --json` output. Then perform the fixed replay sequence:

```bash
openspec validate --specs --strict --json
openspec validate <change> --strict --json
openspec archive <change> -y --json
openspec validate --specs --strict --json
```

An empty baseline spec set is valid only when the JSON totals prove zero baseline items. For
introduced capabilities, preserve both the raw tool-generated `TBD` Purpose state and a separate,
auditable remediation that replaces only that Purpose from the outline/roadmap capability seed.
Reject empty, abbreviated, marker-prefixed, template, or generated-placeholder Purpose seeds at
outline, roadmap, live-main-spec, expected-state, and final-state boundaries. A substantive
sentence may mention words such as TODO without becoming a placeholder. Remediation recognizes
only the exact OpenSpec-generated placeholder family; it never overwrites arbitrary prose.
Bind the raw and remediated closed-world spec manifests, exact expected post-state, archive
totals, archived artifact bytes, and the fixed OpenSpec version. A non-zero archive result is
always failure even when it emits JSON; retain its status codes and before/after tree digests in
the disposable-workspace error because some failures partially mutate state.

When the top-two score gap is below five,
require all three roles for both candidates. Independently record strict status and quality status;
a historical quality failure, including one on the eventual winner, remains `FAIL` with rationale.

Lock one outline after the independent comparison. Do not merge decompositions mechanically. If
borrowing a local mechanism, record candidate, evidence, application, and revalidation.

### 5. Expand only the winner

Create schema 1.2 `roadmap.json`. Preserve the winner's capabilities, DAG, impacts, and coverage
partition exactly. Embed complete `selection_evidence`:

- Anonymous outlines.
- Exact deterministic validations and outline digests.
- Blind evaluation.
- Exact original UTF-8 bytes for every preserved legacy v1 outline.
- Closed, content-addressed dependency deltas for any QA-approved legacy DAG correction.
- Closed, content-addressed source-evidence deltas for every QA-approved section or coverage-link
  addition; never rewrite the preserved winner or reclassify its coverage.
- Historical forward tests and their independent selection lock.
- Winner digest and `expansion_verified`.
- Borrow record, including an empty list when nothing was borrowed.

The selected candidate and winner must both identify one evaluated, preserved outline. Recompute
the lowercase SHA-256 and full roadmap projection unconditionally; a new ID cannot bypass either.
For a preserved v1 winner, retain its exact bytes and map each legacy operation slot using the
outline digest, change, capability, operation index, and operation type.
During historical replay, a preserved v1 slot is a type-presence contract rather than a block-count
claim: each declared operation type appears at least once, no undeclared type appears, and parsed
requirement identities are unique. One legacy slot may therefore expand to several atomic blocks.
Native v1.2 historical entries and every revised entry retain exact operation closure.

Declare `planning_profile` and a unique `stage_order`. Every change, milestone, and guardrail stage
must be known; a deferred stage must be strictly later. For `decision-engine`, encode the P0/P1
fixture and permission boundary in structured fields defined by the schema reference.

For every populated stage after the first, declare one `stage_gate`. Its `requirements` must equal
all changes in the preceding stage milestone. Only target-stage roots receive direct
`phase-gate/outcome-verified` edges; other changes inherit the gate through the DAG.

For each capability impact:

- Separate `capability_effect` from `requirement_ops`.
- Record `expected_base` state/path/digest.
- Make `main_specs_baseline.snapshots` exactly cover touched existing capabilities. Each entry binds
  capability, canonical path, SHA-256, and strict-Base64 complete UTF-8 bytes; require
  `captured_at` when non-empty. In `recompute-at-propose`, still require the first-touch live SHA to
  equal that before-image.
- Map each ADDED/MODIFIED and RENAMED `to` target to exactly one same-name seed. RENAMED records a
  migration constraint. REMOVED has no seed and records exact trimmed single-line `reason` and
  `migration`; archived metadata must match by identity without Unicode normalization.
- Reject any cross-operation requirement identity collision: consumed bases and produced targets
  are exclusive, rename sources/targets are unique, and a rename cannot keep the same name. The
  one intentional chain is adjacent `RENAMED(old→new)` followed immediately by `MODIFIED(new)`,
  applied in that order; reverse, separated, duplicate, or third claims on either identity fail.
  Without MODIFIED, require the target seed to match the live source body and Scenario titles and
  preserve the complete raw block.
- Preserve compact `requirement_summaries` from native outlines, then map every full operation
  exactly once with `requirement_refinements`. An `exact` source has one operation; `split` has at
  least two; `source-correction` requires direct Must Read evidence and a QA disposition.

For each dependency:

- Choose one allowed type and gate.
- Keep only direct edges.
- Preserve the last-touch behavior-baseline hard gate.
- Treat behavior-baseline `specs-synced`/`archived` and non-behavior `artifacts-complete` as
  propose-time. Archived authority preserves non-empty config/proposal/design/tasks and exact
  delta closure from one pinned tree; artifact-complete may use an equally closed active tree plus
  pinned strict CLI validation.
- Treat every `implemented` edge as apply-time. Surface it as an unresolved apply blocker in the
  packet/tasks and set `apply_eligible: false`; do not block proposal generation or manufacture
  implementation evidence.
- Reject non-behavior `specs-synced`/`archived` edges.

For each change:

- One intent and verifiable finish.
- One to three capabilities normally.
- For four/five, provide `sizing_exception.rationale` and `validation_strategy`.
- Reject more than five.
- More than ten atomic seeds requires `atomic_fanout_exception` with the exact count and a revised
  root forward-test obligation; do not split a coherent legacy change merely to silence guidance.

When a later stage is present, derive schema-1.2 gate state from
`assets/gate-state.template.json` and one verifier-backed schema-1.1 receipt per predecessor from
`assets/outcome-receipt.template.json`. Copy `assets/gate-trust-policy.template.json` to a
deliberately selected path outside the project root, pin each absolute verifier executable by
SHA-256, and place its byte-addressed evidence artifacts inside the project. Replace every
placeholder; pass the policy by an explicitly absolute path. Receipts are current project state,
not roadmap-generation claims.

### 6. Build artifact source contracts

For proposal, each capability specs brief, design, and tasks, provide:

1. Must Read
2. Related Read
3. Negative and Deferred Read
4. Resolution Notes

Every requirement seed must additionally cite direct Must Read sections. A capability bucket is
not sufficient. Keep behavioral evidence in specs and technical constraints in design/tasks.
If independent QA adds evidence to a preserved legacy winner, record every added change/section
and coverage capability link in `source_evidence_corrections`. Bind the current indexed content
digest, exact artifact uses, exact affected seeds, rationale, disposition, and correction digest.
For a corrected seed, use a `source-correction` requirement refinement that cites the same section
as direct Must Read evidence. An added coverage link also requires the capability's own matching
source reference. If QA promotes an existing `related` section to `required`, record the exact old
and new classes on one and only one accountable correction; the
projection restores the old class when checking the preserved winner. The validator rejects
deletions, downgrades, incomplete bindings, duplicate owners, and unrecorded additions or
promotions.

Validate the full winner:

```bash
python3 scripts/validate_roadmap.py \
  --roadmap <winner>/roadmap.json \
  --index <run-dir>/source-index.json \
  --strict \
  --output <winner>/validation.json
```

Then repeat root, middle, and high-risk tests against the revised full roadmap. Each revised entry
binds the final change, packet, roadmap expansion, and atomic operation digests. The selected
winner must independently quality-PASS all three revised roles; historical winner gaps may remain
FAIL when the revised evidence proves they were corrected.

To break the initial evidence/bootstrap cycle, resolve only a declared revised
root/middle/high-risk representative with:

```bash
python3 scripts/resolve_packet.py \
  --root <project-root> \
  --roadmap <winner>/roadmap.json \
  --index <run-dir>/source-index.json \
  --change <declared-representative> \
  --forward-test-bootstrap \
  --format markdown
```

This mode permits only the still-missing selection/forward-evidence closure. It remains strict on
all other errors and warnings, source freshness, normative seeds, declared role membership, and
live main-spec preconditions. Its machine output is
`kind: forward-test-bootstrap-workspace`, `propose_eligible: false`; it contains evidence
materialization inputs and the fixed four-command replay, never ordinary `artifacts`,
`operation_handoffs`, or refinement contracts. Ordinary propose resolution requires
`kind: resolved-change-packet`, `propose_eligible: true`.
Bootstrap still surfaces every direct `implemented` dependency as an `UNVERIFIED` apply-time
precondition at the top level and in acceptance evidence. It sets `apply_eligible: false` while
such a blocker remains; the fixed replay cannot certify implementation outcomes.

### 7. Render the winner

```bash
python3 scripts/render_outputs.py \
  --roadmap <winner>/roadmap.json \
  --index <run-dir>/source-index.json \
  --output <final-output>
```

Generated outputs include:

- `roadmap.md`
- `coverage.md`
- `packets/<order>-<change>.md`
- `selection/outlines/*.json`
- `selection/validation/*.json`
- `selection/evaluation.json`
- `selection/forward-tests/<phase>/<candidate>/<role>/`
- `selection/winner.json`
- `render-manifest.json`

The manifest owns generated payload paths by digest (without self-hashing). A later render deletes
an obsolete generated file only when the previous manifest recorded it and it remains unchanged.
Digest reads and unlink use the pinned output-root descriptor, open every ancestor with
`O_NOFOLLOW`, verify inode/link count, and unlink relative to the pinned parent descriptor. Edited,
replaced, hard-linked, symlinked, and user-created files are preserved.

### 8. Resolve immediately before propose

```bash
python3 scripts/resolve_packet.py \
  --root <project-root> \
  --roadmap <final-output>/roadmap.json \
  --index <final-output>/source-index.json \
  --change <change-name> \
  [--gate-state <gate-state-dir>/<stage-gate>.json] \
  [--gate-trust-policy /absolute/external/path/gate-trust-policy.json] \
  --format markdown
```

Stop on any non-zero exit. The resolver replays original discovery and rejects added/deleted
Markdown members before resolving excerpts. Every ordinary propose, including a first-stage
change, rejects a target that already has a canonical dated archive; only the explicitly
non-propose forward-test bootstrap mode skips that real target-state check. It strictly validates
all live specs even when no stage gate applies. Source excerpts come from the stable bytes used for
freshness and carry their own digest. Main-spec checks preserve the complete fence-aware document
envelope: title, Purpose, H2 order, non-Requirements sections, Requirements interstitials, and
exact requirement order/body. For a stage-gated
change, it rejects duplicate or
unexpected gate states and proves the complete predecessor milestone from authoritative state:
each requirement gate is exactly `archived`, the active change is absent, exactly one real dated
archive exists, and archived deltas match roadmap operations. It discovers every real archived
roadmap change other than the propose target—including independent overlays whose canonical order
is higher than the target—and requires each archived overlay's declared dependencies to be
archived. It folds all discovered deltas in canonical roadmap
order and OpenSpec 1.6 application order `RENAMED → REMOVED → MODIFIED → ADDED`. It starts from the
complete ordered brownfield snapshot or an inferred empty greenfield baseline; unknown
rename/modify/remove sources fail. Current requirement order, name set, and every normalized raw
block must exactly equal the complete fold, so extra greenfield requirements and missing/drifted
untouched brownfield requirements fail. Pure rename changes only the heading and moves the target
to the end; an adjacent MODIFIED then replaces the exact block. It rejects missing touched specs
and placeholder Purpose directives and includes every discovered archive tree in the complete
archive-set digest. A REMOVED operation makes only its requirement absent and its archived
reason/migration must exactly match the roadmap operation. Invalid UTF-8 and archive stat races are
structured failures. Strict spec validation must pass. Every receipt binds that complete digest, and
each supplemental check is rerun by the exact externally pinned verifier against the canonical
evidence envelope and exact 40/64-hex revision bound by receipt, evidence, verifier CLI input, and
verifier JSON output. A missing or relative trust-policy path fails closed. Self-attestation and
`strict-validation` as a supplemental evidence kind are rejected. Missing, stale, incomplete, or
drifted gate state blocks propose.
Before success, repeat authority and byte-revision checks. The target archive precondition is the
final filesystem check, after strict, ordinary, phase, archive, main-spec, and source terminal
checks.
Re-index/replan rather than searching for similar prose.

Read resolved material in proposal → specs → design → tasks order, including all three read classes,
resolution notes, and each seed's direct evidence. Use the exact
change/capability/requirement-operation mapping. For MODIFIED and RENAMED operations, carry the
current full requirement block and exact Scenario names; for REMOVED, carry reason/migration and
the expected absence descriptor.
Then invoke `openspec-propose`.

After generation:

```bash
openspec validate <change-name> --strict --json
```

Compare artifacts with packet obligations and confirm no out-of-scope or deferred behavior leaked.

## Completion gates

Do not finish until:

- At least three anonymous outlines and their strict reports are preserved.
- A non-vetoed winner and complete evaluation/borrow evidence are saved.
- Winner expansion matches the selected outline projection.
- Every preserved-winner source evidence addition and coverage-link addition closes exactly
  through the QA-approved correction ledger; no original evidence, link, or coverage class moves.
- Native summaries close exact operation cardinality; preserved legacy v1 slots close their
  declared operation-type set, permit atomic fan-out, and retain unique parsed identities.
- Skill commit/tree provenance matches the executing checkout.
- Every later populated stage has one complete milestone gate and every target root has its direct
  phase edge.
- Full strict validation has no errors or warnings.
- Every indexed section has one explicit coverage assignment.
- Every assignment exactly matches the validated provenance registry.
- Every seed has direct evidence.
- Every non-removal operation and seed has a one-to-one name match.
- Touched-existing snapshots close exactly, first-touch live SHA matches, and main-spec/source
  resolvers pass against current files.
- Required historical roles and revised-winner root/middle/high-risk roles are preserved as
  replayable files with raw strict JSON, real archive/post validation, raw/remediated closed-world
  state digests, auditable Purpose remediation, and independent verdicts.
- `expansion_verified` is true only after projection, compatibility, refinement, historical
  comparison, and revised-expansion checks all close.
- Before calling the roadmap sequence complete, cumulative replay has proven every dependency-order
  baseline transition; local representative replay alone is explicitly labeled provisional.

Report selected outline, rejected alternatives, vetoes, borrow record, warnings, source digest,
OpenSpec version, output paths, and next ready change.
