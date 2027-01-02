# naiwa-crew

给 **DSH（DeepSeek Harness）** 增加一个可选的编码智能体模式「**奶娃搬砖队**」，同时提供一个与 OpenAI / DeepSeek 接口兼容的独立 Python 编码智能体核心包。

- 作为 DSH bundle：一条 `cordis.patch.yml` 声明一个完整模式，装完即出现在模式选择器里
- 复用 DSH 的文件、终端、搜索和子智能体能力，另由 `index.js` 注册七个工具
- Python 部分：只用标准 `messages + tools + tool_calls`，默认对接 `https://api.deepseek.com`
- 全部提示文本、工具描述、技能文档均为本项目原创撰写，不含任何第三方厂商的文案或代码

---

## 一、在 DSH 里当作「模式」使用（推荐）

**不需要安装 Python 包。** 仓库根目录就是一个 DSH bundle，模式信息写在 `package.json` 的 `dsh.bundle` 与 `cordis.patch.yml` 里。

### 安装

在 DSH 的插件管理里安装本 bundle；或者在 DSH 对话里把本仓库的**绝对路径**或 **GitHub 地址**发给智能体，说“安装这个 bundle”，让它通过插件管理接口把包装进当前 profile 并启用。只把包安装成依赖还不够，要确认 bundle 已启用。

三种装法，任选其一（都会写进 profile 的 `package.json` 依赖与 `dsh.profile.bundles`）：

```bash
# 1. npm（已发布时最省事）
pnpm add naiwa-crew

# 2. 直接装 GitHub 仓库，不等 npm 发布
pnpm add github:Demon4999/naiwa-crew

# 3. 本地开发用 link
pnpm add "link:/path/to/naiwa-crew"
```

发布：仓库带 `.github/workflows/release.yml`，推 `v*` 标签即自动 `npm publish`（需在仓库 secret 放 `NPM_TOKEN`）。

安装并激活 bundle 后，新建会话，在模式选择器里选 **奶娃搬砖队**；如果界面还没刷新，重新加载页面或重启 DSH。

> 旧版安装器（`install.py`）会在 profile 的 `cordis.patch.yml` 里留一条失效的 `preset-naiwa-crew` 声明（`text:` 人格 + 已不存在的插件），它会在 bundle 之上覆盖掉新声明。如果以前装过，先清理再装：
>
> ```bash
> python presets/naiwa-crew/migrate.py
> ```
>
> 脚本自动找到含旧声明的 profile；找不到或有多个时可传 `--patch "C:\Users\你\.dsh\profiles\desktop\cordis.patch.yml"`。它只删除那一条、其余内容原样保留，并在改动前写备份。

### 这个模式包含什么

