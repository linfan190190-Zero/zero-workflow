# Zero Dex 桌面面板引导与跨平台执行规范

本规范用于 **Agent 主导的桌面面板首次引导、按需打开、快捷方式创建与故障诊断修复**。不依赖额外安装器，不把项目配置与桌面操作绑定。

## 基本原则

1. **始终使用用户的语言回复**（用户用中文就用中文，用英文就用英文）。
2. **只打开不等于同意创建快捷方式**。用户只说「打开 Zero Dex 面板」时，只打开面板，不得擅自创建桌面图标。
3. **不回复不操作**。向用户给出 A/B/C 选项后必须等待明确答复；无回复时不安装副本、不建图标、不启动面板、不写偏好。
4. **任何项目安装、升级、迁移、保存都不主动启动面板或写桌面，也不删除已有入口或程序**。
5. **诚实汇报，不夸大**：静态文件检查不能承诺实际启动成功；无桌面快捷方式时绝不提示“双击桌面图标”；未实际验证通过前绝不声称已启动、已同步或账号模块已跑通。
6. **令牌严格保密**：面板链接含一次性本机令牌（`http://127.0.0.1:<port>/#token=...`）。通过命令行拉起面板时**不得把含 `#token=` 的标准输出回显到聊天记录、写入日志、写入项目文件或转发给外部**。

---

## 第一步：先运行只读检查 `panel-check`

在引导、打开、创建或修复面板前，始终先运行只读命令（使用 `-B` 禁用字节码缓存，且入口对 `panel-check` 自动禁止 `.pyc` 写入；完整安装和项目内嵌 Skill 均可用，无需 `--root`，零磁盘写入、不启动服务、不访问账号凭据、不输出令牌）：

```sh
python -B "<CLI>" panel-check
```

如需静态核验某个候选完整仓库或解压目录，附加 `--install-dir`：

```sh
python -B "<CLI>" panel-check --install-dir "<候选完整目录>"
```

关键字段解读：
- `version`：当前 CLI 版本。
- `platform` / `python`：操作系统、是否有图形界面、`python.compatible`（要求 Python 3.10+，纯标准库，无第三方依赖）。
- `invocation.kind`：当前运行来源：
  - `source_repo`：开发源码仓库（**不等于已配置的永久桌面入口**）。
  - `complete_install`：独立完整安装目录。
  - `project_skill`：项目内嵌 Skill（缺少 `accounts/` 账号引擎与面板启动脚本）。
  - `antigravity_plugin`：Antigravity 全局插件（可能缺少 `cli/open_panel.py`、`start-panel.cmd`、`start-panel.sh`）。
- `installation.current` / `installation.checked_dir` / `installation.permanent_install`：
  - `complete`、`panel_module.available`、`accounts_module.available` 基于共享的静态运行必需文件清单（核心 Python 模块、启动脚本、全部静态网页与图标资源、账号模块及非空与有效版本号），标注为 `verification: "static_files_only"`。**静态检查通过仅说明必需文件齐备，不能替代实际启动验证。**
  - `guidance_docs` 单独报告新版引导文档与 `panel_check.py` 是否存在，**不会**因缺少新版引导文档就把已可用的旧版完整面板判为损坏。
  - `installation.permanent_install` 仅在已知稳定位置（非源码开发仓、非临时下载目录）存在完整安装时非空；普通源码仓或临时解压包不等于配置完成。
- `running`：
  - `status`：`stopped` / `running` / `uncertain`（绝不含令牌；`stale_record == true` 表示残留旧记录、服务未在运行）。
  - `compared_against` / `version_relation`（`equal` / `running_newer` / `running_older` / `running_newer_major` / `running_older_major` / `unknown`）/ `compatible_with_target`：针对明确检查目标（`--install-dir` 优先，其次永久安装或当前 CLI 版本）比较。**同一主版本的较新版本（`running_newer`）兼容且可由正常启动入口单实例复用**，旧版项目 CLI 绝不应要求停掉它；**跨主版本（`running_newer_major` / `running_older_major`）或未知版本（`unknown`）不盲目兼容**。
