---
name: zero-workflow
description: >-
  Product-grade multi-agent orchestration, drift-proof project continuity, open engine/model routing,
  and repository architecture hygiene across Antigravity, Claude Code, and Codex. Activate ONLY inside
  repositories initialized with `.zero-workflow/config.json`, OR when the user explicitly asks to
  initialize, configure models/engines, diagnose, or administer Zero Workflow. Never trigger for
  ordinary chats or uninitialized directories.
---

# Zero Workflow

Use Zero Workflow to build maintainable, modular products without long-task drift or Demo shortcuts. Keep ordinary small edits fast and lightweight; activate the full **总工程师（`brain`）+ 执行工程师（`builder`）+ 独立审查员（`reviewer`）** loop only when the task genuinely needs it. Always explain status, options, and recommendations in plain user-friendly language rather than raw internal codes.

## Activation gate (strict anti-pollution)

1. **Uninitialized workspace or casual chat**: If `.zero-workflow/config.json` does NOT exist in the active project root AND the user did not ask to initialize/configure Zero Workflow, **do nothing** — bypass completely without calling CLI or loading references.
2. **Initialized product repository**: Re-evaluate every user work unit independently (prior routing never sticks to the next request). Choose one route:
   - **Bypass**: Simple Q&A, 1-file trivial fix, typo, or preview → finish directly without CLI or subagents.
   - **Authority-Only**: Single-turn self-contained update to one existing authority → finish and update that owning file once.
   - **Product-Build**: New feature, module refactor, multi-step architecture work, or production setup (including producing a new film/deliverable) → run the loop below.
   - **Resume / Drift-Audit**: Request depends on prior durable state, must persist for a later chat, or may drift from confirmed goals → run `capabilities --json` once, then focused `resume --id <id>` (never inject history passively at task start).
   - **Administration**: Initialize, discover/bind engines & models, sync host adapters, or run `doctor`.

## First-time initialization & model bootstrap (4 core roles, real models only)

Zero Workflow ships with **unbound** engine/model slots and **built-in drift prevention** (`init` automatically enables `MISSION.md` / `PLAN.md` / `ACCEPTANCE.md` — never ask the user whether to "enable Goal Anchor"). Before starting ANY multi-step `Product-Build` or creative production task, **ALWAYS check `.zero-workflow/hosts/<active-host>/bindings.json` first** — if any required role (`brain`, `researcher`, `builder`, `reviewer`) is `null`, stop and complete this bootstrap before executing the task:

1. **Discover real local agents & models**:
   - Run `python <cli> discover --host <active-host> --json`.
   - If `sandbox_restricted` is `true`, re-run `discover` once outside the sandbox so real local CLIs (`claude`, `codex`, `agy`), real model caches (`~/.codex/models_cache.json`, `~/.claude/settings.json`), and `agy models` can be read accurately.
   - If the user is in `/swarm`, also call `swarm(action="models", all=true)` to read all real Antigravity client models.
   - **Never fabricate models** and **never display uninstalled tools**.
2. **Present two compact 3-column plain-language tables** (see [references/model-routing.md](references/model-routing.md) for the exact format):
   - **Table 1 (`Agent | 形态 | 可用模型与思考程度`)**: List ONLY detected, usable agents (`available_agents`), clearly stating `客户端（当前）` vs `CLI（命令行）`, their real models, and supported thinking/effort levels. Include this exact collaboration note underneath:
     > **协同说明**：当前客户端可直接调动自身内置代理；若要跨软件联动（如让 Antigravity、Claude Code、Codex 互相派活）或单独指定精确模型与思考程度，需安装对应 CLI（或在 `/swarm` 中直接分配）。
   - **Table 2 (`岗位（权限） | Agent | 具体模型 · 思考程度`)**: Exactly the **4 core engineering roles** (`总工程师` / `技术调研员` / `执行工程师` / `独立审查员`), NO optional-replacement column, NO raw jargon (`native`/`orchestrator`/`read-only`/`workspace-write`/`Flash`/`Pro`/`系统自动档`). Display concrete model + thinking level on every row (for Antigravity client `inherit`, display the actual active main model name & thinking level if known, e.g., `<当前主模型> · 高思考`).
   - **Numbered choices**: Give 2-3 clear numbered options matching detected agents plus custom override.
3. **Persist once confirmed**: Save via `bind` (including `--effort` when applicable) into `.zero-workflow/hosts/<host>/bindings.json` and the global host template. Never prompt again unless the user asks to swap a model.

## Product-Build loop (总工程师 + 执行工程师 + 独立审查员)

When executing a `Product-Build` task:

