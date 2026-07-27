# Canonical roadmap schema 1.1

## Contents

1. Top-level contract
2. Source discovery and references
3. Main specs baseline
4. Capabilities and impacts
5. Typed dependencies and sizing
6. Artifact brief
7. Phase guardrails
8. Coverage assignments
9. Outline and selection evidence
10. Freshness and rendering semantics

## Top-level contract

`roadmap.json` is the editable truth. Generated Markdown is not.

Required fields:

| Field | Meaning |
| --- | --- |
| `schema_version` | `"1.1"` |
| `kind` | `"openspec-change-roadmap"` |
| `roadmap_id` | Stable kebab-case ID |
| `title` | Human title |
| `lens` | Selected lens, disclosed only after blind selection |
| `planning_profile` | `generic` or `decision-engine` validation profile |
| `stage_order` | Unique, ordered stage IDs used by changes, milestones, and guardrails |
| `openspec` | Local CLI version and schema |
| `main_specs_baseline` | Snapshot or propose-time recomputation protocol |
| `source_set_digest` | Exact digest from `source-index.json` |
| `source_authority` | Ranked source precedence |
| `capabilities` | Durable behavior boundaries |
| `changes` | Ordered behavior changes |
| `enablers` | Embedded non-delta prerequisites |
| `milestones` | Multi-change outcomes |
| `deferred` | Deliberately postponed scope |
| `phase_guardrails` | Phase/fixture/permission boundaries |
| `coverage.assignments` | Exhaustive source-section inventory |
| `selection_evidence` | Anonymous outlines, validations, evaluation, winner |

Unknown fields are rejected at the roadmap, capability, change, impact, guardrail, coverage, and
selection boundaries. Put explanatory prose in the documented rationale/notes fields.

## Source discovery and references

`source-index.json` schema 1.1 preserves the original discovery operation in `source_inputs`.
Descriptors are deterministic `file`, `directory` (`**/*.md`), or project-relative `glob`
records. The resolver replays them, so an added or deleted Markdown member is source-set drift.
Sources outside the project root are rejected unless the operator explicitly passes
`--allow-outside-root`; that opt-in produces non-portable absolute descriptors.

Any normalized non-empty content before the first Markdown heading, including YAML frontmatter,
is indexed as a synthetic `Document preamble` section and must receive a coverage assignment.

A source reference contains:

```json
{
  "doc_id": "doc-...",
  "section_id": "sec-...",
  "content_sha256": "<indexed section digest>",
  "use_for": "specs",
  "read_class": "must-read",
  "rationale": "Direct evidence for this behavior."
}
```

Allowed `use_for`: `capability`, `proposal`, `specs`, `design`, `tasks`, `enabler`,
`milestone`, and `deferred`.

Each proposal/spec/design/tasks group has:

```json
{
  "source_contract": {
    "must_read": [],
    "related_read": [],
    "negative_and_deferred_read": [],
    "resolution_notes": [
      "Resolve product behavior before related technical context."
    ]
  }
}
```

`must_read` cannot be empty. Related and negative/deferred may be empty only when the reviewed
source set genuinely has no such section. Bucket and `read_class` must agree.

## Main specs baseline

Propose-time recomputation:

```json
{
  "mode": "recompute-at-propose",
  "spec_root": "openspec/specs",
  "on_mismatch": "stop-and-replan",
  "required_checks": [
    "capability-spec-existence",
    "content-sha256",
    "requirement-headings"
  ]
}
```

Snapshot mode also requires `captured_at`. Each present `expected_base` must contain a SHA-256.
Absent bases use `sha256: null`.

## Capabilities and impacts

Capability:

```json
{
  "id": "decision-flow-authoring",
  "title": "Decision flow authoring",
  "purpose": "Create and maintain a validated decision-flow draft.",
  "lifecycle": "new",
  "introduced_by": "build-core-decision-flow",
  "includes": ["Draft graph editing"],
  "excludes": ["Runtime publication"],
  "source_refs": []
}
```

Change impact:

```json
{
  "capability": "decision-flow-authoring",
  "capability_effect": "introduce",
  "requirement_ops": [
    {
      "op": "ADDED",
      "requirement": "Persist a valid draft"
    },
    {
      "op": "RENAMED",
      "from": "Old requirement",
      "to": "New requirement",
      "migration_constraint": "Preserve old-name compatibility during migration."
    }
  ],
  "expected_base": {
    "state": "absent",
    "spec_path": "openspec/specs/decision-flow-authoring/spec.md",
    "sha256": null
  }
}
```

Keep `capability_effect` (`introduce`, `evolve`, `retire`) separate from requirement operations
(`ADDED`, `MODIFIED`, `REMOVED`, `RENAMED`).

Each ADDED/MODIFIED target and each RENAMED `to` target has exactly one same-name requirement seed.
RENAMED also requires a non-empty migration constraint. REMOVED has no replacement seed. A
`retire` impact contains only REMOVED operations and its specs brief has no seeds.

Operation identity is exclusive per capability impact: no two operations may consume or produce
the same requirement name, and a produced target cannot also be another operation's consumed
base. MODIFIED may consume and reproduce its own identity. Rename source/target equality,
duplicate rename sources, and target collisions are invalid.

## Typed dependencies and sizing