- 人格提示词来自本仓库原创的 `presets/naiwa-crew/persona.md`，通过 `@deepseek-ai/dsh-persona` 的 `prefix` 字段注入
- 标准工具链：文件读写与搜索、PowerShell / Bash（按系统自动启用）、任务清单、子智能体（spawn / fork）、问答面板、网页搜索与抓取、技能、目标、计划模式、上下文压缩
- `ask_user_question` 直接使用 DSH 原生问答面板。一次可提交多个问题，每题支持单选、多选和自定义输入，返回 `answers[].selected` 与可选的 `answers[].custom`。推荐项没有独立布尔字段，只有在有证据时把选项 label 写成 `方案 A（推荐）`，面板会显示推荐标记。
- 默认持续施工当前任务，按理解、计划、执行、验证、修复、交付连续推进。持续不是无限循环，完成目标、验证通过、预算用尽或需要用户拍板时停止。
- `project_scan` 读取技术栈、清单和顶层目录，`code_outline` 返回声明与行号。`read_symbol(path, name, max_lines)` 按大纲、缩进和括号估算 Python/JS/TS 代码范围，支持 `Class.method`，默认 120 行，最多 400 行，返回 `start_line`、`end_line`、`symbol`、`content` 和截断标记。复杂语法请按行核对。
- `task_triage(task)` 按关键词给出等级、依据和建议。S 涉及高风险操作，A 跨模块，B 功能开发，C 局部修改，D 问答或只读。分级不授权操作，默认不启动子智能体。`subagent-model-pool` 按 role 定制模型和身份，本预设只约定任务边界、只读 explore/plan 和限授权范围的 worker。
- `project_memory` 按需只读项目根目录（会话 cwd）下用户创建的 `.dsh-project-memory.json`。缺失时摘要为空，仅取 `stack`、`commands`、`rules`、`decisions`、`notes`，合计最多 2000 字符。仅在用户明确要求时通过普通 `write`/`edit` 更新，不保存完整聊天历史。
- `apply_and_check` 批量修改文件并顺序执行验证。`finish_gate` 执行指定或自动探测的命令，列出未跟踪文件，默认清理临时文件（非 Git 目录也会清理，可传 `cleanup: false` 关闭）。两者遇错即停，同一会话连续调用时跳过刚失败的相同命令，批量工具实际改动文件后可重新验证。
- `finish_gate.status` 只有 `passed` 算通过。`failed` 表示失败或跳过上次失败命令，`no_checks` 表示没有检查命令，后两者均返回 `passed: false`。
- 当前模式按 `DEFAULT_ALLOWED_TOOLS` 限制继承工具。
- 兼容运行时：DSH `0.4.0-rc.1`（`engines.dsh` 为 `^0.4.0-rc.1`）
- 升级 DSH 后若模式未加载，先检查插件管理里的 bundle 状态；插件包名或配置项随新版本变化时，更新 `presets/naiwa-crew/plugins.yml` 后重新生成

### 从源码重新生成

根目录 `cordis.patch.yml` 是生成物，不要手改。修改 `presets/naiwa-crew/persona.md`、`preset.yml` 或 `plugins.yml` 后：

```bash
pip install pyyaml
python scripts/build_preset.py          # 重写 cordis.patch.yml
python scripts/build_preset.py --check  # CI 用：不同步则失败
```

`presets/naiwa-crew/plugins.yml` 支持 `!!js` 表达式；生成器会保留它，并把 `persona.md` 全文写进 `persona` 行的 `config.prefix`。目录说明：

```
presets/naiwa-crew/
├── preset.yml     模式元数据（id / name / description / order / persona / plugins）
├── persona.md     人格提示词正文
├── plugins.yml    模式内的插件行
└── migrate.py     清理旧版安装器残留的 profile 声明
```

---

## 二、Python 编码智能体核心（可单独使用）

```bash
pip install httpx

# 环境变量
# Windows: $env:DEEPSEEK_API_KEY="sk-..."
export DEEPSEEK_API_KEY="sk-..."

python -m dsh_agent_kit "把 src/utils.py 里重复的日期解析抽成一个函数，并补测试"
```

不设 API Key 时进入 `--dry-run`：只打印将要发给模型的请求体，便于对接调试。

### 它由四层组成

| 层 | 位置 | 作用 |
| --- | --- | --- |
| 提示层 | `dsh_agent_kit/prompts/` | 主系统提示 + 三个子角色（检索/规划/执行） |
| 工具层 | `dsh_agent_kit/tools/` | 11 个工具的 JSON Schema（`schemas.json`）+ 本地执行器 |
| 运行时 | `dsh_agent_kit/runtime/` | 消息规范化、工具调用循环、风险确认、上下文裁剪 |
| 适配层 | `dsh_agent_kit/adapters/` | 把内部请求折算成 DeepSeek / 通用 OpenAI 两种形态 |

### 工具清单

