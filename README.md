# dsh-agent-kit

一个**与 OpenAI / DeepSeek 接口兼容**的编码智能体核心包。给 DSH（DeepSeek Harness）以及任何能调用 `chat/completions` 的宿主使用：一份系统提示、一组函数式工具定义、一个可直接跑的工具循环。

- 模型侧零改动：只用标准 `messages + tools + tool_calls`
- 默认对接 `https://api.deepseek.com`，`deepseek-chat` / `deepseek-reasoner` 均可
- 也兼容任何 OpenAI 兼容端点（vLLM、Ollama、OpenRouter、自建网关）
- 全部提示文本、工具描述、技能文档均为本项目原创撰写，不含任何第三方厂商的文案或代码

## 30 秒上手

```bash
pip install httpx

# 环境变量
# Windows: $env:DEEPSEEK_API_KEY="sk-..."
export DEEPSEEK_API_KEY="sk-..."

python -m dsh_agent_kit "把 src/utils.py 里重复的日期解析抽成一个函数，并补测试"
```

不设 API Key 时进入 `--dry-run`：只打印将要发给模型的请求体，便于对接调试。

## 它由四层组成

| 层 | 位置 | 作用 |
| --- | --- | --- |
| 提示层 | `dsh_agent_kit/prompts/` | 主系统提示 + 三个子角色（检索/规划/执行） |
| 工具层 | `dsh_agent_kit/tools/` | 10 个工具的 JSON Schema（`schemas.json`）+ 本地执行器 |
| 运行时 | `dsh_agent_kit/runtime/` | 消息规范化、工具调用循环、风险确认、上下文裁剪 |
| 适配层 | `dsh_agent_kit/adapters/` | 把内部请求折算成 DeepSeek / 通用 OpenAI 两种形态 |

## 工具清单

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

Schema 是纯 JSON，可直接塞给别的框架：`dsh_agent_kit/tools/schemas.json`。

## 直接在别的框架里用

只想要提示词和工具定义、不要这个 Python 运行时：

```python
import json, pathlib
root = pathlib.Path("dsh-agent-kit")
system_prompt = (root / "dsh_agent_kit/prompts/system.md").read_text(encoding="utf-8")
tools = json.loads((root / "dsh_agent_kit/tools/schemas.json").read_text(encoding="utf-8"))
# tools -> 你的 client.chat.completions.create(tools=tools, ...)
```

`system.md` 里留有 `{{TOOL_NAMES}}`、`{{WORKDIR}}`、`{{SKILLS_INDEX}}` 占位，由
`dsh_agent_kit.prompts.loader.build_system_prompt()` 填充；不用填充也能跑，占位落空而已。

## 作为 DSH 模式使用（不需要写代码）

如果你只是想在 DSH（DeepSeek Harness）里**多一个可选模式**，不用装这个 Python 包，用 [presets/naiwa-crew](presets/naiwa-crew)：

```bash
cd presets/naiwa-crew
python install.py --list      # 列出本机可作为骨架的模式组合
python install.py --dry-run   # 预览将要写入的内容
python install.py            # 装到 <DSH 数据目录>/.agent-presets/naiwa-crew
```

装完完全退出并重启 DSH，模式选择器里会多一项「奶娃搬砖队」，与原有模式并存，不改动任何现有文件。卸载用 `python install.py --uninstall`。

要点：

- 模式复用 DSH 自带的工具（`read`/`write`/`edit`/`glob`/`grep`/`pwsh`/`todo_write`/`ask_user_question`/`skill`/`subagent`/`goal`/`web_search`），**不需要**本包的运行时，也就不存在"工具没人执行"的问题。
- 提示词里的工具名必须是宿主的真名。加前缀（如 `a_read`）会让宿主的注册表找不到该工具，模型会一直空转——所以这里一个前缀都没加。
- 安装器读取本机已有的模式组合当骨架，只替换 persona 段落，不把宿主的配置文件复制进本仓库。

## 配置

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `DSH_BASE_URL` | `https://api.deepseek.com` | 兼容端点根地址 |
| `DSH_MODEL` | `deepseek-chat` | 模型名 |
| `DSH_API_KEY` | 读 `DEEPSEEK_API_KEY` | 密钥 |
| `DSH_MAX_TOKENS` | `8192` | 单轮上限，超出按模型能力回落 |
| `DSH_TEMPERATURE` | `0.3` | 编码任务建议 0.2–0.4 |
| `DSH_MAX_STEPS` | `40` | 单次会话的工具循环上限 |
| `DSH_AUTO_APPROVE` | `false` | 关闭风险操作确认（仅限一次性脚本） |

## 兼容性备注

- 关掉思考模式时（`deepseek-chat`）不返回 `reasoning_content`；开启时会返回，本包**不把它回灌**进上下文，避免上游 400。
- 不使用 `cache_control`、`thinking.budget`、`tool_choice: {"type":"tool"}` 等某一家私有字段。
- 不发送 `parallel_tool_calls`：依赖模型自主决定一次吐几个 `tool_calls`，循环层按序执行并逐条回填。
- 上下文按 `token_budget` 粗估裁剪：优先丢最早的完整轮次，工具结果先缩略后丢弃。

## 边界与免责

- 本包是**独立实现**，与任何闭源商业产品无隶属、代言、授权关系；不含任何第三方的提示文本、工具描述、商标或内部标识符。详见 [NOTICE.md](NOTICE.md)。
- 包内工具会在本机执行命令、改文件。默认对不可逆或影响共享状态的操作要求确认，但**不构成沙箱**。在容器或专用工作目录里跑，别拿生产仓库试。
- 模型输出可能出错。上线前自己审一遍 diff。

## 目录

```
dsh-agent-kit/
├── README.md  NOTICE.md  LICENSE  .gitignore
├── plugin.json            ← 宿主可读的清单
├── pyproject.toml
├── dsh_agent_kit/
│   ├── prompts/           system.md + subagents/
│   ├── tools/             schemas.json + registry.py + handlers.py
│   ├── runtime/           messages.py client.py loop.py policy.py
│   └── adapters/          deepseek.py openai_compat.py
├── skills/                可复用的技能文档（原创）
├── presets/naiwa-crew/    宿主模式（奶娃搬砖队）+ 安装器
├── examples/quickstart.py
└── tests/test_smoke.py
```

MIT License。
