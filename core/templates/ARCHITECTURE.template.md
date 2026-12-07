# Architecture

> Living skeleton: register top-level shelves and module boundaries before adding files. `hygiene-check` enforces that top-level directories match this map.

## Directory shelves

- `src/` — Core production modules (strict Anti-Demo gate)
- `tests/` — Automated tests and fixtures
- `docs/` — Durable product & technical documentation
- `scripts/` — Repeatable build/ops utilities
- `_scratch/` — Ignored temporary spikes & experiments (never imported by formal code)

## Module registry

| Module | Responsibility | Public Entry | Allowed Dependencies |
| --- | --- | --- | --- |
| `src/core` | TODO: Core domain logic | TODO | Standard library only |

## Architectural guardrails

1. Keep source/config templates, runtime artifacts, and live business data separate.
2. Register every new top-level directory or core module here before writing files into it.
3. No mocks/fake data masquerading as production code outside `tests/`; no hardcoded local paths or secrets.