- `desktop` / `launcher` / `icons`：仅检测真实桌面快捷方式或偏好中显式记录的启动器路径（不把应用菜单项当作桌面快捷方式），区分 `verified` / `missing` / `broken` / `conflict` / `uncertain`，并给出 `launcher.on_desktop`。
- `preference` / `guidance`：
  - `guidance.has_desktop_shortcut`：是否存在已验证的**桌面快捷方式**（仅当为 `true` 时才可提示双击桌面图标）。
  - `guidance.has_permanent_install`：是否存在已验证的项目外稳定完整安装。
  - `guidance.panel_running`：本机面板服务是否正在运行。
  - `guidance.has_usable_panel`：以上三项任一为真时为 `true`（本机已有可用面板）。
  - `guidance.should_ask_onboarding`：仅在未记录偏好且 `has_usable_panel == false` 时为 `true`。服务已运行或已有稳定安装时**不再重复发起首次安装提问**。

---

## 第二步：定位已验证的完整版本与稳定位置

> **重要提醒**：项目内嵌 Skill（`.agents/skills/zero-workflow/`）和 Antigravity 全局插件都可能缺少完整启动文件或账号模块，**不能**直接作为永久桌面面板来源。必须定位完整版本。

1. **优先复用合法已有安装**：
   - 若 `installation.permanent_install` 非空且版本不低于目标要求，直接复用，避免重复副本和意外降级。
2. **需要寻找完整版本时**：
   - 检查用户本次提供的仓库目录、已解压的 Zero Dex 发布包目录，或经用户明确确认后克隆/解压完整发布包。
   - 用 `python -B "<CLI>" panel-check --install-dir "<候选目录>"` 实测确认：
     - `installation.checked_dir.complete == true`
     - `installation.checked_dir.panel_module.available == true`
     - `installation.checked_dir.accounts_module.available == true`
     - 注意：这只是静态必需文件校验，最终可用性仍需在启动后验证。
3. **项目外稳定本机位置（仅选 A 或用户明确要求创建持久入口时）**：
   - 推荐稳定位置（均位于目标项目之外，不污染业务仓库）：
     - **Windows**：`%LOCALAPPDATA%\ZeroDex`（或 `~/.zero-workflow/app`）
     - **macOS**：`~/Applications/Zero Dex`（或 `~/.zero-workflow/app`）
     - **Linux**：`~/.local/share/zero-dex`（或 `~/.zero-workflow/app`）
   - **严禁事项**：
     - 临时下载目录（`Downloads`、`Temp`、`/tmp`）不可作为永久入口，需复制到稳定本机位置。
     - 避免重复安装多份副本、避免用旧版本覆盖高版本造成降级。
     - 严禁覆盖、改动或误删用户的开发源码仓库。
     - 只复制发布白名单程序文件（与 `src/zero_workflow/distribution.py` 一致），不复制 `.git` 或任何用户数据，保留全部历史项目记录、个人经验和账号数据。

---

## 第三步：按用户选择执行（A / B / C 及「打开」请求）

### 实际打开面板与保持进程（A、B 及任何明确「打开」请求共用）
- **已有兼容服务运行时，不能仅口头告知“已在运行”**：只要用户明确要求「打开」（含选 A、选 B 或直接说「打开 Zero Dex 面板」），**必须实际调用完整安装的正常启动入口打开浏览器**（可选附带当前项目绝对路径参数）：
  - Windows：`"<完整目录>\start-panel.cmd"`（或 `python -B "<完整目录>\cli\open_panel.py" ["<项目路径>"]`）
  - macOS / Linux：`bash "<完整目录>/start-panel.sh" ["<项目路径>"]`（或 `python3 -B "<完整目录>/cli/open_panel.py" ["<项目路径>"]`）
  - `open_panel.py` 内置单实例检测（`_existing_panel`）：若兼容版本已在运行，会自动复用原服务、切换到目标项目并在默认浏览器中打开页面，然后新进程自动退出；若未运行，则启动新服务并打开浏览器。
