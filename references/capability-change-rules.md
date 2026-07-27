# Capability, change, dependency, and phase rules

## Contents

1. OpenSpec 1.6 research basis
2. Capability
3. Capability impact and requirement operation
4. Change sizing
5. Milestone and enabler
6. Main-spec baseline and lifecycle
7. Typed direct dependencies
8. Stage outcome gates
9. Source-reading and coverage gates
10. Phase-sensitive fixtures and permissions
11. Spec-writing boundary

## OpenSpec 1.6 research basis

This skill derives its semantics from fixed OpenSpec `v1.6.0` sources, not a moving branch:

- [Concepts](https://github.com/Fission-AI/OpenSpec/blob/v1.6.0/docs/concepts.md) defines specs as
  the current behavior source of truth, changes as self-contained proposed modifications, delta
  specs as the brownfield edit model, and archive as the merge/preservation boundary.
- [The built-in spec-driven schema](https://github.com/Fission-AI/OpenSpec/blob/v1.6.0/schemas/spec-driven/schema.yaml)
  defines the artifact dependency graph. Schema dependencies are creation enablers, not delivery
  outcome claims.
- [Writing Good Specs](https://github.com/Fission-AI/OpenSpec/blob/v1.6.0/docs/writing-specs.md)
  requires observable behavior, testable scenarios, correct delta operations, and one focused
  intent per change.
- [Workflows](https://github.com/Fission-AI/OpenSpec/blob/v1.6.0/docs/workflows.md) treats actions as
  fluid and supports parallel focused changes; verify reviews implementation against artifacts.
- [Reviewing a Change](https://github.com/Fission-AI/OpenSpec/blob/v1.6.0/docs/reviewing-changes.md)
  reviews proposal, delta specs, and tasks in causal order and checks task-to-requirement trace.

Therefore a capability is the durable behavior/spec boundary, while a change is a small temporal
delivery unit. The roadmap DAG orders focused changes; the OpenSpec schema orders artifacts inside
one change. Stage outcome gates are this roadmap's explicit safety overlay, not a redefinition of
OpenSpec's fluid artifact workflow. Handoffs preserve exact source and live-spec context so
`/opsx:propose` need not reconstruct authority from summaries.

## Capability

A capability is a durable, behavior-first OpenSpec spec boundary. It describes what a user,
operator, client, or integrated system can observe or verify.

Use:

- Lowercase kebab-case.
- One focused responsibility that remains meaningful across releases.
- Explicit included and excluded behavior.
- A substantive Purpose. Reject empty/abbreviated marker values, marker-prefixed directives such as
  `FIXME:`/`TODO:`/`XXX:`, template insertion text, angle-bracket placeholders, and the generated
  archive placeholder. Do not reject substantive prose merely because it mentions TODO.
- Testable requirement and scenario seeds.

Avoid phases, services, packages, databases, technologies, or whole-product buckets.

## Capability impact and requirement operation

Keep the spec-level effect separate from requirement-level delta operations.

`capability_effect`:

- `introduce`: create a capability spec that is absent from live main specs.
- `evolve`: change a capability spec that is present in live main specs.
- `retire`: reserve the intent to remove an entire capability when the pinned OpenSpec runtime
  supports an executable whole-spec retirement workflow.

`requirement_ops`:

- `ADDED`
- `MODIFIED`
- `REMOVED`, with exact non-empty `reason` and `migration`
- `RENAMED`, with explicit `from`, `to`, and `migration_constraint`

An `introduce` impact may contain only `ADDED`. A future executable `retire` impact may contain
only `REMOVED`.
Each ADDED/MODIFIED target and RENAMED `to` target maps to exactly one same-name seed; REMOVED
maps to no seed. No seed may exist without a matching non-removal operation.

OpenSpec 1.6.x cannot archive a spec with zero requirements and has no whole-capability delete
operation. Therefore every `retire` impact fails before artifact generation under 1.6.x. A partial
REMOVED change uses `capability_effect: evolve`; an evolve change that would leave zero
requirements also fails before replay. Never use `--skip-specs` plus manual file deletion to
simulate retirement.

Within one capability impact, each requirement identity belongs to one operation only. Treat
MODIFIED as consuming and producing the same identity, REMOVED and RENAMED.from as consuming a
base identity, and ADDED and RENAMED.to as producing a target identity. Reject collisions across
operations, repeated rename sources or targets, and `RENAMED.from == RENAMED.to`.
Reject leading/trailing whitespace before identity matching.

One ordered exception is legal: adjacent `RENAMED(old→new)` followed immediately by
`MODIFIED(new)`. The baseline must contain `old`; archive applies rename before modification; the
final seed and exact Scenario list belong to `new`. Reverse order, an intervening operation,
duplicate claims, and any third operation claiming either identity fail in roadmap validation,
resolver preconditions, and replay closure.

Without that adjacent MODIFIED, RENAMED is heading-only: at propose time the `new` seed's normalized
behavior and exact Scenario titles must equal the live `old` block, while the handoff preserves its
complete raw body.

Native compact outlines preserve content-addressed requirement summaries. Full roadmaps map every
summary to same-change, same-capability, same-operation-type atomic operations, and every operation
to its exact seed digest. A preserved legacy outline maps its operation index/type slot instead;
never invent summary prose and claim it was in the legacy outline.

For historical forward replay only, a preserved legacy v1 slot asserts operation-type presence,
not block cardinality. Every declared type must occur at least once, no undeclared type may occur,
and all parsed requirement identities must be unique. A single legacy ADDED slot may expand to
several ADDED blocks. Native historical and revised-expanded replay remain exact.

## Change sizing

A change is a temporal, reviewable delivery unit with:

- One sentence of intent.
- At least one capability impact under default `spec-driven`.
- Clear in/out scope.
- One independently verifiable finish.
- Proposal/specs/design/tasks source contracts.

One to three affected capabilities is the normal range. Four or five require
`sizing_exception.rationale` and a concrete `validation_strategy`, including forward-testing.
More than five is invalid. A sizing exception does not excuse unrelated intents.

More than ten atomic seeds requires an exact-count `atomic_fanout_exception`, makes that change the
revised root forward-test representative, and requires independent revised evidence. Do not split
a coherent selected change only to suppress guidance.

Do not create default `spec-driven` changes solely for repository scaffolding, CI, schema
migrations, libraries, or runtime plumbing. Embed those as enablers in a behavior change.

## Milestone and enabler

A milestone is an outcome checkpoint composed of ordered changes. It is not a change.

An enabler is non-behavioral work required by behavior changes, such as:

- Repository/runtime foundation.
- Protocol generation.
- Shared fixtures.
- Database or deployment plumbing.
- Compatibility tooling.

Keep it in `enablers[]`, link it bidirectionally to supported changes, and place implementation
decisions/tasks in those changes.

## Main-spec baseline and lifecycle

Record one `main_specs_baseline`:

- `snapshot`: capture live spec state and SHA-256; propose must match it.
- `recompute-at-propose`: re-read live spec existence, digest, and requirement headings immediately
  before propose.

For every capability whose lifecycle is `existing` and that is touched anywhere in the roadmap,
embed exactly one complete before-image in `main_specs_baseline.snapshots[]` with `capability`,
canonical `spec_path`, SHA-256, and exact UTF-8 bytes encoded as strict Base64. `captured_at` is
required when this set is non-empty. The snapshot set must equal the touched-existing capability
set; all-new roadmaps may omit both `snapshots` and `captured_at`. A new capability's inferred
baseline is the empty requirement sequence.

Use `stop-and-replan` on mismatch. On the first brownfield touch, the live file SHA-256 must still
equal its embedded before-image even in `recompute-at-propose` mode. For each impact, record
`expected_base.state`, `expected_base.spec_path`, and snapshot digest when applicable.

For a new capability:

1. Exactly one change uses `capability_effect: introduce`.
2. `introduced_by` names that change.
3. Every later touch directly depends on the previous touching change.
4. That edge must be `type: behavior-baseline` with gate `specs-synced` or `archived`.

Do not replace the direct last-touch edge with dependency closure.

## Typed direct dependencies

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
A `behavior-baseline` edge requires `specs-synced` or `archived`.

Authority scope is part of the dependency contract:

- `behavior-baseline` at `specs-synced` or `archived` is propose-time. Because a bare sync claim is
  not an external trust root, this resolver requires the stronger unique real archive/no-active-
  twin proof for either gate, then cumulatively verifies the exact live main-spec result.
- A non-behavior edge at `artifacts-complete` is propose-time. A content-pinned active tree is
  accepted only when `.openspec.yaml`, proposal, design, tasks, and exact roadmap delta closure are
  non-empty/closed, the schema binding is exact, and pinned
  `openspec validate <change> --strict --json` passes. A complete archive is stronger authority.
- Every `implemented` edge is apply-time, regardless of dependency type. Proposal resolution
  emits an `UNVERIFIED` task/apply precondition and `apply_eligible: false`; it never self-certifies
  execution.
- Non-behavior `specs-synced`/`archived` edges are invalid. Use behavior-baseline for behavior
  lineage or an accurately typed artifact/implementation dependency.

Every archived authority, including phase-gate archives, preserves non-empty `.openspec.yaml`,
`proposal.md`, `design.md`, and `tasks.md`, an exact schema binding, and exact delta capability/file
closure. Artifact metadata, delta parsing, and the tree digest come from one stable pinned
directory snapshot.

List only direct prerequisites. If A depends on B and B depends on C, do not also add A → C
unless it is independently necessary; the validator rejects redundant transitive edges.
Dependencies live in `roadmap.json`, never invented `.openspec.yaml` fields.

The transitive-edge exception is narrow: only a computed immediate capability last-touch
behavior-baseline edge and a validated target-stage-root phase edge may remain direct. Labeling an
arbitrary edge with either type does not grant the exception.

## Stage outcome gates

Every populated stage after the first has one gate from the preceding populated stage. Its
requirements and linked milestone both contain every and only change in the predecessor stage.
`after_change` is the direct DAG anchor, not proof that the whole milestone completed.

Each target-stage root directly depends on the anchor through `phase-gate/outcome-verified`.
Non-roots inherit it. Every requirement gate is exactly `archived`. Before resolving any
target/later change, provide one current schema-1.2 gate state with exactly one schema-1.1
outcome-receipt
reference per required predecessor. The resolver proves that each required predecessor is absent
from active changes and appears under exactly one real `archive/YYYY-MM-DD-<change>` directory. It
also discovers every other real archived change belonging to the roadmap, excludes and rejects an
already archived propose target, validates each discovered archive independently against its
capability/operation keys, and requires every dependency of an archived overlay to be archived
with its declared stage gate applicable. Optional roadmap changes without an archive are skipped;
optional archived changes are authoritative and cannot be ignored.

Start each cumulative fold from the complete ordered embedded before-image for a touched existing
capability, or from an empty ordered sequence for a new capability. Fold changes in canonical
roadmap order and, within each change, the real OpenSpec 1.6 application order
`RENAMED → REMOVED → MODIFIED → ADDED`. Unknown rename/modify/remove sources fail closed; there is
no presence-only state. A pure rename changes only the heading and appends the target at the end,
matching OpenSpec 1.6; a following MODIFIED supplies the exact replacement block.

Compare the current main spec with the complete folded result: requirement order, name set, and
every normalized raw requirement block must match exactly. This preserves untouched brownfield
requirements and rejects unplanned requirements on introduced capabilities. REMOVED requires only
its named requirement to be absent and its archived `reason`/`migration` to match the roadmap
operation exactly by identity, independent of block order. Metadata is trimmed, single-line, and
Unicode-codepoint exact. Every touched capability retains a readable canonical UTF-8 main spec and
a substantive Purpose. Invalid UTF-8 and enumerate/stat races are structured failures. The
complete archive-set digest contains every discovered roadmap archive, including independent
overlays whose `order` is higher than the current target.

It then runs strict spec validation and reruns every supplemental `required_evidence` check through
an externally selected verifier whose absolute executable and SHA-256 are pinned by a policy
outside the project root. The policy argument itself must be explicitly absolute. Receipt and
canonical evidence envelope carry the same lowercase 40/64-hex revision; the resolver passes that
revision to the verifier and accepts only exact JSON output that returns it unchanged.

Independently of stage gates, every ordinary propose rejects a target that already has a canonical
dated archive. This also applies to first-stage changes. Only the explicit forward-test bootstrap
mode, whose result is never propose-eligible, skips the real target-archive precondition.

`strict-validation`, `implemented`, `specs-synced`, and `archived` are reserved authority, not
supplemental evidence IDs. Self-attestations cannot substitute for archive, current-spec state, or
external verifier output bound to byte-addressed evidence. Missing, duplicate, unexpected, stale,
incomplete, or drifted gate state/policy/evidence blocks propose.

## Source-reading and coverage gates

Every artifact uses:

- Must Read
- Related Read
- Negative and Deferred Read
- Resolution Notes

Every requirement seed also carries its own direct Must Read source references. A capability-level
bucket cannot substitute for seed evidence.

Explicitly classify every indexed section, including synthetic preambles, as `required`, `related`,
`deferred`, or `unassigned`. Link required sections to in-scope capabilities. A required section
must resolve only through Must Read; a related section only through Related Read; a deferred
section only through Negative and Deferred Read. An unassigned section cannot claim capability
relevance or have validated references elsewhere. Only references that pass document, section,
digest, use, and class checks count as provenance.
Capability, enabler, and milestone references may use the valid class appropriate to their
supporting context; deferred references remain fixed to Negative and Deferred Read.

This is an assignment gate, not semantic auto-classification. The planner must review the inventory.

## Phase-sensitive fixtures and permissions

When planning the decision-engine source set:

- P0 list data is a deterministic bootstrap/test fixture used by the sample flow.
- P0 may use only the minimum existing administrator path required to load that fixture.
- Interactive list maintenance belongs to P1.
- List mutation, credentials, and high-risk capability switches stay behind the P1 high-risk
  permission boundary.

Put these statements in a phase guardrail and in packet Negative and Deferred Read. Do not infer
P1 interactive administration from a P0 fixture requirement.

Declare an ordered `stage_order`; guardrail `deferred_stage` must occur strictly after
`current_stage`. For `planning_profile: decision-engine`, use `p0-list-fixture-boundary` with a
structured bootstrap-only list `fixture_policy` and a P1 `permission_boundary` protecting
list-mutation, credential-management, and high-risk-switches.

For other products, apply the same pattern: separate fixture/bootstrap preparation from interactive
maintenance and preserve the source-defined permission phase.

## Spec-writing boundary

Send observable outcomes, interfaces, errors, permissions, and constraints to specs.

Send services, modules, tables, libraries, queues, protocols, deployment, migrations, and enablers
to design/tasks.

Every ADDED/MODIFIED requirement needs a SHALL or MUST body and at least one level-4
`#### Scenario:`.

OpenSpec delta headings are exact contracts: `## ADDED Requirements`, `## MODIFIED Requirements`,
`## REMOVED Requirements`, `## RENAMED Requirements`, `### Requirement: <name>`, and
`#### Scenario: <name>`. Do not rely on extra spaces or alternate heading levels.

Recognize structural headings, RENAMED `FROM`/`TO`, and REMOVED metadata only outside Markdown
fences. Support backtick and tilde fences with Markdown's marker-length closing rule; a shorter
inner marker cannot close a longer outer fence. Each REMOVED block contains exactly one non-empty
`**Reason**:` and one non-empty `**Migration**:` before its first real Scenario, both outside
fences. Both labels start at column zero with exactly that case and spelling; indented, lowercase,
or mixed-case lookalikes are body prose, not metadata. Both values are trimmed single-line strings
and archive comparison is exact without Unicode normalization. Fenced examples remain raw body
text and never create operations or satisfy metadata.
