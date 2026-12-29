# 技能目录

技能是一段按需加载的操作手册。DSH 侧由 `skill-filesystem` 扫描本目录，把前置元数据里的 `name`、`description` 放进技能索引；模型命中场景后调用 `skill`，才把正文注入上下文。Python 核心也读取同一目录，在系统提示里生成一行一条的索引。

## 约定

- 每个技能一个 `.md` 文件，文件名与 frontmatter 的 `name` 相同。
- `name` 用小写 kebab-case；`description` 写清能力和触发词，放进索引后能独立看懂。
- 正文控制在 200 行以内；超过就拆分或删减。
- 不写依赖外部产品的提示词。仓库内能直接使用的工具名必须在正文里对得上。
- 新增技能时同步更新下表。

## 现有技能

| 文件 | 场景 |
| --- | --- |
| `code-review.md` | 审查一份 diff 或即将提交的改动（P0/P1/P2） |
| `bug-triage.md` | 从现象出发定位缺陷根因，默认只读 |
| `commit-hygiene.md` | 整理提交历史与提交信息 |
| `web-research.md` | 联网调研、交叉核对与来源引用 |
| `project-explorer.md` | 快速定位某功能在哪实现 |
| `batch-edit.md` | 多文件事务式补丁 |
