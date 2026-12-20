# ⑤ 质量审查

self 由当前主代理检查。independent 通过⑥的 reviewer 独立检查。cross 需要两份独立的实际结论，必要时按用户指定引擎分别派活。独立执行不可用时说明限制，不能将自检标为独立。审查包含最终需求、当前阶段边界、成品及实测证据。按必须修复、建议修复、可选优化分级，避免范围外要求。已发现阻塞项时不能声明验收通过。

正式交付后用 review record --summary 结论 --verdict pass|blocked --evidence "文件及验证结果" [--reviewer 实际审查方]。review list 查看历史。
