# ② 目标防漂移

确认用户实际目标，保持 MISSION.md、PLAN.md、ACCEPTANCE.md 模板二级标题和 D/P/A 编号，填入可验证的真实内容。经用户确认后 confirm-goals。anchor 检查变更，目标实质变化后重新确认并复核，不复用旧验收结论。阶段记录用 drift-check --phase P1 --deliverable D1 --acceptance A1 --priority-next 下一步 --verdict aligned --evidence 相对路径。引用真实非空文件，多个编号重复传参，存在偏差用 warning 或 drifted 并 --risk 说明。finalize-check 通过且核实证据后再声明达标。

多作品先 init-goals --id 作品编号，每个目标命令使用同一个 --id，独立管理 .zero-workflow/goals/<id>/ 下该作品的三份目标，不改其他作品。
