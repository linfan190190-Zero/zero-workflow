# Open Model Slots, Real Discovery & Plain-Language Binding

## 1. Four Core Engineering Role Slots (Zero Hardcoding)

The Zero Workflow core repository and distributed bundles keep every role slot **unbound** (`engine: null`, `model: null`, `reasoning_effort: null`). No vendor or model identifier is baked into `core/`.

The 4 core roles (keeping stable CLI slot IDs while displaying clear engineering titles):
- `brain` (**总工程师** — 定方案、拆阶段、派活、验收、唯一通过 CLI 更新 `PROJECT_STATUS.md`)
- `researcher` (**技术调研员** — 只看不改，查代码与文档)
- `builder` (**执行工程师** — 按阶段在批准范围内编写代码、素材与验证)
- `reviewer` (**独立审查员** — 只读目标对齐式独立审核，对照最终目标与阶段目标拦截真实缺陷与 Demo 偷懒)

## 2. Real-Only Bootstrap Discovery (`discover` -> `bind`)

On first use on a host (when `.zero-workflow/hosts/<host>/bindings.json` has unbound required slots):

1. **Discover real available engines, models, and reasoning effort levels**:
   - Run `python <cli> --root <repo> discover --host <host> --json`.
   - If `sandbox_restricted` is `true`, re-run `discover` once outside the sandbox so the tool can actually read:
     - `agy models` (when `agy` CLI is installed) → real Antigravity account models (e.g., Gemini 4 Neon, Carbon, etc.).
     - `~/.codex/models_cache.json` + `~/.codex/config.toml` → real Codex models & supported reasoning effort levels (`low`/`medium`/`high`/`xhigh`).
     - `~/.claude/settings.json` + `claude` CLI → real Claude models & effort levels (`low`/`medium`/`high`/`max`).
   - If active inside `/swarm`, call `swarm(action="models", all=true)` to list all real Antigravity client models.
   - **Never fabricate models** (never show fake `Flash` / `Pro` labels or vague `系统自动·快速档`).
   - **Never list uninstalled tools** in the user-facing table; show ONLY items in `available_agents`.

2. **Present the exact compact 3-column plain-language layout**:

   - **Table 1: `本机检测到的可用 Agent 与模型`** (`Agent | 形态 | 可用模型与思考程度`)
     - State clearly whether each detected entry is `客户端（当前）` or `CLI（命令行）`.
     - List real detected models and supported thinking/effort levels.
     - Directly underneath, display this collaboration note:
       > **协同说明**：当前客户端可直接调动自身内置代理；若要跨软件联动（如让 Antigravity、Claude Code、Codex 互相派活）或单独指定精确模型与思考程度，需安装对应 CLI（或在 `/swarm` 中直接分配）。

   - **Table 2: `推荐角色配置`** (`岗位（权限） | Agent | 具体模型 · 思考程度`)
     - Exactly 3 columns (no `可选替换` column) and exactly the 4 core engineering roles (`总工程师` / `技术调研员` / `执行工程师` / `独立审查员`).
     - Replace internal codes (`native`, `orchestrator`, `read-only`, `workspace-write`, `inherit`) with plain human Chinese and concrete model + thinking level (e.g., `Gemini 4 Neon · 高思考`, `Claude Opus 4.6 · 高思考`, `GPT-5.4 · 高思考`).
     - For Antigravity built-in subagents, bind `engine=native, model=inherit` by default so workers inherit the exact active main model rather than opaque tier names.

   - **Actionable numbered choices**:
     - Offer 2-3 simple numbered choices matching the detected agents, plus free-text customization.
     - Do **not** ask whether to enable Goal Anchor / `MISSION.md` — `init` already enables it by default.

3. **Confirm & persist once**:
   - Write confirmed bindings via `bind` (including `--effort` for CLI roles) into:
     - Project-local per-host folder: `.zero-workflow/hosts/<host>/bindings.json` (`.gitignore`d)
     - Global host template: `~/.zero-workflow/hosts/<host>/bindings.json` (if sandbox blocks global home write, inform the user once or run `bind` outside sandbox when saving the global template so future projects reuse it automatically)
   - For Claude Code host: also refreshes `.claude/agents/zw-*.md` inside the initialized repository (never touches `~/.claude/agents/`).

## 3. Shared Repository, Isolated Host Folders

When multiple Agents open the **same product repository**:

```text
<repo>/.zero-workflow/hosts/
├── antigravity/bindings.json   # Only read/written by Antigravity
├── claude-code/bindings.json   # Only read/written by Claude Code
└── codex/bindings.json         # Only read/written by Codex
```

Switching between Antigravity, Claude Code, and Codex on the same project never overwrites bindings and never creates Git noise.

## 4. Runtime Swaps & One-Off Overrides

- Permanent swap for a host: `python <cli> --root <repo> bind --host <host> --role <role> --engine <engine> --model <model> [--effort <level>]`.
- One-off override: The user can state in chat (e.g., "执行工程师这次改用 Codex 的 GPT-5.4 高思考") and the Chief Engineer passes `--engine` / `--model` explicitly to `dispatch` without mutating stored bindings.
