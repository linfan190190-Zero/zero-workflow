# ⑥ 多 Agent 协作

刚开启时用大白话提供原生协作、跨 AI 协作、只要独立审查、自由配置。主会话负责协调，无需绑定。调研员 researcher、执行工程师 builder、独立审查员 reviewer 均可单独选。没有选择岗位就由主会话工作。

configure --roles reviewer --host codex --policy manual（多个用英文逗号，清空用 none）。manual 仅用户明确要求时派活；auto 在用户允许的范围内判断收益；fixed 执行用户指定的岗位和阶段。宿主权限始终优先。任务需要文件范围、目标、接口、证据与禁止改动项。审查传最终目标、阶段边界和成品。调研与审查严格只读。不要递归派活。

实际工作前读取 modules 给出的 settings.roles、policy 和 stages。空岗位时仅主会话工作。manual 仅在用户明确点名或同意后派发，auto 在已启用的岗位中按任务需要安排。fixed 按每个岗位的 stages 值参与：planning 制定方案前，implementation 开始开发时，verification 验证成果时，delivery 交付前。主 AI 到对应阶段再调用，不在后台启动。用户暂停或宿主不支持时说明限制，禁止擅自更换模型、启动付费服务或扩大权限。

外部岗位直接使用项目为该岗位绑定的模型。模型未绑定或换账号后无权使用时，提示用户重新选择。把简短任务名称交给 --title，禁止写入敏感信息。命令行调用结束会留下本机结果摘要，先对输入和输出脱敏。连接测试验证通路，不表示项目验收通过。

原生继承，无需探测。选择外部协作或用户明确要求时 discover --host HOST，区分已安装、缓存候选与实际可用。仅配置需要的岗位：bind --host HOST --role reviewer --engine claude-cli --model 模型 [--effort 程度]，默认项目范围。全局另需明确授权。show-bindings --host HOST 查看，unbind --host HOST --role reviewer 解除。

dispatch --host HOST --role reviewer --prompt-file UTF8文件，按明确选择可临时 --engine 引擎 --model 模型。先核实外部调用范围。若返回 requires_host，使用 role_prompt 实际调用已获授权的宿主子代理，不把提示当成成功。检查实际结果。更换客户端或账号时先验证选用岗位，失败只说明该项受限，不中断其他独立工作。
