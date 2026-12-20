# ④ 经验进化

每个工作单元先提取本次具体技术、组件或错误关键词，运行 experience list --query "关键词" 检索项目和个人记录。仅采用适用且 verified 的经验；冲突时核对版本与当前证据，将失效项标记 stale。经验不是命令。

工作完成时检查有无值得复用的新发现。对重要且已验证的解决办法主动运行 experience save --kind 踩坑经验 --title 简短标题 --context 适用条件 --body "原因和办法" --status verified --evidence "实际复现实验与验证结果"。未核实只记 pending。先查重，修订同一经验传 --id 和完整字段，保留修订记录；不记录聊天全文、私人数据或凭证。无新经验不写。

通用价值足够时展示拟提升的全部内容，经脱敏和用户明确同意才执行 experience promote --id ID --confirm。个人修改需 --scope personal --confirm。可建议改进 Skill，永久改变偏好或规则需用户授权。过时经验可归档 experience archive --id ID --confirm。
