---
name: zero-workflow
description: >-
  Zero Dex / Zero Workflow 七项可选能力与本机面板引导。仅在用户明确请求安装、配置、管理
  Zero Dex 或 Zero Workflow，明确要求打开、创建或修复 Zero Dex 面板，或在已有
  .zero-workflow/config.json 的项目中执行实际工作时使用。普通闲聊、未启用的项目保持静默。
---

# Zero Dex / Zero Workflow

先辨认当前项目、用户语言和本次要求（始终使用用户的语言回复）。父仓库的工作流不要带入独立的嵌套仓库。
叶子代理（ZERO_WORKFLOW_WORKER=1）只完成收到的工作包，不再派活、改配置或写项目记录。

以本 Skill 的 scripts/zero_workflow.py 为 CLI；源码开发时是 cli/zero_workflow.py。
项目命令以 `python "<CLI>" --root "<项目根目录>"` 为前缀；本机面板只读检查使用 `python -B "<CLI>" panel-check`（无需 `--root`）。

1. 仅在初始化、配置、诊断、面板请求或已启用项目的实际工作中运行对应命令。普通聊天不调用。首次安装、查看能力或选择功能时读 [首次选择](references/onboarding.md)。未选择功能时只介绍，不执行初始化。旧版 legacy 项目先预览，用户确认后迁移。
2. 任何项目安装、升级、迁移、保存都不主动启动面板或写桌面。项目安装完成后，先汇报实际配置，再读 [桌面面板执行规范](references/desktop-panel.md) 并运行只读 `panel-check` 判断是否简短提示已有面板、尊重已记住选择，或首次询问 A/B/C。用户随时明确要求打开、创建或修复 Zero Dex 面板时，同样读 [桌面面板执行规范](references/desktop-panel.md) 并先运行 `panel-check`。项目 Skill 与 Antigravity 全局插件可能缺少完整启动文件或账号模块，按规范定位完整版本。
3. enabled 是用户已开启的能力编号，settings 是执行策略。只遵循已启用模块的规则。关闭的能力不读历史、不创建文件、不检查、不提醒。任务再大也不自动增开。用户本次临时停用优先，不持久改写。用户明确调整时按 [配置说明](references/configuration.md) 执行。
4. 根据 enabled 读取本次已启用的说明。① [项目记忆](modules/continuity.md) · ② [目标防漂移](modules/goals.md) · ③ [仓库整洁](modules/hygiene.md) · ④ [经验积累](modules/experience.md) · ⑤ [质量审查](modules/review.md) · ⑥ [多 Agent 协作](modules/collaboration.md) · ⑦ [发布管理](modules/release.md)。
5. 用实际检查结果回答，不把配置、旧记录、源码目录或模型声明当成已验证的交付或桌面入口证据。没有对应能力也要按用户要求正常工作。任何选择都不自动授权部署、付费调用、删除数据或共享私人信息。遵守宿主的权限和用户的授权范围。
