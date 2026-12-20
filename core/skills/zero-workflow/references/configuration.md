# 能力选择

- 首次选择后使用 `init --modules B --host codex`（host 换成用户使用的客户端，不需安装项目适配器则省略）。A、B、C、reuse、1+2、none 都可用。单独 init 只显示菜单。
- `configure --modules 1+5` 精确替换。已有选择上增减用 `enable 4` 或 `disable 6`。关闭仅停用，保留记录；关闭协作后审查恢复自检。状态看 modules 或 config show。需要打开、创建或修复可视化面板时先运行只读 `panel-check` 并按 [桌面面板执行规范](desktop-panel.md) 处理。
- 旧项目使用新版 CLI 先 `migrate --modules 1+2 --dry-run`，说明范围及历史记录保留方式，确认组合后同一命令将 --dry-run 改为 --confirm。先备份，再替换插件拥有的旧规则。遇用户改动保留并解释冲突。不可直接覆盖用户文件或旧工作流。
- doctor 诊断。repair 预览重建索引，--confirm 执行。upgrade 从当前 CLI 所在版本刷新已安装的项目适配器，uninstall 移除受管文件并停用，均先预览再 --confirm。不要为了改变单项设置重装所有客户端。
- 交互配置使用大白话说清实际改动和未启用项，不自行扩大权限。首次选择保留个人推荐，其他项目仍各自决定。
