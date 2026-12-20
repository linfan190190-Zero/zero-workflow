# ⑦ 发布管理

授权发布时读 [发布检查](../references/release-safety.md)。确认目标环境、基线和最小部署单元，隔离业务数据，保留可用回滚点，验证正式运行结果。release record --summary "环境和结果" --artifact 版本或产物标识 --rollback 原版本和回退办法 --evidence 验证记录，release list 查看。记录命令不会执行部署或授予发布权限。
