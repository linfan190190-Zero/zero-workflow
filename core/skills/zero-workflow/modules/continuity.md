# ① 项目记忆

跨会话接续、跨阶段交接、明确要求保留进度时使用。普通问答和独立小改不建立无意义的新任务。先 capabilities 查看索引。匹配当前目标的任务用 resume --id ID；不明确时先 resume 列候选，结合当前文件核实。外部 owner 由原工作流负责，不重复建立状态。

开启项目记忆后，完成有验证结果的关键阶段或用户准备换号、换客户端时，及时更新同一任务的进度，写清已验证的结果、阻塞项与下一步。不要把账号、凭据或代理信息写进任务。新会话先核实当前目录和任务 ID，再按交接内容接续。

需要持久记录时由主会话运行 checkpoint --id ID --title 标题 --goal 目标 --summary 进度 --next 下一步，可附 --decision、--reference、--blocker、--clear-blockers、--state。handoff 同参数生成交接文件；finish --id ID --summary 结果 [--state cancelled] 归档。禁止手改托管区。换账号保留的是项目中已保存的数据，未同步文件和未保存对话无法自动恢复。