- **如何保持本机进程存活**：
  - 若此前 `running.status != "running"`，需要拉起一个独立/分离的本机进程（或打开用户可见的独立本机终端窗口，如 Windows `Start-Process`、macOS/Linux 独立终端或 `nohup ... </dev/null >/dev/null 2>&1 &`），避免命令退出时杀掉面板服务。提醒用户结束使用时关闭启动窗口或按 `Ctrl+C` 停止。
  - 若此前 `running.status == "running"` 且版本兼容，正常启动入口触发单实例打开浏览器后会自行退出，原服务继续保持运行。
- **令牌不回显、不写日志、不转发**：
  - `open_panel.py` 会向 stdout 输出含 `#token=` 的链接。Agent 调用启动入口时**必须抑制或过滤 stdout**（例如将输出重定向到空设备，或仅在用户本机独立终端窗口中展示），**严禁把带 token 的 URL 回显在聊天回复、记录到日志文件、写入项目文件或转发给外部**。
  - 启动后用只读 `python -B "<CLI>" panel-check` 验证 `running.status == "running"` 与 `running.origin`（无 token）。

### 选项 A：配置完整面板、打开并创建桌面快捷方式（推荐）
1. 检查 `python.compatible`。若低于 3.10，先停止并告知用户安装 Python 3.10+。
2. 复用合法已有稳定安装，或将已验证完整版本复制到项目外稳定本机目录，并用 `python -B "<CLI>" panel-check --install-dir "<稳定目录>"` 校验静态完整性。
3. 按平台创建桌面快捷方式（先检查无桌面与同名冲突，见第四步）。
4. 按上方「实际打开面板与保持进程」规则，从稳定目录实际启动/打开浏览器。
5. 再次运行只读 `python -B "<CLI>" panel-check --install-dir "<稳定目录>"` 验证：`launcher.status == "verified"`、`launcher.on_desktop == true`、`running.status == "running"` 且 `running.compatible_with_target == true`。
6. 仅在验证后，记录本机偏好（不污染项目、不覆盖 `language`/`dark`/`recent`）：
   ```sh
   python -B "<CLI>" panel-preference --choice configured --install-dir "<稳定目录>" --launcher-path "<快捷方式路径>"
   ```
   （若无桌面或快捷方式因权限被拒未能创建，但稳定目录已就绪，可省略 `--launcher-path`，并如实告知未创建图标，不提示双击图标。）

### 选项 B：仅本次打开、不创建图标
1. 检查 `python.compatible`。
2. 直接从已验证的完整仓库或已解压发布包按上方规则实际打开面板与浏览器：
   - **不**向稳定目录持久安装额外副本；
   - **不**创建桌面快捷方式。
3. 通过只读 `python -B "<CLI>" panel-check` 验证 `running.status == "running"` 后，记录本机偏好，避免后续每个项目反复追问：
   ```sh
   python -B "<CLI>" panel-preference --choice temporary
   ```

### 选项 C：暂时不用
1. 不复制程序、不启动面板、不创建快捷方式。
2. 记录本机偏好，避免后续每个项目反复追问（后续用户明确说要打开或创建时可随时更改）：
   ```sh
   python -B "<CLI>" panel-preference --choice declined
   ```

---

## 第四步：三端启动、快捷方式、图标与异常处理

### Python 依赖
- 仅需 Python 3.10+ 标准库，无需安装 pip 依赖。
- 若系统未安装或版本低于 3.10，如实告知当前检测到的版本，请用户安装后重试。

### Windows
- **桌面路径**：通过 Shell API 获取真实桌面（`[Environment]::GetFolderPath('Desktop')`），兼容 OneDrive 重定向桌面。
- **启动/打开面板**：通过独立进程运行 `"<完整目录>\start-panel.cmd"` 或 `python -B "<完整目录>\cli\open_panel.py"`（不把带 token 的输出回显到聊天或日志）。
- **创建快捷方式**：在桌面创建 `Zero Dex.lnk`（通过环境变量传参给 PowerShell `WScript.Shell`，正确处理空格与中文路径）：
  - `TargetPath` = `<稳定完整目录>\start-panel.cmd`
  - `WorkingDirectory` = `<稳定完整目录>`
  - `IconLocation` = `<稳定完整目录>\core\panel\dex.ico,0`

