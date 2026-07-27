# Handoff Packet: <change title>

> Generated from canonical roadmap.json. Do not edit as a second truth.

- Change: `<change-name>`
- Source set: `<source_set_digest>`
- Main specs protocol: `<snapshot|recompute-at-propose>`

## Propose contract

Resolve source freshness and live main specs first. Any mismatch stops propose.

## Dependency gates

- `<prior-change>` — `<type>` / `<gate>` — <direct-edge rationale>

## Capability impacts

### `<capability>`

- Effect: `<introduce|evolve|retire>`
- Requirement ops: `<ADDED|MODIFIED|REMOVED|RENAMED>` with exact target names
- Seed mapping: every ADDED/MODIFIED/RENAMED.to target has one same-name seed; REMOVED has none
- Rename migration: `<required migration constraint for RENAMED>`
- Identity gate: no base/target identity is claimed by two operations; rename from/to differ
- Expected base: `<present|absent>` at `<spec-path>`

## Sizing exception

<Required for four or five affected capabilities; forbidden as an excuse for unrelated intents.>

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
A non-zero exit requires re-indexing/replanning; do not search for similar prose or silently
accept a changed main spec.
