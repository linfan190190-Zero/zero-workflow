# Zero Dex 2.6.3 · Zero Workflow

让 Agent 按用户选定的工作方式接续项目。Python 3.10+，仅标准库，无需云服务。支持 Windows / macOS / Linux 与 Codex、Claude Code 和 Antigravity。项目工作流与本机账号管理独立。单纯打开面板不会切换账号或复制聊天记录。

## 第一次使用

把仓库链接发给 Codex、Claude Code 或 Antigravity，说「给当前项目安装 Zero Dex」（或「Zero Workflow」）。先在对话中选好本项目要开启的功能；项目配置完成后，AI 会先汇报实际配置，再根据本机检测结果询问是否配置桌面面板（不会在保存项目时自动启动面板或擅自写桌面，也不会删除已有入口）。

- **多账号管理**　查看多个账号的剩余额度，额度用完时切换账号继续工作。
- **可视化管理面板**　集中管理项目、调整开关、安排 AI 分工、查看进度和经验。

这两项是本机功能，不占项目开关。首次未配置面板时，AI 会提供三个选择：
- **A**：配置完整桌面面板、打开并创建桌面快捷方式（推荐）
- **B**：仅本次打开，不创建桌面图标（也不持久安装额外副本）
- **C**：暂时不用（记住选择，后续项目不再逐个追问，以后随时可说「打开/创建/修复 Zero Dex 面板」）

已验证的完整桌面面板保存在项目外的稳定本机位置，不依赖单个项目，也不污染项目仓库。对没有全局 Skill 的新项目，可以直接在面板中点击「添加项目」，或在对话中再次把 Zero Dex 仓库链接发给 AI。

**给安装助手**　先按[首次引导](core/skills/zero-workflow/references/onboarding.md)以用户语言介绍并配置项目；配置完成后先汇报实际结果，再按[桌面面板执行规范](core/skills/zero-workflow/references/desktop-panel.md)运行只读 `python -B cli/zero_workflow.py panel-check` 判断本机面板状态并按规范引导。任何项目安装、升级、迁移、保存均不得自动启动面板或写桌面。

也可以手动打开面板

- **Windows**：解压后双击 **Zero Dex.cmd**（源码目录双击 **start-panel.cmd**）
- **macOS**：解压后双击 **Zero Dex.command**（或在终端运行 `bash start-panel.sh`）
- **Linux**：在终端运行 `bash start-panel.sh`

启动后直接进入 Zero Dex 的「首页」。保留启动窗口，结束使用时按 Ctrl+C。浏览器没有自动打开时，可复制窗口显示的完整本机链接，请勿分享。

- 「我的项目」/「Agent 协作」/「经验库」点击「添加项目」时，优先自动扫描本机三端工作记录供勾选添加，下方同时提供「从电脑选择文件夹」手动选择。项目管理支持直接「从列表移除」，仅移出面板列表，保留硬盘上的项目文件、配置和记录。
- 「首页」分开显示桌面端安装/运行状态与 CLI 登录状态，打开面板不会自动启动桌面应用；实时额度在「账号管理」中按需查询（零 Token 消耗）。
- 「Agent 协作」在启用协作的项目中配置岗位。外部岗位支持使用「客户端默认模型」（不预设账号权限）或显式指定模型；Claude 别名明确标注「权限未验证」，不消耗额度探测。策略和阶段由主会话读取，没有后台调度器。
- 「测试协作」的检查配置只验证本机路径和参数。发送测试任务会在独立临时目录使用 CLI 向所选模型发送固定的去重问题，消耗该账号的额度。最近协作从本项目的本机日志汇总最近 20 条命令行任务，展示标题、状态、耗时和最多 600 字的回复摘要，不存完整提示词。摘要仅有基础脱敏，请勿在任务中包含凭据或其他敏感数据。
- 「经验库」支持项目和个人通用两种范围。将已验证的项目经验复制到个人库前务必检查所有字段、去除敏感信息。归档后可恢复。
- 右上角切换简体中文和 English。语言偏好保存在本机，项目名称、经验正文和 Agent 规则保持原样。左下角保留版本号与明暗主题切换。
- 「账号管理」支持 Codex、Claude Code 与 Antigravity 多账号独立环境切换与实时额度监控。新增账号或一键切换时，会自动保存当前账号快照、同步切换桌面端与命令行登录态，并静默保留 Skills、Plugins、Rules 与 MCP 配置；切换完成后可直接复制当前项目的「项目记忆」交接进度无缝继续工作。
- 未登录的账号再次切入时仍会提示登录。自动继承的配置只有在文件保持原样时才会更新。旧版独立 CLI 环境暂不支持整机切换，请保留原账号数据。
- 「出口记录」用于记录检测时本机系统代理或 Clash 等分流工具的实际出口 IP、国家地区与检测时间，不修改系统代理或客户端网络配置。
- 「已归档」存放暂时闲置的归档账号并保留本地环境数据，可随时恢复或删除。只要不是当前正在使用的账号，任何账号（包括首个默认账号）均可归档或删除。
- 「继续工作」从已开启项目记忆的任务读取最后保存的进度。可预览并复制交接内容到新对话，未记录的对话无法恢复。切换账号前建议让 Agent 更新进度。

也可以在源码目录执行以下命令，将路径换成现有项目目录。单独 init 或 modules 只展示选择。下例以 Codex 为例，使用 Claude Code 或 Antigravity 时把 codex 换成 claude-code 或 antigravity。

```sh
python cli/zero_workflow.py --root "<项目>" modules
python cli/zero_workflow.py --root "<项目>" init --modules B --host codex
python -B cli/zero_workflow.py panel-check
python cli/zero_workflow.py --root "<项目>" panel
```

