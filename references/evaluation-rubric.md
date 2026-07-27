# Blind candidate evaluation rubric

## Blind protocol

1. From one baseline commit, run each isolated worker concurrently in its own Git worktree and
   have it write a compact outline first; do not expand full packets. For non-Git inputs, disclose
   the isolated-directory fallback.
2. Exclude outlines that fail deterministic strict validation.
3. Rename remaining outlines A/B/C and remove lens, author, worker, and prompt metadata.
4. Give the evaluator only source docs, `source-index.json`, anonymous outlines, and this rubric.
5. Do not disclose the intended winner, generation prompts, or prior critiques.
6. Evaluate vetoes before scores.
7. Select one outline. Do not average incompatible decompositions.
8. Expand only the winner into the full roadmap and packets.
9. Preserve anonymous outlines, exact validator reports, historical file-grained forward tests,
   independent verdicts, winner digest, and borrow record. Revalidate after any borrowed local
   mechanism.
10. After expanding the winner, repeat root/middle/high-risk against the revised full roadmap and
    bind the final change, packet, and atomic operation digests.

## Vetoes

Reject a candidate if any applies:

- A source reference is missing, ambiguous, or stale.
- A product/technical authority conflict is silently resolved.
- A dependency cycle exists.
- A dependency edge is redundant/transitive or lacks an allowed type.
- A default `spec-driven` change has no behavioral delta.
- A capability is merely a phase, service, database, framework, or broad product bucket.
- A later change modifies a newly introduced capability without a `specs-synced` or `archived`
  dependency gate on the previous touching change.
- A dependency assumes unsupported `.openspec.yaml` metadata.
- Required P0/MUST evidence is omitted without an explicit deferred record.
- A requirement seed lacks direct source evidence.
- A four/five-capability change lacks a sizing exception, or any change touches more than five.
- Representative generated OpenSpec artifacts fail strict validation.
- A later stage starts without a complete predecessor-milestone gate receipt.
- Native selected summaries do not close exact operations/seeds, or preserved legacy v1 slots fail
  declared-type coverage, permit undeclared types, or contain duplicate parsed identities.

## Weighted score

| Dimension | Weight | High-score evidence |
| --- | ---: | --- |
| Source fidelity | 25 | Exact evidence, correct authority, explicit conflicts/deferred scope |
| Capability quality | 20 | Stable behavior boundaries with clear inclusions/exclusions |
| Change sizing | 15 | One intent, reviewable deltas, independently verifiable outcomes |
| Dependency quality | 15 | Acyclic, minimal, semantically justified lifecycle gates |
| Propose readiness | 15 | Packets yield coherent proposal/spec/design/tasks and strict validation |
| Usability | 10 | Clear sequence, bounded packet context, low operator ambiguity |

Score each dimension from 0–5, multiply by its weight, and divide by 5 for a 100-point total.

## Required evaluator output

For each candidate provide:

- Veto findings.
- Weighted score by dimension.
- Three strongest decisions.
- Three material weaknesses.
- One source-coverage risk.
- One dependency/capability lifecycle risk.
- Forward-test result or the exact change packets that should be forward-tested.
- Required corrections, even when none.

Finish with:

- `selected_candidate`
- `selection_rationale`
- `required_corrections`
- `confidence`

Always preserve historical root/middle/high-risk tests for the provisional winner. If scores are
within five points, preserve all three for the runner-up too. Historical independent quality may
PASS or FAIL; retain the exact verdict and rationale. The selected outline must then pass all three
roles again after revised full-roadmap expansion.

Save the evaluator output as `selection/evaluation.json`; save the selected outline digest and
borrow record as `selection/winner.json`.

## Forward-test checks

- The evidence workspace contains `openspec/config.yaml`, the real change `.openspec.yaml`, and
  file-grained proposal/design/tasks/delta-spec paths.
- Proposal uses the exact change and capability names.
- Every touched capability has a delta spec.
- ADDED/MODIFIED requirements have SHALL/MUST bodies.
- Every requirement has at least one `#### Scenario:`.
- Behavior comes from specs evidence; technical detail stays in design/tasks.
- Tasks are ordered, verifiable, and traceable to requirements or design decisions.
- No packet out-of-scope work appears.
- `openspec validate <change> --strict --json` passes.
- Raw OpenSpec JSON is preserved byte-for-byte and binds the tested artifact set.
- Revised evidence binds final roadmap expansion, change, packet, and every atomic operation.

Record `strict_status` separately from `independent_quality_status`. A historical candidate can
strict-PASS and quality-FAIL (for example, scope leakage); do not overwrite that fact. Only the
selected candidate's three revised-expansion quality verdicts are required to PASS.
