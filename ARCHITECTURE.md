# Architecture — Zero Dex / Zero Workflow

> 本文档是 `zero-workflow` 自身的模块地图与依赖契约（图书馆书架总目录 + 乐高积木说明书）。

## 目录分区（书架分类）

| 顶层目录 | 分区定位 | 允许存放 | 禁止存放 |
| --- | --- | --- | --- |
| `core/` | 单一权威规范资产 | Skill 入口、参考文档、空白角色定义、项目模板、Schema | 具体厂商模型硬编码、本机绝对路径、运行时状态 |
| `src/` | 纯 Python 标准库内核 | `zero_workflow` 模块化包（零第三方依赖） | 临时测试脚本、宿主专属打包产物 |
| `cli/` | 薄入口脚本 | 命令行、面板入口与白名单打包工具 | 业务逻辑实现 |
| `adapters/` | 各 Agent 专属适配目录 | 每个宿主独立一个子目录（`antigravity/`、`claude-code/`、`codex/`） | 跨宿主耦合逻辑、修改其他宿主目录的代码 |
| `tests/` | 自动化验证套件 | 单元测试、集成测试、Mock 调度回归测试 | 生产代码、真实敏感凭证 |
| `_scratch/` | 隔离实验区（`.gitignore`） | 临时探索、Spike 原型 | 被正式模块 `import` 或提交进 Git |

## 模块登记表（`src/zero_workflow/`）

| 模块 | 单一职责 | 允许依赖的内部模块 |
| --- | --- | --- |
| `errors.py` | 统一异常类型与退出码常量 | 无 |
| `paths.py` | 项目根发现、路径越界拦截、原子写入、文件锁 | `errors` |
| `state.py` | Schema 3 项目配置和兼容 Schema 2 的连续性记录（`config`/`index`/`workstreams`/`archive`）与只读兼容旧适配器 | `errors`, `paths` |
| `goals.py` | Goal Anchor（`MISSION`/`PLAN`/`ACCEPTANCE`）哈希锁定、漂移检查与验收门禁 | `errors`, `paths`, `state` |
| `hygiene.py` | 仓库卫生体检（根目录散落文件、架构登记比对、双状态冲突检测） | `errors`, `paths`, `state` |
| `discovery.py` | 双维度自检（探测本机可用 CLI 引擎与可用模型，生成推荐矩阵） | `errors` |
| `bindings.py` | 分宿主绑定管理（全局主模板 + 项目内 `.zero-workflow/hosts/<host>/` 镜像） | `errors`, `paths`, `discovery` |
| `dispatch.py` | 跨智能体 CLI 调度执行器（岗位检查、工作区串行、权限参数、超时和结果检查） | `errors`, `paths`, `bindings`, `bundle`, `client_runtime` |
| `hosts.py` | 协调 `adapters/<host>/` 同步到单一项目仓专属目录与 Antigravity 插件目录 | `errors`, `paths`, `bindings`, `bundle`, `client_runtime` |
| `config.py` | 七项能力注册、用户选择、配置迁移与备份 | state、paths、hosts、goals |
| `distribution.py` | 根据完整源码目录列出发布包与完整性校验共用的白名单文件清单 | 无 |
| `panel_check.py` | 轻量只读检查版本、平台、Python 兼容性、完整安装、面板/账号模块、运行态、桌面启动器与图标，及本机面板引导偏好读写 | distribution、paths、errors、config（仅写偏好） |
| `records.py` | 项目与个人经验、审查及发布证据 | config、paths、state |
| `bundle.py` | 版本化安装清单、预检、临时目录更新与安全卸载 | paths、errors |
| `clients.py`、`client_catalog.py` | 可信安装位置、进程识别、独立只读登录和模型查询、短时缓存 | discovery、client_runtime、errors |
| `project_sync.py` | 用户主动发现工作区、预览与确认、目录去重 | config、paths、errors |
| `client_runtime.py` | 只读选定账号的 CLI 启动参数，为每个子进程单独生成环境，账号目录不在项目内 | paths、errors |
| `accounts/` | `profiles` 负责账号变更、收起状态、历史纳管、实时额度与一键切换编排；`env_switch` 负责整机独立环境原子切换、进程安全检查、失败回滚与共享资产静默保留；`quota` 负责三端零 Token 消耗的实时额度采集与冷却缓存；`cleanup` 负责受管目录分阶段删除与回滚；`archives` 负责常规偏好归档；`inventory` 提供面板摘要与同 IP 软提醒；`endpoints` 提供固定检测地址 | client_runtime、errors、本模块 core 与 providers |
| `collaboration.py` | 组合项目配置和绑定、受限测试、只读汇总各宿主协作记录 | config、bindings、dispatch、clients、paths |
| `dex.py` | 桌面入口组合本机偏好、最近项目、客户端和账号管理 | project_sync、clients、client_catalog、accounts、config、state |
| `panel.py` | 本机 Web 入口、令牌鉴权、复用 CLI 业务服务 | dex、collaboration、config、records、state、hosts、bindings、goals、panel_check |
| `cli.py` | 参数解析与子命令编排 | 上述全部业务模块 |

## 依赖方向硬规则

1. `core/` 是声明式资产、文档和独立静态面板，不依赖代码；`src/` 向上服务 `cli/` 和 `adapters/`。
2. `adapters/<host>/` 之间严格隔离，禁止互相导入；新增宿主只需新增 `adapters/<new-host>/` 并注册到 `hosts.py`。
3. 严禁出现循环依赖；所有写入操作必须限制在目标根目录或显式宿主配置目录内。

## 配置边界

- config 是七项选择的唯一来源。宿主适配层只负责文件分发。面板不会保存第二份状态。
- 个人配置与项目目录分离。项目记录保存在 .zero-workflow，个人经验和面板运行时入口保存在用户目录。迁移备份仅恢复原配置。
- 核心服务通过参数接收项目目录。CLI 和面板校验用户选择，Agent 遵循对应模块说明。宿主权限及实际调用结果单独验证。

## 面板和技能分发

- `core/panel/panel.js` 处理导航和请求，language 提供界面文案和服务提示翻译，ui 提供通用组件，catalog 管理登录与模型选择，team 处理岗位配置、测试和记录，projects 管理项目草稿，sync 只处理显式同步，box 管理账号操作，book 管理经验。各模块只通过明确的调用入口接入面板。
- 桌面和项目共用同一套 Agent 核心，项目 Skill 镜像不分发 accounts，账号操作也不由 Agent 自动触发。独立源码、桌面插件和项目镜像通过 bundle 的受管清单更新。下载包从单一工程生成，不引用其他仓库或旧服务。
- 用户目录下 dex.json 保存语言、主题、最近访问及桌面面板引导偏好（`desktop_panel`），project-sync.json 管理增量同步与移除。项目绑定独立保存模型。账号选择与网络参数只在本机 ZeroBox 目录保存，探测和调度共用 client_runtime，项目镜像不提供账号写操作。handoff.js 使用已有 resume 服务按任务读取，交接内容不会自动发送。
