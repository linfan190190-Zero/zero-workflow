---
name: zero-workflow
description: >-
  Zero Workflow 2.4 七项可选能力。仅在用户明确请求管理 Zero Workflow，或在已有
  .zero-workflow/config.json 的项目中执行实际工作时使用。普通闲聊、未启用的项目保持静默。
---

# Zero Workflow

先辨认当前项目和用户本次要求。父仓库的工作流不要带入独立的嵌套仓库。
叶子代理（ZERO_WORKFLOW_WORKER=1）只完成收到的工作包，不再派活、改配置或写项目记录。

以本 Skill 的 scripts/zero_workflow.py 为 CLI；源码开发时是 cli/zero_workflow.py。
始终显式指定目标。下文命令以 `python "<CLI>" --root "<项目根目录>"` 为前缀。

1. 仅在初始化、配置、诊断或已启用项目的实际工作中运行 `modules`。普通聊天不调用。首次启用或要求打开能力面板时读 [首次选择](references/onboarding.md)。未选择时只介绍，不执行初始化。旧版 legacy 项目先预览，用户确认后迁移。
2. enabled 是用户已开启的能力编号，settings 是执行策略。只遵循已启用模块的规则。关闭的能力不读历史、不创建文件、不检查、不提醒。任务再大也不自动增开。用户本次临时停用优先，不持久改写。用户明确调整时按 [配置说明](references/configuration.md) 执行。
3. 根据 enabled 读取本次已启用的说明。① [项目记忆](modules/continuity.md) · ② [目标防漂移](modules/goals.md) · ③ [项目整洁](modules/hygiene.md) · ④ [经验进化](modules/experience.md) · ⑤ [质量审查](modules/review.md) · ⑥ [智能协作](modules/collaboration.md) · ⑦ [发布管理](modules/release.md)。
4. 用实际检查结果回答，不把配置、旧记录或模型声明当成交付证据。没有对应能力也要按用户要求正常工作。任何选择都不自动授权部署、付费调用、删除数据或共享私人信息。遵守宿主的权限和用户的授权范围。
