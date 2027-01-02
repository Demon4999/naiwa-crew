"""命令行入口。

用法：
    python -m dsh_agent_kit "描述任务"
    python -m dsh_agent_kit --dry-run "描述任务"      # 只打印请求体，不联网
    python -m dsh_agent_kit --workdir ./proj --model deepseek-reasoner "任务"
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .adapters import get_adapter
from .config import Config
from .prompts.loader import build_system_prompt
from .runtime.loop import Agent
from .runtime.policy import Approver
from .tools import select_tools


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="dsh-agent", description="OpenAI/DeepSeek 兼容的编码智能体")
    p.add_argument("prompt", nargs="*", help="任务描述")
    p.add_argument("--workdir", default=None, help="工作目录，默认当前目录")
    p.add_argument("--model", default=None, help="模型名，默认 deepseek-chat")
    p.add_argument("--base-url", default=None, help="兼容端点根地址")
    p.add_argument("--max-steps", type=int, default=None, help="工具循环上限")
    p.add_argument("--temperature", type=float, default=None)
    p.add_argument("--stream", action="store_true", help="流式输出")
    p.add_argument("--auto-approve", action="store_true", help="跳过风险操作确认")
    p.add_argument("--dry-run", action="store_true", help="只打印请求体，不发起调用")
    p.add_argument("--print-tools", action="store_true", help="打印工具 schema 后退出")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.print_tools:
        print(json.dumps(select_tools(), ensure_ascii=False, indent=2))
        return 0

    prompt = " ".join(args.prompt).strip()
    if not prompt:
        print("缺少任务描述。示例：python -m dsh_agent_kit \"修复 tests 里失败的用例\"", file=sys.stderr)
        return 2

    cfg = Config.from_env(
        workdir=Path(args.workdir) if args.workdir else None,
        model=args.model,
        base_url=args.base_url,
        max_steps=args.max_steps,
        temperature=args.temperature,
        auto_approve=True if args.auto_approve else None,
        stream=True if args.stream else None,
    )

    if args.dry_run:
        tool_defs = select_tools()
        names = [t["function"]["name"] for t in tool_defs]
        messages = [
            {"role": "system", "content": build_system_prompt(cfg.workdir, names)},
            {"role": "user", "content": prompt},
        ]
        payload = get_adapter(cfg).build_payload(cfg, messages, tool_defs, stream=False)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    agent = Agent(cfg, approver=Approver(cfg.auto_approve))
    try:
        answer = agent.run(prompt)
    except KeyboardInterrupt:
        print("\n已中断。", file=sys.stderr)
        return 130
    except RuntimeError as exc:
        print(f"运行失败：{exc}", file=sys.stderr)
        return 1
    # 正文已由 on_text（默认打到 stdout）逐段输出，这里只收个尾
    if cfg.stream or not answer:
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