1. **总工程师定目标与边界 (`brain`)**: Read `ARCHITECTURE.md` and the active Goal Anchor — for a **single-product repository**, align with root `MISSION.md` / `PLAN.md` / `ACCEPTANCE.md`; for a **multi-work workspace** (such as a video studio producing many independent films), keep root `MISSION.md` as the stable workspace charter and use each piece's own `STORYBOARD.md` or task spec as the workstream goal anchor without forcing root `MISSION.md` re-confirmation per piece. Define exact module ownership, file allowlist, interface contract, and observable stage acceptance criteria.
2. **技术调研（可选，只读 `researcher`）**: Delegate codebase/doc fact-finding to **技术调研员 (`zw-researcher`)** without mutating files.
3. **执行工程师按阶段实施（范围写入 `builder`，跨大阶段换新实例）**: Delegate ONE clearly bounded phase at a time to **执行工程师 (`zw-builder`)** with the file allowlist, interface contract, project API cheatsheets (if any), and Anti-Demo rules. **Spawn a fresh Execution Engineer when crossing major phase boundaries** (e.g., Tone Frame → Full Film Production, or Core Engine → UI Integration) so context never balloons across phases. For cross-agent CLI execution (`claude-cli` / `codex-cli` / `agy-cli`), invoke `python <cli> dispatch --role builder ...` (never hand-assemble shell strings).
4. **目标对齐式独立审核（强制只读 `reviewer`，每次必开新实例）**: Delegate review to a **brand-new 独立审查员 (`zw-reviewer`)** for EVERY review pass. **Never conduct uninformed blind critique**: the Chief Engineer MUST pass 3 inputs in every review brief:
   - **① 最终目标 (Final Goal)**: What the completed product/work must achieve for the user.
   - **② 本阶段目标 (Stage Goal)**: Exact acceptance boundary for this milestone (and what belongs to later phases).
   - **③ 本次实际成品 (Actual Deliverable)**: Changed files + rendered outputs/screenshots + real check/test results.
   Fix all `MUST-FIX` findings before accepting; do not let reviewers invent out-of-scope nitpicks.
5. **仓库卫生与唯一 CLI 状态落盘**: Run `python <cli> --root <repo> hygiene-check` to verify no stray root files, unregistered top-level directories, or competing status files. Only the Chief Engineer updates project state, and **NEVER hand-edit the `<!-- zero-workflow:managed:start -->` block in `PROJECT_STATUS.md` via `edit_file` / `write_file`** — ALWAYS persist via `python <cli> --root <repo> checkpoint` or `finish` so `PROJECT_STATUS.md`, `.zero-workflow/index.json`, and `.zero-workflow/workstreams/*.json` remain strictly synchronized (use the CLI quick reference in [references/continuity.md](references/continuity.md) or `<cmd> --help` — never read CLI internals).

## On-demand references (load only what this work unit needs)

- Multi-agent task contracts, phase-boundary hygiene, goal-aligned review brief, and cross-CLI safety locks → [references/orchestration.md](references/orchestration.md)
- Blank model slots, real engine/model discovery, plain-language table contract, live swaps → [references/model-routing.md](references/model-routing.md)
- Schema 2 continuity state, CLI-only status writes, single-product vs multi-work Goal Anchor, legacy adapters → [references/continuity.md](references/continuity.md)
- Modular architecture contract, Anti-Demo production gate, two-zone `_scratch/` policy, hygiene checks → [references/architecture-gate.md](references/architecture-gate.md)
- Authorized production deployment safety, minimal deployable units, rollback baseline → [references/release-safety.md](references/release-safety.md)

## Hard invariants

- **One project, one shared truth; dedicated host folders**: Each project lives in its own repository with a single shared status authority (`PROJECT_STATUS.md`) written ONLY by the Chief Engineer via CLI (`checkpoint` / `finish`), while each Agent stores its own local bindings/logs under `.zero-workflow/hosts/<host>/`.
- **Anti-recursion**: If `ZERO_WORKFLOW_WORKER=1` is set in the environment, act strictly as a leaf worker — never spawn another agent or mutate `PROJECT_STATUS.md`.
- **Black-box CLI discipline**: Treat `zero_workflow.py` strictly as an executable black-box CLI. Never read `scripts/src/zero_workflow/*.py`, `scripts/adapters/**`, or `scripts/core/**` source code during ordinary project work — consult the CLI quick reference in [references/continuity.md](references/continuity.md) or run `python <cli> <subcommand> --help` when unsure of flags.
- **External actions**: Goal confirmation and continuity checks never authorize production writes, deployments, publishing, or paid external operations.
