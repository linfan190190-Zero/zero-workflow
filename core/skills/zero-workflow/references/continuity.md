# Continuity & Drift-Proof State Model (Schema 2)

Zero Workflow inherits the battle-tested pull-only state engine of Project Continuity v0.4.4.

## 1. Shared Authorities (One Truth Across All Agents)

```text
<repo>/
├── MISSION.md                  # Goal Anchor: core goal, deliverables [D#], non-goals [N#], mode
├── PLAN.md                     # Phases [P#], current phase, single highest-priority next step
├── ACCEPTANCE.md               # Observable acceptance criteria [A#]
├── ARCHITECTURE.md             # Modular shelf layout, module registry, dependency rules
├── PROJECT_STATUS.md           # Single writable current-state authority (CLI-managed block)
└── .zero-workflow/
    ├── config.json             # Project continuity configuration (committed)
    ├── goal-state.json         # Confirmed definition hashes + drift audits (committed when goals enabled)
    ├── index.json              # Bounded inventory of active workstreams (committed)
    ├── workstreams/*.json      # Full focused workstream details (pulled ONLY on explicit resume --id)
    ├── archive/YYYY-MM/*.json  # Completed/cancelled workstreams (excluded from active index)
    ├── handoffs/               # Optional focused handoffs (private/.gitignore or shared/)
    └── hosts/<host>/           # Per-Agent local bindings & dispatch logs (.gitignore)
```

## 2. Single CLI Write Path for `PROJECT_STATUS.md` (Anti-Desync Lock)

- **NEVER hand-edit the `<!-- zero-workflow:managed:start -->` ... `<!-- zero-workflow:managed:end -->` block** in `PROJECT_STATUS.md` via `edit_file` or `write_file`. Hand-editing causes `PROJECT_STATUS.md` and `.zero-workflow/index.json` / `.zero-workflow/workstreams/*.json` to drift out of sync, breaking `resume --id` in future chats.
- Only the **总工程师 (Chief Engineer)** persists durable state, and ALWAYS through the CLI:
  - Active / in-progress / pending-acceptance milestones: `python <cli> --root <repo> checkpoint --id <workstream-id> --title ... --state ... --goal ... --summary ... --next ...`
  - Completed / cancelled workstreams: `python <cli> --root <repo> finish --id <workstream-id> --state completed --summary ...`
- Durable human commentary belongs strictly outside the managed block (under `## Human notes`).

## 3. Fresh-Start & Pull-Only Contract

- **No lifecycle hooks & zero startup push**: Never inject old workstream details automatically at chat start.
- **Per-work-unit re-routing**: A continuity hit in turn 1 expires when turn 1 ends; re-evaluate every new request independently.
- **Explicit focused restore**: Run `capabilities --json` at most once per work unit. Load detail ONLY via `resume --id <workstream-id>`. If the ID is unknown, list candidates once, resolve a unique match from the request and current files, or ask only when genuinely ambiguous.
- **Carryover verification**: Every restored record is treated as unverified carryover until current files/authorities confirm it.

## 4. Goal Anchor: Single-Product Repo vs. Multi-Work Workspace

- **Single-product repository** (building one evolving software product):
  - `init` enables Goal Anchor by default and creates `MISSION.md`, `PLAN.md`, and `ACCEPTANCE.md`.
  - `confirm-goals` locks canonical SHA-256 hashes of `MISSION.md` (core goal, deliverables, non-goals, mode), `PLAN.md` (phase definitions), and `ACCEPTANCE.md` (criterion wording).
  - If any locked definition changes without re-confirmation, the anchor enters `unconfirmed_or_changed` quarantine until the user explicitly re-confirms.
  - Use `drift-check` at phase boundaries, scope decisions, or before finalization; `finalize-check` passes only when definitions remain confirmed, all criteria are checked, zero active/blocked workstreams remain, and the latest drift verdict is `aligned`.
- **Multi-work workspace** (e.g., a video studio or content workshop producing many independent deliverables inside one repository):
  - Set `## Project mode` in root `MISSION.md` to `ongoing` (aliases `continuous`, `multi-work`, `studio` are also normalized to `ongoing`).
  - Keep root `MISSION.md` / `PLAN.md` / `ACCEPTANCE.md` as the stable studio/workspace charter — **do NOT force rewriting or re-locking root `MISSION.md` for every individual film or piece**.
  - Treat each piece as its own workstream (`--id <piece-slug>`) anchored to that piece's own spec file (e.g., `films/<slug>/STORYBOARD.md`) passed via `--reference` in `checkpoint`, and pass that piece's Final Goal + Stage Goal directly to the Independent Reviewer.

## 5. Read-Only Compatibility with Legacy Workflow Owners

If a repository already uses `manage-development-workflow` (`.codex/development-workflow.json` or its `PROJECT_STATUS.md` schema), `STATE.md`, or `.project-continuity/`, Zero Workflow detects the foreign owner in `capabilities` and treats it as **read-only** until explicitly migrated — never creating a competing writable status file.

## 6. CLI Quick Reference (Black-Box Usage)

All commands print JSON and accept `--root <repo>` before or after the subcommand. Do **not** read `scripts/src/zero_workflow/*.py` internals to check flags — use this cheatsheet or `<subcommand> --help`.

- `init [--name NAME] [--summary TEXT] [--hosts antigravity,claude-code,codex] [--no-goals]` — Initialize repo, Goal Anchor templates, host wiring, and `.gitignore`.
- `capabilities --json` — Read-only project state & active workstream IDs.
- `resume [--id ID] --json` — Inventory (without `--id`) or focused workstream detail (with `--id`).
- `checkpoint --id ID --title T --goal G --summary S --next N [--state active|blocked|pending_acceptance|needs_reconciliation] [--decision D]... [--blocker B]... [--reference R]... [--deliverable D]... [--phase P] [--acceptance A]... [--alignment TEXT]` — Sole write path for active state (use `handoff` with the same flags to also write a handoff doc).
- `finish --id ID --summary S [--state completed|cancelled]` — Archive finished workstream into `.zero-workflow/archive/YYYY-MM/`.
- `confirm-goals` / `anchor --json` / `finalize-check` — Lock goal hashes / inspect quarantine & criteria / verify finalization gate (`ready: true`).
- `drift-check --phase P --priority-next TEXT --verdict aligned|warning|drifted [--deliverable D]... [--acceptance A]... [--risk R]...` — Record bounded Goal Drift Check.
- `hygiene-check --json` / `doctor [--host antigravity] --json` — Repo cleanliness, shelf alignment, `_scratch/` leak check, and binding diagnostics.
- `discover --host <host> --json` / `bind --host <host> --role <role> --engine <engine> --model <model> [--effort LVL] [--scope both|project|global]` — Real engine/model discovery and per-host binding.