| 编号 | 功能 | 能帮你做什么 |
| --- | --- | --- |
| 1 | 项目记忆 | 换对话、换账号或换 AI，都能从保存的进度接着做。比如 Codex 写到一半，Claude Code 接手就知道下一步做什么。 |
| 2 | 目标防漂移 | 对话长了，提醒 AI 回头看你最初的要求，别为了一个小问题反复折腾，白白花掉时间和 Token。 |
| 3 | 仓库整洁 | 把源码、配置、测试和临时文件分开放，提醒 AI 清理散落的文件，免得以后找不到该改哪里。 |
| 4 | 经验积累 | 记下踩过的坑和试过管用的办法。下次碰到同样的问题，AI 可以直接参考，少走弯路。 |
| 5 | 质量审查 | 正式交付前，检查 AI 有没有用演示版糊弄过去、漏做功能，或把代码全堆在一起，导致以后改一处坏三处。 |
| 6 | 多 Agent 协作 | 让 Codex、Claude Code 和 Antigravity 按你的分工互相调用。比如一个查资料，一个写代码，另一个检查成果。 |
| 7 | 发布管理 | 记下每次上线改了什么、测试过没有，以及出了问题怎么退回上一个能用的版本。 |

A 极简只开 1。B 标准开 1+2+3+4。C 全部开启，随后自行选择岗位。自定义直接给数字组合。新项目用 reuse 明确沿用上次组合。选 none 全部静默，历史保留。个人推荐只保存上次组合，不会覆盖已有项目。

## 常用操作

下列各行均以 `python cli/zero_workflow.py --root "<项目>"` 为前缀。项目内置入口是 `.agents/skills/zero-workflow/scripts/zero_workflow.py`。

```text
configure --modules 1+5
enable 4
disable 6
configure --level loose
config show
checkpoint --id site --title 官网 --goal 上线 --summary 完成首页 --next 检查手机端
resume --id site
checkpoint --id site --title 官网 --goal 上线 --summary 已修复 --next 交付 --clear-blockers
finish --id site --summary 已交付
experience list --query 同步
experience save --title 同步 --body "先比较源和目标" --status verified --evidence "临时项目复现和回归结果"
experience history --id <记录编号>
experience promote --id <记录编号> --confirm
review record --verdict pass --summary 完成 --evidence "实际验证结果"
release record --artifact <版本> --rollback <回滚版本> --summary <环境和结果> --evidence <验证记录>
doctor
repair
repair --confirm
```

仅在对应能力开启时操作。经验采集、任务分工和部署前检查由 Agent 执行 Skill 规范。CLI 持久化用户或 Agent 提供的证据，无法自行判断内容是否属实。知识库不接收密码和私人聊天。勿把个人信息写入待提交的项目文件。

### 协作

主会话无需绑定。manual 仅明确要求时派活，auto 在宿主允许范围内判断收益，fixed 按用户指定的岗位和阶段执行。这些是给 Agent 的执行策略。原生角色缺省继承主会话，CLI 会以 requires_host 返回工作包，需要客户端实际执行。仅在用户要求外部调用时探测。可见的缓存和已安装程序不代表账号有权限。Windows 下 agy 传递完整提示词需要直接可执行文件。

```text
enable 5+6
configure --host codex --roles reviewer --review independent --policy manual
discover --host codex
bind --host codex --role reviewer --engine claude-cli --model <实际模型>
dispatch --host codex --role reviewer --title 验收检查 --prompt-file <工作包> --dry-run
unbind --host codex --role reviewer
```

默认只改本项目。全局另选 --scope global。发布、付费、跨项目共享仍需相应授权。其他参数见各命令 --help 和 [Agent 操作说明](core/skills/zero-workflow/SKILL.md)。

### 旧项目与回退

用新版 CLI 在项目外运行。先看预览，确认后才执行。迁移时检查本机原有适配器及旧模板，保留用户改动，冲突需先合并。迁移不会自动开启经验积累。将 1+2 改为你的实际组合。

```text
migrate --modules 1+2 --dry-run
migrate --modules 1+2 --confirm
restore-config
restore-config --confirm
upgrade
upgrade --confirm
uninstall
uninstall --confirm
```

restore-config 恢复迁移前的配置，另备份当前配置。记录、交付物和程序文件不回退。如需完整降级请保留旧发行包及项目备份。upgrade 从当前 CLI 所属版本同步项目适配器。uninstall 清理清单内未被用户更改的适配文件，停用能力，保留项目历史与文档。全局 Antigravity 插件单独用 `sync-host --host antigravity` 部署。可以用 --target-dir 指定独立插件目录。

### 共享范围

项目记忆和经验在项目目录中。不同设备或重新克隆仓库时，要同步对应的项目文件。个人经验与推荐保存在本机 ~/.zero-workflow，测试可指定 ZERO_WORKFLOW_HOME。项目内 hosts 和私人交接不提交。换账号后需核实选定模型仍可用。已有其他项目状态管理系统时保留原归属。

### 本地控制台

服务只监听本机。地址含临时令牌，请勿转发。选项目时使用绝对路径。面板与 CLI 共用相同配置，Agent 更新后点击刷新。桌面端包含账号管理，项目中安装的 Skill 不持有账号环境。

### 开发验证

```sh
python -B -m unittest discover -s tests -v
python -B cli/package_dex.py "Zero Dex 2.6.3.zip"
```

账号面板的前端回归测试可用 Node.js 运行 `node --test tests/test_account_panel.js`。日常启动面板只需 Python。

架构和数据归属见 [ARCHITECTURE.md](ARCHITECTURE.md)。
