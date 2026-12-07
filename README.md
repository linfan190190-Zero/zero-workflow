# Zero Workflow (`zero-workflow`)

**产品级多代理编排、跨对话防漂移与架构整洁框架。**

`Zero Workflow` 面向 **Antigravity、Claude Code、Codex** 三端，以**单一核心仓库 + 各 Agent 专属适配目录**维护：

- **同一产品，同一份仓库，唯一真相源**：无论用哪个 Agent 打开同一个产品项目，共享同一套 `MISSION.md` / `PLAN.md` / `ACCEPTANCE.md` / `ARCHITECTURE.md` / `PROJECT_STATUS.md` 与 `.zero-workflow/` 连续性内核（仅由总工程师通过 CLI `checkpoint` / `finish` 写入）；各 Agent 的模型/引擎绑定与运行日志严格隔离在 `.zero-workflow/hosts/<host>/`（已 `.gitignore`），互不覆盖、零污染。
- **工程化四角色 + 目标对齐式独立审核**：采用直白易懂的工程化分工——**总工程师**（`brain`）、**技术调研员**（`researcher`）、**执行工程师**（`builder`，跨大阶段换新实例防上下文膨胀）、**独立审查员**（`reviewer`，每次必开新实例，基于“最终目标 + 本阶段目标 + 实际成品”开展目标对齐式独立审核，杜绝脱离目标的无上下文挑刺）。
- **空白模型槽位 + 首次双维度自检**：源码与插件绝不写死厂商或模型名。首次注入时自动探测本机可用引擎（`native`、`claude-cli`、`codex-cli`、`agy-cli`）与真实模型，推荐组合并由用户一次性确认后按宿主落盘，后续免重复打断且随时可换。
- **跨智能体协同调度（5 道硬安全锁）**：支持当前总工程师通过非交互 CLI 调度本机其他智能体跑指定模型（例如 Antigravity 做总工程师，派 Codex 写模块、派 Claude Code 做强制只读独立审查），内置防递归锁、写串行/Worktree 隔离、系统级只读约束、UTF-8 stdin 传参和超时/降级保护。
- **按项目激活、零被动污染**：在 Antigravity 中以独立插件分发（可一键启停），但在未初始化的普通目录与闲聊中保持静默；仅在明确 `init` 的产品仓库内按 4 档路由启用完整产品级闭环，并区分单产品仓库与多作品工作区的目标锚定规则。
- **拒绝 Demo 偷懒，像乐高和图书馆书架一样建产品**：`ARCHITECTURE.md` 演进式模块契约 + 只读 `reviewer` 反 Demo 门禁 + `hygiene-check` 仓库卫生守卫 + 按需加载的发布安全规范。

## 目录总览

```text
zero-workflow/
├── ARCHITECTURE.md           # 本仓库自身的模块登记与依赖边界
├── core/
│   ├── skills/zero-workflow/ # 核心 Skill 与按需参考规范
│   ├── roles/                # 宿主无关角色源（模型槽位全部留空）
│   ├── templates/            # 项目初始化模板
│   └── schema/               # 空白槽位 Schema
├── src/zero_workflow/        # 模块化 Python 3.10+ 标准库内核（零第三方依赖）
├── cli/zero_workflow.py      # 统一 CLI 入口
├── adapters/                 # 各 Agent 专属适配目录（新增 Agent 只加一个子目录）
│   ├── antigravity/
│   ├── claude-code/
│   └── codex/
└── tests/                    # 全量自动化回归测试
```

## 快速开始

### 1. 首次双维度自检（探测本机可用引擎与模型）

```bash
python cli/zero_workflow.py discover --host antigravity --json
```

### 2. 为当前宿主绑定角色引擎与模型

```bash
python cli/zero_workflow.py bind --host antigravity --role brain --engine native --model inherit
python cli/zero_workflow.py bind --host antigravity --role researcher --engine native --model inherit --mode read-only
python cli/zero_workflow.py bind --host antigravity --role builder --engine native --model inherit
python cli/zero_workflow.py bind --host antigravity --role reviewer --engine native --model inherit --mode read-only
```

### 3. 在目标产品仓库初始化（按项目显式启用）

```bash
python cli/zero_workflow.py --root "<repo-path>" init --name "<project-name>" --hosts antigravity,claude-code,codex
```

### 4. 部署/同步 Antigravity 独立插件

```bash
python cli/zero_workflow.py sync-host --host antigravity
```

### 5. 运行测试

```bash
python -m unittest discover -s tests -v
```
