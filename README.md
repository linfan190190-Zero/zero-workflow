# Zero Dex 2.6.2 · Zero Workflow

让 Agent 按用户选定的工作方式接续项目。Python 3.10+，仅标准库，无需云服务。支持 Windows / macOS / Linux 与 Codex、Claude Code 和 Antigravity。项目工作流与本机账号管理独立。单纯打开面板不会切换账号或复制聊天记录。

## 第一次使用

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

也可以在源码目录执行以下命令，将路径换成现有项目目录。单独 init 或 modules 只展示选择。

```sh
python cli/zero_workflow.py --root "<项目>" modules
python cli/zero_workflow.py --root "<项目>" init --modules B --host codex
python cli/zero_workflow.py --root "<项目>" panel
```

| 编号 | 能力 | 开启后 |
| --- | --- | --- |
| 1 | 项目记忆 | 跨会话保存进度，接续任务，保留归档 |
| 2 | 目标防漂移 | 检查目标版本、阶段编号、验收项和证据文件 |
| 3 | 项目整洁 | 管理目录、临时文件、实验代码和架构登记 |
| 4 | 经验进化 | 检索和修订项目经验，经确认提升为个人经验 |
| 5 | 质量审查 | 自检、独立审查或交叉审查，保存结论与证据 |
| 6 | 智能协作 | 选择原生或外部 CLI，按岗位配置模型 |
| 7 | 发布管理 | 记录版本、验证结果和回滚指针，不执行部署 |

A 极简只开 1。B 标准开 1+2+3+4。C 满血全开，随后自行选择岗位。自定义直接给数字组合。新项目用 reuse 明确沿用上次组合。选 none 全部静默，历史保留。个人推荐只保存上次组合，不会覆盖已有项目。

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

用新版 CLI 在项目外运行。先看预览，确认后才执行。迁移时检查本机原有适配器及旧模板，保留用户改动，冲突需先合并。迁移不会自动开启经验进化。将 1+2 改为你的实际组合。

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
python -B cli/package_dex.py "Zero Dex 2.6.2.zip"
```

账号面板的前端回归测试可用 Node.js 运行 `node --test tests/test_account_panel.js`。日常启动面板只需 Python。

架构和数据归属见 [ARCHITECTURE.md](ARCHITECTURE.md)。
