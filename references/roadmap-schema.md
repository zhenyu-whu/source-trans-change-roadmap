# Canonical roadmap schema 1.1

## Contents

1. Top-level contract
2. Source references and reading contracts
3. Main specs baseline
4. Capabilities and impacts
5. Typed dependencies and sizing
6. Artifact brief
7. Phase guardrails
8. Coverage assignments
9. Outline and selection evidence
10. Freshness semantics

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

## Source references and reading contracts

A reference contains:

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
      "to": "New requirement"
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

Every seed must have direct references. The specs-level source contract cannot replace them.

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
  "source_refs": []
}
```

Use `negative-and-deferred-read` references with `use_for: deferred`.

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

- Required must link to an in-scope capability and a Must Read reference.
- Related must have a Related Read reference.
- Deferred must have a Negative and Deferred Read reference.
- Unassigned must have no capability link and no roadmap reference.

The exhaustive inventory is a human assignment gate, not keyword-based semantic classification.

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
deterministic validator. The evaluation covers every outline, selects a non-vetoed winner, and
records corrections. The winner projection must equal the full roadmap's capability/DAG/coverage
projection. Every borrowed mechanism records source candidate, evidence, application, and
successful revalidation.

## Freshness semantics

`resolve_packet.py` reindexes source files and verifies whole-file, source-set, section,
heading/anchor, and digest identity. It also checks live main specs and requirement-operation
preconditions. Any mismatch exits non-zero. Explicit historical alias warnings remain non-blocking.