| 工具 | 说明 | 只读 |
| --- | --- | --- |
| `read_file` | 按行区间读取文本文件 | 是 |
| `list_dir` | 列目录，含类型与大小 | 是 |
| `glob_files` | 按通配符找文件名 | 是 |
| `grep_text` | 正则检索文件内容 | 是 |
| `write_file` | 整文件写入（先读后写） | 否 |
| `edit_file` | 精确串替换，支持全量替换 | 否 |
| `run_shell` | 执行命令，返回 stdout/stderr/退出码 | 否 |
| `update_todo` | 维护任务清单，供长任务跟踪 | 否 |
| `delegate` | 派子智能体（只读检索 / 规划 / 执行） | 视角色 |
| `web_fetch` | 抓取网页并转可读文本 | 是 |
| `task_triage` | 给任务建议 S/A/B/C/D 等级 | 是 |
| `project_memory` | 读取用户创建的项目短摘要 | 是 |
| `read_symbol` | 按符号读取 Python/JS/TS 代码片段 | 是 |

Schema 是纯 JSON，可直接塞给别的框架：`dsh_agent_kit/tools/schemas.json`。

### 直接在别的框架里用

只想要提示词和工具定义、不要这个 Python 运行时：

```python
import json, pathlib
root = pathlib.Path("naiwa-crew")
system_prompt = (root / "dsh_agent_kit/prompts/system.md").read_text(encoding="utf-8")
tools = json.loads((root / "dsh_agent_kit/tools/schemas.json").read_text(encoding="utf-8"))
# tools -> 你的 client.chat.completions.create(tools=tools, ...)
```

`system.md` 里留有 `{{TOOL_NAMES}}`、`{{WORKDIR}}`、`{{SKILLS_INDEX}}` 占位，由
`dsh_agent_kit.prompts.loader.build_system_prompt()` 填充；不用填充也能跑，占位落空而已。

### 配置

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `DSH_BASE_URL` | `https://api.deepseek.com` | 兼容端点根地址 |
| `DSH_MODEL` | `deepseek-chat` | 模型名 |
| `DSH_API_KEY` | 读 `DEEPSEEK_API_KEY` | 密钥 |
| `DSH_MAX_TOKENS` | `8192` | 单轮上限，超出按模型能力回落 |
| `DSH_TEMPERATURE` | `0.3` | 编码任务建议 0.2–0.4 |
| `DSH_MAX_STEPS` | `40` | 单次会话的工具循环上限 |
| `DSH_BUDGET_TOKENS` | `0` | token 预算，0 表示不限；用完即停并说明停在哪 |
| `DSH_AUTO_APPROVE` | `false` | 关闭风险操作确认（仅限一次性脚本） |
| `DSH_STREAM_USAGE` | `true` | 流式请求附带 `stream_options.include_usage`；端点不兼容时可设为 `false`，此时预算按内容粗估 |
| `DSH_PROJECT_MEMORY` | 空 | 可选的项目短摘要，最多注入 2000 字符，不保存完整聊天历史 |
| `DSH_CONTEXT_THRESHOLD` | `0.8` | 上下文占用达到该比例即触发压缩，运行中的每一步都会检查 |
| `DSH_CONTEXT_TARGET` | `0.6` | 触发压缩后的目标占用比例，低于阈值以留出后续工具输出空间 |
| `DSH_CONTEXT_SUMMARY` | `true` | 是否在裁剪上下文时保留早期用户请求的短摘要 |
| `DSH_CONTINUOUS` | `true` | Python 核心是否在当前任务内持续推进各阶段，完成、验证通过、预算用尽或需要用户拍板时停止 |

### 兼容性备注

