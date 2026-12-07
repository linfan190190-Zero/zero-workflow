# Architecture — Zero Workflow

> 本文档是 `zero-workflow` 自身的模块地图与依赖契约（图书馆书架总目录 + 乐高积木说明书）。

## 目录分区（书架分类）

| 顶层目录 | 分区定位 | 允许存放 | 禁止存放 |
| --- | --- | --- | --- |
| `core/` | 单一权威规范资产 | Skill 入口、参考文档、空白角色定义、项目模板、Schema | 具体厂商模型硬编码、本机绝对路径、运行时状态 |
| `src/` | 纯 Python 标准库内核 | `zero_workflow` 模块化包（零第三方依赖） | 临时测试脚本、宿主专属打包产物 |
| `cli/` | 薄入口脚本 | 仅转发调用 `src/zero_workflow/cli.py` | 业务逻辑实现 |
| `adapters/` | 各 Agent 专属适配目录 | 每个宿主独立一个子目录（`antigravity/`、`claude-code/`、`codex/`） | 跨宿主耦合逻辑、修改其他宿主目录的代码 |
| `tests/` | 自动化验证套件 | 单元测试、集成测试、Mock 调度回归测试 | 生产代码、真实敏感凭证 |
| `_scratch/` | 隔离实验区（`.gitignore`） | 临时探索、Spike 原型 | 被正式模块 `import` 或提交进 Git |

## 模块登记表（`src/zero_workflow/`）

| 模块 | 单一职责 | 允许依赖的内部模块 |
| --- | --- | --- |
| `errors.py` | 统一异常类型与退出码常量 | 无 |
| `paths.py` | 项目根发现、路径越界拦截、原子写入、文件锁 | `errors` |
| `state.py` | Schema 2 三层连续性状态（`config`/`index`/`workstreams`/`archive`）与只读兼容旧适配器 | `errors`, `paths` |
| `goals.py` | Goal Anchor（`MISSION`/`PLAN`/`ACCEPTANCE`）哈希锁定、漂移检查与验收门禁 | `errors`, `paths`, `state` |
| `hygiene.py` | 仓库卫生体检（根目录散落文件、架构登记比对、双状态冲突检测） | `errors`, `paths`, `state` |
| `discovery.py` | 双维度自检（探测本机可用 CLI 引擎与可用模型，生成推荐矩阵） | `errors` |
| `bindings.py` | 分宿主绑定管理（全局主模板 + 项目内 `.zero-workflow/hosts/<host>/` 镜像） | `errors`, `paths`, `discovery` |
| `dispatch.py` | 跨智能体 CLI 调度执行器（5 道硬安全锁：防递归、写锁、强只读、UTF-8 stdin、超时降级） | `errors`, `paths`, `bindings` |
| `hosts.py` | 协调 `adapters/<host>/` 同步到单一项目仓专属目录与 Antigravity 插件目录 | `errors`, `paths`, `bindings` |
| `cli.py` | 参数解析与子命令编排 | 上述全部业务模块 |

## 依赖方向硬规则

1. `core/` 是纯数据与文档，不依赖代码；`src/` 向上服务 `cli/` 和 `adapters/`。
2. `adapters/<host>/` 之间严格隔离，禁止互相导入；新增宿主只需新增 `adapters/<new-host>/` 并注册到 `hosts.py`。
3. 严禁出现循环依赖；所有写入操作必须限制在目标根目录或显式宿主配置目录内。