### macOS
- **桌面路径**：`~/Desktop`。
- **启动/打开面板**：通过独立终端或后台分离进程运行 `bash "<完整目录>/start-panel.sh"` 或 `python3 -B "<完整目录>/cli/open_panel.py"`（不回显或记录 token）。
- **创建快捷方式**：在桌面创建可执行的 `Zero Dex.command`（LF 换行，`chmod +x`，路径安全转义）：
  ```sh
  #!/bin/bash
  exec /bin/bash "<稳定完整目录>/start-panel.sh"
  ```
  图标资产位于 `<稳定完整目录>/core/panel/dex.svg`（如需在 Finder 设置自定义图标，需转换 `.icns` 或明确告知当前使用默认终端脚本图标）。首次双击如遇 Gatekeeper 或权限提示，提醒用户在系统提示中确认运行。

### Linux
- **桌面路径**：优先使用 `xdg-user-dir DESKTOP`（需确认图形环境 `DISPLAY` 或 `WAYLAND_DISPLAY` 存在）；无图形界面时按“无桌面”处理。
- **启动/打开面板**：通过独立终端或分离进程运行 `bash "<完整目录>/start-panel.sh"` 或 `python3 -B "<完整目录>/cli/open_panel.py"`（不回显或记录 token）。
- **创建快捷方式**：在桌面创建 `Zero Dex.desktop`（`chmod +x`，遵循 Desktop Entry 转义规则，`%` 转 `%%`）：
  ```ini
  [Desktop Entry]
  Type=Application
  Name=Zero Dex
  Terminal=true
  Exec=/bin/bash "<稳定完整目录>/start-panel.sh"
  Icon=<稳定完整目录>/core/panel/dex.svg
  ```
  注意：应用菜单项（如 `~/.local/share/applications/zero-dex.desktop`）不等同于桌面快捷方式，若仅在菜单创建，不得宣称桌面有图标。

### 无桌面与同名冲突
- **无桌面环境**（远程服务器、容器、无桌面的 WSL/Linux）：不伪造桌面文件夹，保留稳定完整目录（若选 A），告知用户通过终端命令直接启动，不提示双击桌面图标。
- **同名冲突**（`launcher.status == "conflict"`，桌面已有同名非 Zero Dex 文件或文件夹）：**严禁覆盖或删除用户原有文件**！说明冲突文件路径，询问用户是另取名称还是放弃创建桌面快捷方式。

### 权限受限与授权被拒
- 宿主机沙箱或系统权限可能阻止：写入项目外稳定目录、写入桌面目录、或在本机端口启动/拉起浏览器。
- 某一步被拒绝或受限时：
  1. 明确告知已完成哪些步骤、具体卡在哪一步（例如「项目配置已完成，写入桌面快捷方式时权限受限」）。
  2. 不回滚已成功的项目配置，不绕过安全限制，不谎称成功。
  3. 引导用户放行对应权限后**仅重试该受阻步骤**，或给出本机手动执行命令。

### 启动后验证
- 静态检查通过后，只有在实际启动并用只读 `python -B "<CLI>" panel-check` 复核通过以下项，才可告知服务已就绪：
  - `running.status == "running"` 且 `running.compatible_with_target == true`
  - 若创建了桌面快捷方式，`launcher.status == "verified"`、`launcher.on_desktop == true` 且 `icons.launcher_icon != false`

---

## 第五步：诊断与修复

