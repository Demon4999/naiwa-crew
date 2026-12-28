# DSH Agent Kit · 奶娃搬砖队模式

这个包是一个 **DSH bundle**（`package.json` 里的 `dsh.bundle.patch` 指向根目录的 `cordis.patch.yml`）。安装后，DSH 会多出一个名为 **奶娃搬砖队** 的智能体模式。

## 它做了什么

- 注册一个 `@deepseek-ai/dsh-agent-preset`：`id: naiwa-crew`，显示名「奶娃搬砖队」。
- 人格提示词放在 `@deepseek-ai/dsh-persona` 的 `prefix` 字段（不是旧版的 `text`）。
- 其余插件按 DSH 0.4.0-rc.1 的标准模式组合，全部是 DSH 自带、开箱即用的工具与命令：文件读写、终端、搜索、任务清单、子智能体、网页搜索、计划模式、上下文压缩、技能、目标、定时任务、文档与交付物、插件管理。
- 不注册任何新工具，也不带进程内运行时；工具由宿主提供，因此不存在“工具没人执行”的问题。需要 Python 3.10+ 的 `dsh-agent` 命令行仍可单独安装使用。

## 安装

在 DSH 对话里对智能体说“安装这个 bundle”并给出本仓库的绝对路径或 GitHub 地址即可；智能体会通过 `plugin_manager` 把它装进当前 profile 并切换 bundle 选择。也可以手动：

```bash
# 本地目录
dsh plugin install /absolute/path/to/dsh-agent-kit

# GitHub
dsh plugin install github:YOUR_NAME/dsh-agent-kit
```

如果此前用旧版 `install.py` 装过，profile 的 `cordis.patch.yml` 里会残留一条失效的 `preset-naiwa-crew`（`text` 人格 + 已不存在的插件）。先清理它再安装：

```bash
python presets/naiwa-crew/migrate.py --patch "%USERPROFILE%\.dsh\profiles\desktop\cordis.patch.yml"
```

脚本只删除那一条旧声明、其余内容原样保留，并在改动前写备份；没有旧声明时什么都不做。

## 卸载

在插件管理里禁用或移除 `dsh-agent-kit` 即可；模式随 bundle 一起消失。

## 从源码重新生成

根目录的 `cordis.patch.yml` 是生成物，不要手改。修改 `presets/naiwa-crew/persona.md`、`preset.yml` 或 `plugins.yml` 后运行：

```bash
python scripts/build_preset.py
python scripts/build_preset.py --check   # CI 校验是否同步
```

需要 `PyYAML`。`plugins.yml` 支持 `!!js` 表达式；生成器会保留它，并用 `persona.md` 填充 `persona` 行的 `config.prefix`。

## 兼容性

- 目标运行时：DSH `0.4.0-rc.1`（`engines.dsh: ^0.4.0-rc.1`）。
- 升级 DSH 后，先在临时会话里确认新版本仍能加载该模式，再用于正式工作。
- 人格提示词来自本项目原创的 `presets/naiwa-crew/persona.md`；插件行按 DSH 公开的配置格式与标准模式组合声明。
