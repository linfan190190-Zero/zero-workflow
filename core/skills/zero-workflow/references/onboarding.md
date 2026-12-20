# 首次选择与安装后引导

始终使用用户的语言（中文或英文）沟通。沿用对话式七项功能选择，**不自动创建桌面快捷方式、不自动启动面板、不写桌面、不删除已有入口**。

## 一、七项功能选择（项目级）

用户已明确要哪些功能时直接执行，不重复提问。只说安装（如「给当前项目安装 Zero Dex / Zero Workflow」）、还没选功能时，先用 `modules` 读取当前项目，用用户的语言说明核心价值（「换对话、换账号或换 AI 后也能接着做，少走弯路，减少重复沟通」）。**未收到确认前，不创建项目文件，不探测模型。**

用「编号、功能、能帮你做什么、当前状态」列出 `modules` 的七行，用通俗场景解释，按 `enabled` 显示开关。`legacy` 只标为旧版推断，先预览并确认迁移。把 `panel_features` 的**多账号管理**和**可视化管理面板**另列为本机功能，无需单独开启，不要增加第八个开关。

- **A 极简**：开 1。日常小任务，记住进度。
- **B 标准（推荐）**：开 1+2+3+4。长期维护个人项目。
- **C 全部开启**：开 1–7。适合正式开发、多个 AI 分工和持续上线。
- **自定义**：回复数字组合（如 `1+2+5`）或直接说「除了多 Agent 协作，其他全部开启」。
- 新项目如有 `previous`，列出上次选择并提供「沿用（reuse）」。仅在用户开启 6 后介绍协作岗位。已有项目正常工作时不重复展示菜单。

## 二、安装完成后的汇报与面板引导

1. **先汇报项目实际配置**：
   - 如实说明版本、项目名称、实际开启的能力编号和名称。
   - 若返回中有 `warning` 或未完成的同步项，如实说明，**不要谎称已同步**；只有实际检测通过才说检测通过。
2. **再运行只读 `python -B "<CLI>" panel-check` 判断本机面板状态**（详见 [桌面面板执行规范](desktop-panel.md)）：
   - **用户安装前已明确表达面板选择**：直接按对应选择（A/B/C 或仅打开）执行，不重复提问；注意「只打开面板」不等于同意创建快捷方式，且只要用户要求「打开」，就必须实际用完整安装的正常启动入口打开浏览器（利用单实例机制，且不回显/转发带 token 链接）。
   - **已有已验证桌面快捷方式（`guidance.has_desktop_shortcut == true`）**：只需简短说明本机已有 Zero Dex 面板、双击桌面图标即可查看和管理当前项目，**不重复询问 A/B/C**。同时提醒：以后没有全局 Skill 的新项目，可以直接从面板添加，或把仓库链接再次发给 AI 安装。
   - **面板已运行或已有稳定安装但无桌面快捷方式（`guidance.has_usable_panel == true` 且 `guidance.has_desktop_shortcut == false`）**：简短说明本机已有可用/运行中的面板，**不重复发起首次安装提问，也绝不提示双击桌面图标**；需要打开或创建快捷方式时随时告知即可。
   - **已有本机偏好记录（`preference.set == true`）**：尊重上次明确选择，不在每个项目重复追问。若记录为 `configured` 但快捷方式已缺失/损坏，不自动重建、不谎称图标仍在，可简短说明需要时随时让 AI 修复。后续用户明确要求打开、创建或修复面板时，可随时改变选择。
   - **首次未配置且未记录选择（`guidance.should_ask_onboarding == true`）**：简短说明多账号管理和可视化面板的用途，给出以下三个选项并**等待回复（不回复不操作）**：
     - **A**：配置完整桌面面板、打开面板并创建桌面快捷方式（推荐）
     - **B**：仅本次打开面板，不创建桌面图标（也不持久安装额外副本）
     - **C**：暂时不用面板（记住选择，后续项目不再追问，以后随时可以开启）
   - 若本机只有项目内嵌 Skill 或缺少启动文件的插件，无法直接打开完整面板时，如实说明并按 [桌面面板执行规范](desktop-panel.md) 定位完整仓库或发布包。

## 三、统一中英结果与失败说明

- **安装成功汇报（中文）**：已为项目「<项目名>」配置 Zero Dex <版本>，当前开启：<实际能力列表>。<如有警告如实列出，无警告不编造>。
- **Install summary (English)**: Configured Zero Dex <version> for project "<name>". Enabled features: <actual list>. <Report any real warnings honestly; never claim sync or checks succeeded unless verified>.
- **授权/权限受限（中文）**：项目配置已保存，但执行「<动作>」时权限受限。原文件保持不变；放行对应权限后可单独重试该步，或改用手动命令。
- **Permission denied (English)**: Project configuration is saved, but permission was denied for "<action>". Existing files were left untouched; grant permission to retry just this step, or run the manual command instead.
- **后续新项目提示（中文 / English）**：
  - 中文：对于没有全局 Skill 的新项目，可以直接在 Zero Dex 面板中点击「添加项目」，或在对话中再次把 Zero Dex 仓库链接发给 AI。
  - English: For a new project without the global skill, add it directly from the Zero Dex panel or share the Zero Dex repository link again in chat.
