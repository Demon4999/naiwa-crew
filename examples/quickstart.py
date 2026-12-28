"""最小可用示例：把 Agent 接进你自己的程序。

运行前设置 DSH_API_KEY（或 DEEPSEEK_API_KEY）。
"""

from pathlib import Path

from dsh_agent_kit import Agent, Config
from dsh_agent_kit.runtime.policy import Approver


def ask_user(tool: str, detail: str) -> bool:
    """把确认交给你自己的界面：GUI 弹窗、IM 消息、串口信号都行。"""
    answer = input(f"[{tool}] {detail}\n继续？[y/N] ").strip().lower()
    return answer in {"y", "yes"}


def main() -> None:
    cfg = Config.from_env(
        workdir=Path("./sandbox"),   # 限定作用范围，别让它跑到别的目录
        model="deepseek-chat",
        max_steps=30,
        stream=True,
    )
    agent = Agent(
        cfg,
        approver=Approver(cfg.auto_approve, callback=ask_user),
        on_text=lambda s: print(s, end="", flush=True),
        on_tool=lambda name, args: print(f"\n· 调用 {name}"),
    )

    answer = agent.run("统计这个目录下各语言的代码行数，写进 CODE_STATS.md")
    # 正文已在 on_text 里实时打印，这里拿到的返回值适合写日志或落库
    print(f"\n---\n本轮结束，最终答复 {len(answer)} 字符")


if __name__ == "__main__":
    main()