- 关掉思考模式时（`deepseek-chat`）不返回 `reasoning_content`；开启时会返回，本包**不把它回灌**进上下文，避免上游 400。
- 不使用 `cache_control`、`thinking.budget`、`tool_choice: {"type":"tool"}` 等某一家私有字段。
- 不发送 `parallel_tool_calls`：依赖模型自主决定一次吐几个 `tool_calls`，循环层按序执行并逐条回填。
- 上下文按 `token_budget` 粗估裁剪：占用达到 `DSH_CONTEXT_THRESHOLD`（默认 80%）时在工具循环中立即压缩到 `DSH_CONTEXT_TARGET`（默认 60%），并同步写回运行中的消息历史；工具结果先缩略，丢弃时按“assistant 的 `tool_calls` + 它的全部 `tool` 结果”整组处理，不会留下孤立工具结果或丢失调用声明。
- DSH 模式在 `presets/naiwa-crew/plugins.yml` 中显式开启 `compaction-basic.auto: true`：上下文到 80% 时在步骤之间自动压缩，允许重试，运行中同样生效。
- 流式响应会读取末尾 `usage` 分片（即使它的 `choices` 为空）；端点不支持流式 usage 时可关闭 `DSH_STREAM_USAGE`，预算按请求与回复内容粗估，仍能停止。
- `web_fetch` 只允许公网 `http/https`：每一跳都检查解析出的地址、拒绝内嵌用户名密码和私网/回环地址，最多 5 次重定向，并流式截断超大响应。
- `read_file` / 列表 / 搜索访问工作目录之外会要求确认；`run_shell` 的自动放行白名单只覆盖只读/测试构建命令，含管道、重定向、命令替换、环境变量展开或越界路径时改为确认。

---

## 三、上传到 GitHub

仓库已包含 CI（`.github/workflows/ci.yml`）。如果本地还没有 `origin`：

```bash
git remote add origin https://github.com/Demon4999/naiwa-crew.git
git push -u origin main
```

推送后，其他人可以在 DSH 里把该 GitHub 地址交给智能体，让它通过插件管理安装这个 bundle。

## 四、测试

```bash
pip install httpx pyyaml
python -m unittest discover -s tests
python scripts/build_preset.py --check
```

在 Windows 的受限沙箱（例如 DSH 自带沙箱）里，Python `tempfile` 创建的目录 ACL 可能不允许再写入，测试会报指向临时目录的 `PermissionError`。在普通终端里运行测试即可；CI 在标准的 GitHub 托管 runner 上运行，不受此影响。

## 边界与免责

- 本包是**独立实现**，与任何闭源商业产品无隶属、代言、授权关系；不含任何第三方的提示文本、工具描述、商标或内部标识符。详见 [NOTICE.md](NOTICE.md)。
- 包内工具会在本机执行命令、改文件。默认对不可逆或影响共享状态的操作要求确认，但**不构成沙箱**。在容器或专用工作目录里跑，别拿生产仓库试。
- `web_fetch` 的地址检查基于请求前的 DNS 解析，没有固定连接到已校验 IP，不能完全防御恶意 DNS 重绑定；需要强隔离时请配合网络出口策略。命令白名单也只用于减少确认次数，不是安全边界。
- 模型输出可能出错。上线前自己审一遍 diff。

## 目录

```
naiwa-crew/
├── README.md  NOTICE.md  LICENSE  .gitignore
├── package.json           ← DSH bundle 清单（dsh.bundle.patch）
├── cordis.patch.yml       ← 生成物：注册 naiwa-crew 模式
├── locale/                ← 插件管理里显示的标题与描述
├── icon.svg               ← 插件图标
├── docs/DETAIL.md         ← 模式说明与迁移指引
├── scripts/build_preset.py
├── plugin.json            ← 旧的宿主清单（保留兼容）
├── pyproject.toml
├── dsh_agent_kit/
│   ├── prompts/           system.md + subagents/
│   ├── tools/             schemas.json + registry.py + handlers.py
│   ├── runtime/           messages.py client.py loop.py policy.py
│   └── adapters/          deepseek.py openai_compat.py
├── skills/                可复用的技能文档（原创）
├── presets/naiwa-crew/    模式源文件 + 旧声明清理脚本
├── examples/quickstart.py
└── tests/                 test_smoke.py + test_preset.py + test_regressions.py
```

MIT License。