```json
{
  "change": "prepare-core-decision-resources",
  "type": "implementation",
  "gate": "implemented",
  "rationale": "The editor selects prepared fixtures."
}
```

Only the six documented dependency types are allowed. Use direct edges only. A later capability
touch requires a direct `behavior-baseline` edge at `specs-synced` or `archived`.

A four- or five-capability change adds:

```json
{
  "sizing_exception": {
    "rationale": "The impacts form one atomic externally verifiable outcome.",
    "validation_strategy": [
      "Forward-test every capability delta.",
      "Run strict OpenSpec validation."
    ]
  }
}
```

More than five impacts is invalid.

## Artifact brief

Every touched capability has exactly one specs brief:

```json
{
  "capability": "decision-flow-authoring",
  "source_contract": {
    "must_read": [],
    "related_read": [],
    "negative_and_deferred_read": [],
    "resolution_notes": []
  },
  "requirement_seeds": [
    {
      "name": "Persist a decision-flow draft",
      "behavior": "The system persists a valid draft without publishing it.",
      "scenario_obligations": [
        "A valid save succeeds",
        "An invalid reference is rejected"
      ],
      "source_refs": [
        {
          "doc_id": "doc-...",
          "section_id": "sec-...",
          "content_sha256": "<digest>",
          "use_for": "specs",
          "read_class": "must-read",
          "rationale": "Direct seed evidence."
        }
      ]
    }
  ]
}
```

Every non-removal seed must have direct references. The specs-level source contract cannot replace
them. Seeds and operations are checked in both directions; an unmatched operation or seed is
invalid.

## Phase guardrails

```json
{
  "id": "p0-list-fixture-boundary",
  "current_stage": "p0",
  "allowed": ["Bootstrap deterministic list fixtures"],
  "deferred_stage": "p1",
  "deferred": ["Interactive list maintenance"],
  "high_risk_permissions": [
    "List mutation requires the P1 high-risk permission boundary"
  ],
  "fixture_policy": {
    "resource": "list",
    "mode": "bootstrap-only",
    "interactive_maintenance": false
  },
  "permission_boundary": {
    "stage": "p1",
    "protected_operations": [
      "list-mutation",
      "credential-management",
      "high-risk-switches"
    ]
  },
  "source_refs": []
}
```

Both stages must exist in `stage_order`, and the deferred stage must occur strictly later. The
`decision-engine` profile requires the structured `p0-list-fixture-boundary` shown above. Use
`negative-and-deferred-read` references with `use_for: deferred`.

## Coverage assignments

Classify every indexed section exactly once:

```json
{
  "section_id": "sec-...",
  "classification": "required",
  "capabilities": ["decision-flow-authoring"],
  "rationale": "Directly governs an in-scope behavior."
}
```

Allowed classifications: `required`, `related`, `deferred`, `unassigned`.

- Required must link to an in-scope capability and have exactly Must Read provenance.
- Related must have exactly Related Read provenance.
- Deferred must have exactly Negative and Deferred Read provenance.
- Unassigned must have no capability link and no validated roadmap provenance.

Only references that pass field, document, section, digest, `use_for`, and `read_class` validation
enter the provenance registry. Arbitrary metadata cannot satisfy coverage. The exhaustive
inventory is a human assignment gate, not keyword-based semantic classification.
Capability, enabler, and milestone `source_refs` may carry any valid read class so supporting
objects can own related context; deferred references remain class-fixed and coverage must still
match the exact provenance class.

## Outline and selection evidence

Generate compact `openspec-roadmap-outline` objects before full roadmaps. An outline contains:

- Anonymous ID; no lens, author, worker, or prompt.
- Capability boundaries and lifecycle.
- Change DAG with typed direct dependencies and impact/operation summaries.
- Evidence section IDs.
- Exhaustive four-way coverage summary and capability links.

The selected full roadmap embeds:

```json
{
  "selection_evidence": {
    "protocol": "anonymous-outline-v1",
    "outlines": [],
    "validations": [],
    "evaluation": {},
    "winner": {
      "anonymous_id": "A",
      "outline_sha256": "<digest>",
      "expansion_verified": true
    },
    "borrow_record": []
  }
}
```

Preserve at least three valid outlines. Each validation report and digest must match the
deterministic validator. The evaluation covers every outline exactly once and selects a
non-vetoed candidate that also exists in the preserved outlines. The winner must identify that
same candidate, use a lowercase 64-character digest, and equal the full roadmap's
capability/DAG/coverage projection after sorting order-insensitive capability, change, evidence,
coverage, and link collections; its digest still binds the preserved outline's exact array order.
Every borrowed mechanism records source candidate, evidence, application, and successful
revalidation.

## Freshness and rendering semantics

`resolve_packet.py` replays original discovery descriptors, reindexes all current members, and
verifies membership, whole-file, source-set, section, heading/anchor, and digest identity. It also
checks live main specs and requirement-operation preconditions. Any mismatch exits non-zero.
Explicit historical alias warnings remain non-blocking.

`render-manifest.json.generated_files` records every renderer-owned payload path and digest (the
manifest does not self-hash). On the next render, a stale file is removed only when the prior
manifest owned it, its current digest still matches, every parent is a real directory, and the
leaf is the same regular file opened without following symlinks. Symlinks, user-created files, and
edited files are preserved.
