# Multi-Agent Orchestration & Cross-CLI Dispatch Protocol

## 1. Engineering Role Topology

| Role (Slot ID) | Engineering Title | Access Mode | Responsibility | Prohibited Actions |
| --- | --- | --- | --- | --- |
| `brain` (Lead Session) | **总工程师** (Chief Engineer) | Orchestrator | Goal & architecture planning, phase scoping, dispatching, acceptance verdict, sole CLI state persistence (`checkpoint`/`finish`) | Drowning in bulk boilerplate edits; skipping independent review on substantial deliverables; hand-editing `PROJECT_STATUS.md` managed block |
| `researcher` (`zw-researcher`) | **技术调研员** (Technical Researcher) | `read-only` | Codebase discovery, call-graph tracing, doc/API fact-finding | Editing files, running destructive shell commands |
| `builder` (`zw-builder`) | **执行工程师** (Execution Engineer) | `workspace-write` | Implementing one scoped phase/module within the Chief Engineer's allowlist, writing & running verification | Modifying files outside allowlist, mutating `PROJECT_STATUS.md`, leaving Demo shortcuts, dragging one worker across unrelated major phases |
| `reviewer` (`zw-reviewer`) | **独立审查员** (Independent Reviewer) | `read-only` | Goal-aligned independent audit against Final Goal, Stage Goal, `ARCHITECTURE.md`, and Anti-Demo rules | Editing any file; uninformed blind critique; nitpicking future-phase items or unrequested style rules |

## 2. Phase-Boundary Fresh Subagent Policy (Context Hygiene)

- **Fresh Execution Engineer per major phase**: Reuse the same `zw-builder` only for tightly coupled fixes inside the *same* phase (e.g., fixing 1-2 review findings on the current milestone). Whenever moving across a major phase boundary (e.g., Tone Frame → Full Production, Backend Core → Frontend Integration), spawn a **fresh `zw-builder`** with a concise phase brief and file pointers so context never bloats past safe token budgets or triggers API retries.
- **Brand-new Independent Reviewer per audit pass**: ALWAYS spawn a **fresh `zw-reviewer`** for every review pass (never reuse an earlier reviewer's session). Independence comes from authoring separation and fresh verification, NOT from hiding goals.

## 3. Standard Work Package Contract (Chief Engineer -> Execution Engineer)

Every delegation prompt from the Chief Engineer to `builder` MUST state:

1. **Final Goal & Stage Objective**: The overarching product/work goal plus the exact bounded outcome for this phase.
2. **Module & File Allowlist**: Which Lego block in `ARCHITECTURE.md` is owned and which files may be touched.
3. **Interface Contract & Quick Reference**: Expected inputs/outputs, invariants, and any project API cheatsheets (`API速查.md`, etc.) to avoid scanning engine internals.
4. **Acceptance Evidence**: Exact commands, renders, or observable checks that prove completion.
5. **Non-Goals / Do-Not-Touch**: Explicit guardrails to prevent scope creep.

## 4. Goal-Aligned Independent Review Brief (Chief Engineer -> Independent Reviewer)

Every audit delegation to `reviewer` MUST replace blind critique with **目标对齐式独立审核** by passing 3 mandatory inputs:

1. **最终目标 (Final Goal)**: What the final product/work must achieve for the user.
2. **本阶段目标 (Stage Goal)**: The exact acceptance criteria for this milestone (and what intentionally belongs to later phases).
3. **本次实际成品 (Actual Deliverable)**: Exact changed files, rendered outputs/screenshots, and real verification/check outputs.

## 5. Standard Hand-Back Contract (Worker -> Chief Engineer)

Every worker returns a compact structured summary:

- **Result**: `PASS` / `BLOCKED` / `NEEDS_DECISION` + 1-2 sentence conclusion.
- **Changes / Artifacts**: Exact modified or created file paths (none for read-only roles).
- **Evidence**: Exact commands run and verified outputs (never claim checks not actually run).
- **Findings / Residual Risks**: For `reviewer`, strictly grouped into `MUST-FIX` / `SHOULD-FIX` / `CONSIDER` with `file:line` or frame references tied to Final/Stage Goal impact.

## 6. Cross-Agent CLI Dispatch — 5 Hard Safety Locks

When a role is bound to an external engine (`claude-cli`, `codex-cli`, or `agy-cli`) instead of `native`, dispatch MUST go through `python <cli> --root <repo> dispatch --role <role> ...` which enforces:

1. **Anti-Recursion Lock**: Injects `ZERO_WORKFLOW_WORKER=1`, strips nested skills/persistence (`--disable-slash-commands --no-session-persistence` for Claude, `--ephemeral` for Codex), and forbids external workers from dispatching further agents or mutating `PROJECT_STATUS.md`.
2. **Write Serialization / Worktree Isolation**: Read-only roles (`researcher`, `reviewer`) may run in parallel (including cross-vendor goal-aligned dual-audit). Write roles (`builder`) acquire a workspace write lock by default; concurrent writes require separate Git worktrees (`--worktree`).
3. **System-Enforced Read-Only**: Read-only roles pass hard CLI flags (`--allowedTools "Read,Grep,Glob" --permission-mode plan` for Claude; `-a never exec ... -s read-only --skip-git-repo-check` for Codex; `--mode plan --sandbox` for Antigravity).
4. **Windows-Safe UTF-8 Transport**: Invokes `.cmd`/`.exe` directly via `subprocess.run(..., shell=False)` and passes prompts over UTF-8 `stdin` (bypassing PowerShell `.ps1` ExecutionPolicy and the ~8KB `cmd.exe` command-line limit).
5. **Timeout, Budget & Fallback**: Enforces hard timeout (default 600s, configurable) and optional `--max-budget-usd` (Claude). On engine auth/quota/network error, returns structured diagnostics so the Chief Engineer can cleanly fall back to `native` or inform the user.
