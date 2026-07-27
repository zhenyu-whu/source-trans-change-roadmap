# Capability, change, dependency, and phase rules

## Contents

1. Capability
2. Capability impact and requirement operation
3. Change sizing
4. Milestone and enabler
5. Main-spec baseline and lifecycle
6. Typed direct dependencies
7. Source-reading and coverage gates
8. Phase-sensitive fixtures and permissions
9. Spec-writing boundary

## Capability

A capability is a durable, behavior-first OpenSpec spec boundary. It describes what a user,
operator, client, or integrated system can observe or verify.

Use:

- Lowercase kebab-case.
- One focused responsibility that remains meaningful across releases.
- Explicit included and excluded behavior.
- Testable requirement and scenario seeds.

Avoid phases, services, packages, databases, technologies, or whole-product buckets.

## Capability impact and requirement operation

Keep the spec-level effect separate from requirement-level delta operations.

`capability_effect`:

- `introduce`: create a capability spec that is absent from live main specs.
- `evolve`: change a capability spec that is present in live main specs.
- `retire`: remove behavior from a capability spec that is present in live main specs.

`requirement_ops`:

- `ADDED`
- `MODIFIED`
- `REMOVED`
- `RENAMED`, with explicit `from`, `to`, and `migration_constraint`

An `introduce` impact may contain only `ADDED`. A `retire` impact contains only `REMOVED`.
Each ADDED/MODIFIED target and RENAMED `to` target maps to exactly one same-name seed; REMOVED
maps to no seed. No seed may exist without a matching non-removal operation.

Within one capability impact, each requirement identity belongs to one operation only. Treat
MODIFIED as consuming and producing the same identity, REMOVED and RENAMED.from as consuming a
base identity, and ADDED and RENAMED.to as producing a target identity. Reject collisions across
operations, repeated rename sources or targets, and `RENAMED.from == RENAMED.to`.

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

Use `stop-and-replan` on mismatch. For each impact, record `expected_base.state`,
`expected_base.spec_path`, and snapshot digest when applicable.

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

Allowed gates are `artifacts-complete`, `implemented`, `specs-synced`, and `archived`.
A `behavior-baseline` edge requires `specs-synced` or `archived`.

List only direct prerequisites. If A depends on B and B depends on C, do not also add A → C
unless it is independently necessary; the validator rejects redundant transitive edges.
Dependencies live in `roadmap.json`, never invented `.openspec.yaml` fields.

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
`#### Scenario:`. More than ten requirement seeds remains a split warning.
