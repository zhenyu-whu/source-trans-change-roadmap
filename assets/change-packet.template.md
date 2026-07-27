# Handoff Packet: <change title>

> Generated from canonical roadmap.json. Do not edit as a second truth.

- Change: `<change-name>`
- Source set: `<source_set_digest>`
- Main specs protocol: `<snapshot|recompute-at-propose>`
- Replay scope: `local synthetic baseline`; cumulative dependency-chain replay is a later final gate

## Propose contract

Resolve source freshness and live main specs first. Any mismatch stops propose.

## Dependency gates

- `<prior-change>` — `<type>` / `<gate>` — <direct-edge rationale>

## Stage gate inheritance

- Gate: `<stage-gate-id>` — `<direct|inherited>`
- Milestone: `<from-stage milestone>` with every required change/gate
- Anchor/path: `<this change> → ... → <after-change>`
- Resolver receipt: `--gate-state <stage-gate-id>.json`
- External verifier policy:
  `--gate-trust-policy /absolute/path/outside/project/gate-trust-policy.json`
- Authority: every predecessor change is absent from active changes, present exactly once under
  `openspec/changes/archive/YYYY-MM-DD-<change>`, bound into the complete archive-set digest, and
  verified from byte-addressed evidence by a content-pinned external executable

## Capability impacts

### `<capability>`

- Effect: `<introduce|evolve|retire>`
- Requirement ops: `<ADDED|MODIFIED|REMOVED|RENAMED>` with exact target names
- Seed mapping: every ADDED/MODIFIED/RENAMED.to target has one same-name seed; REMOVED has none
- Removal contract: every REMOVED block carries exact non-empty `Reason` and `Migration`
- Markdown structure: headings and REMOVED metadata count only outside length-matched backtick or
  tilde fences; Reason/Migration each occur exactly once before the first Scenario
- Rename migration: `<required migration constraint for RENAMED>`
- Identity gate: no base/target identity is claimed by two operations; rename from/to differ;
  the one legal shared-identity chain is adjacent `RENAMED(old→new)` immediately followed by
  `MODIFIED(new)`
- Expected base: `<present|absent>` at `<spec-path>`
- Live operation handoff: include the current full requirement block and Scenario names for
  MODIFIED/RENAMED, plus exact expected post-state
- Refinement: `<native-summary|legacy-slot digest> → <operation digest> → <seed digest|null>`
- Refinement kind/rationale: `<exact|split|source-correction>` / `<why>`

## Sizing exception

<Required for four or five affected capabilities; forbidden as an excuse for unrelated intents.>

For more than ten atomic seeds, show the exact-count `atomic_fanout_exception` and revised root
forward-test obligation.

## Artifact source packet

Repeat this source contract for proposal, each capability spec, design, and tasks.

### Must Read

<content-addressed references>

### Related Read

<content-addressed references>

### Negative and Deferred Read

<content-addressed references>

### Resolution Notes

<authority, ambiguity, and phase-resolution instructions>

For every requirement seed, include separate direct Must Read references.

## Phase boundary

- P0 list data: fixture/bootstrap only.
- P1: interactive list maintenance.
- High-risk list mutation and capability switches: P1 permission boundary.
- Structured fixture policy: `list / bootstrap-only / interactive_maintenance=false`.
- Structured P1 protection: `list-mutation`, `credential-management`, `high-risk-switches`.

## Freshness resolver

Run `resolve_packet.py`. It replays the original source discovery and rejects membership drift.
For a later-stage change it also proves every predecessor milestone from real archived directories,
strict-valid current main specs, and byte-bound outcome receipts. A non-zero exit requires
re-indexing/replanning or refreshed authoritative receipts;
do not search for similar prose, accept a changed main spec, or bypass an incomplete phase gate.

When building the first revised root/middle/high-risk replay evidence before
`selection_evidence` exists, use the narrowly scoped resolver mode:

```bash
python3 scripts/resolve_packet.py \
  --root <project-root> \
  --roadmap <roadmap.json> \
  --index <source-index.json> \
  --change <declared-representative> \
  --forward-test-bootstrap \
  --format markdown
```

This mode is not a propose bypass: it rejects non-representatives, source drift, live-main-spec
drift, and every warning outside the intentionally incomplete selection-evidence closure.
Its output must be `kind: forward-test-bootstrap-workspace` with `propose_eligible: false` and no
ordinary artifacts/handoffs. Only ordinary `resolved-change-packet` output is propose-eligible.