用户说「面板打不开」「桌面图标失效」「账号管理用不了」「修复 Zero Dex 面板」时，先运行 `python -B "<CLI>" panel-check`：
- `launcher.status == "broken"`：目标程序被移动、删除、落在临时目录或缺少运行必需文件。定位稳定完整安装后，经用户确认修复快捷方式目标，不删未知文件。
- `launcher.status == "conflict"`：桌面存在同名非 Zero Dex 文件，不覆盖，请用户确认处理方式。
- `accounts_module.available == false` 或 `invocation.kind in ("project_skill", "antigravity_plugin")`：当前在精简副本中运行，引导切换到完整安装包/仓库。
- `running.stale_record == true`：旧的 `panel.json` 残留、面板未在运行；按用户要求正常启动即可自动刷新记录。
- `running.status == "running"` 且 `running.version_relation == "running_older"`：本机运行着**同主版本下的旧版**面板；告知当前运行的端口和版本，请用户先按 `Ctrl+C` 停止旧服务，再从新版启动。
- `running.status == "running"` 且 `running.version_relation == "running_newer"`：本机运行着**同主版本的更新版**面板（例如 2.6.4 vs 2.6.3）；这是正常兼容状态，正常启动入口会直接单实例复用，**绝不要让用户停掉更新版面板**。
- `running.status == "running"` 且 `running.version_relation in ("running_newer_major", "running_older_major")`：本机运行着**跨主版本**面板，不盲目兼容；应引导定位与正在运行版本一致的已有同版入口打开，**不要盲目另起第二套服务或擅自要求停止高主版本面板**。
- `running.status == "running"` 且 `running.version_relation == "unknown"`：无法确认运行版本，不盲目兼容，需核对实际安装来源。
- `preference` 需要改变：用户明确要求启用/关闭/重建时，按新指令执行并用 `panel-preference --choice ...` 更新本机记录（清除记录可用 `--choice clear`）。

---

## 统一中英话术模板

### 首次询问（中文 / English）
- **中文**：
  > 除了当前项目的配置外，Zero Dex 还提供两个本机功能：**多账号管理**（查看多账号额度并切换）和**可视化管理面板**（集中管理多个项目、分工、进度和经验）。
  > 你想怎么处理 Zero Dex 桌面面板？
  > - **A**：配置完整桌面面板、打开面板并创建桌面快捷方式（推荐）
  > - **B**：仅本次打开面板，不创建桌面图标（也不额外安装持久副本）
  > - **C**：暂时不用面板（记住此选择，后续项目不再追问，以后随时可以开启）
- **English**:
  > Alongside this project's settings, Zero Dex also includes two local capabilities: **Multi-account management** (check quotas and switch accounts) and the **Visual dashboard** (manage projects, roles, progress, and lessons in one place).
  > How would you like to handle the Zero Dex desktop panel?
  > - **A**: Set up the complete desktop panel, open it, and create a desktop shortcut (Recommended)
  > - **B**: Open the panel this time only, without creating a desktop icon or installing an extra permanent copy
  > - **C**: Not now (remember this choice so I won't ask again on every project; you can enable it anytime)

### 已有已验证桌面快捷方式（简短提示）
- **中文**：本机已有可用的 Zero Dex 桌面面板，双击桌面上的 **Zero Dex** 图标即可查看和管理当前项目。以后没有全局 Skill 的新项目，可以直接在面板中添加，或把 Zero Dex 仓库链接再次发给 AI。
- **English**: Your local Zero Dex desktop panel is already set up. Double-click the **Zero Dex** desktop shortcut to view and manage this project. For future projects without the global skill, add them directly from the panel or share the Zero Dex repository link again.

### 面板已运行或已有稳定安装但无桌面图标（简短提示，不提示双击图标）
- **中文**：检测到本机已有可用的 Zero Dex 面板（当前未配置桌面快捷方式，不会重复引导安装）。需要打开或补建桌面快捷方式时直接告诉我即可；以后没有全局 Skill 的新项目，也可以直接从面板添加或再次发仓库链接给 AI。
- **English**: A usable local Zero Dex panel is already available on this machine (no desktop shortcut is configured, so I won't prompt for first-time setup again). Let me know anytime if you want me to open it or create a desktop shortcut. For future projects without the global skill, add them from the panel or share the Zero Dex repository link again.

### 权限受限 / 授权失败（单独重试）
- **中文**：当前项目配置已保存。但在执行「<具体步骤，例如创建桌面快捷方式>」时受到权限限制（未完成该步，未修改桌面原有文件）。如果你愿意放行这一步权限，我可以仅重试该步骤；或者你也可以在本机手动运行：`<具体命令>`。
- **English**: Your project configuration is saved. However, permission was denied while trying to `<specific step, e.g., create the desktop shortcut>` (nothing on your desktop was overwritten). You can grant permission so I can retry just that step, or run it manually on your machine: `<exact command>`.
