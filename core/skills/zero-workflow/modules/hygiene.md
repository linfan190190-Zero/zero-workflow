# ③ 仓库整洁

先尊重已有目录。新增模块时登记 ARCHITECTURE.md 的 `目录/`、职责、输入输出与依赖。实验代码放 _scratch/，正式代码不引用实验区，源码配置、产物和业务数据分开。不擅自移动或删除历史文件。

涉及结构或正式交付时运行 hygiene-check。loose 提示，standard 重点处理本次问题，strict 严格检查目录登记。区分旧问题和新回归，历史警告不阻塞无关工作。configure --level loose|standard|strict。
