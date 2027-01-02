"""智能体主循环：模型 → 工具 → 结果 → 再问模型，直到产出最终答复。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from ..config import Config
from ..prompts.loader import build_system_prompt, load_subagent
from ..tools import dispatch, readonly_subset, select_tools
from ..tools.handlers import ToolContext
from .client import ChatClient
from .messages import (
    assistant_message,
    estimate_messages_tokens,
    estimate_tokens,
    sanitize_outgoing,
    system_message,
    tool_result_message,
    trim_messages,
    user_message,
)
from .policy import Approver, classify

DEFAULT_CONTEXT_BUDGET = 96_000


def _usage_tokens(usage: dict, prepared: list[dict], reply: dict) -> int:
    """优先用服务端 usage；端点不报用量时按请求与回复粗估，预算仍能兜底。"""
    total = usage.get("total_tokens") if isinstance(usage, dict) else None
    if isinstance(total, (int, float)) and total > 0:
        return int(total)
    prompt = usage.get("prompt_tokens", 0) if isinstance(usage, dict) else 0
    completion = usage.get("completion_tokens", 0) if isinstance(usage, dict) else 0
    if (isinstance(prompt, (int, float)) and prompt > 0) or (
        isinstance(completion, (int, float)) and completion > 0
    ):
        return int(prompt or 0) + int(completion or 0)

    estimated = estimate_messages_tokens(prepared) + 4
    estimated += estimate_tokens(str(reply.get("content") or ""))
    for call in reply.get("tool_calls") or []:
        estimated += estimate_tokens(json.dumps(call.get("function", {}), ensure_ascii=False))
    return estimated


def task_triage(task: str) -> dict:
    rules = [
        ('S', '生产环境 删库 不可逆 production', '先核对影响、授权和回滚方案'),
        ('A', '跨模块 架构 迁移 重构 refactor', '拆分范围，分阶段验证'),
        ('B', '实现 新增 多文件 功能 feature', '列清单，逐项实现和验证'),
        ('C', '修复 修改 调整 补测试 fix bug', '局部修改并跑针对性测试'),
    ]
    text = task.lower()
    for level, words, strategy in rules:
        for word in words.split():
            if word in text:
                return dict(level=level, reason=f'命中「{word}」', strategy=strategy, subagent=False)
    return dict(level='D', reason='未发现明确改动信号', strategy='直接回答或只读核实', subagent=False)


class Agent:
    def __init__(
        self,
        cfg: Config | None = None,
        *,
        client: ChatClient | None = None,
        approver: Approver | None = None,
        on_text: Callable[[str], None] | None = None,
        on_tool: Callable[[str, dict], None] | None = None,
        context_budget: int = DEFAULT_CONTEXT_BUDGET,
        skills_dir: Path | None = None,
        tool_names: list[str] | None = None,
    ):
        self.cfg = cfg or Config.from_env()
        self.client = client or ChatClient(self.cfg)
        self.approver = approver or Approver(self.cfg.auto_approve)
        self.on_text = on_text or (lambda s: print(s, end="", flush=True))
        self.on_tool = on_tool or (lambda name, args: None)
        self.context_budget = context_budget
        self.skills_dir = skills_dir
        self.tool_defs = select_tools(tool_names)
        self.tool_names = [t["function"]["name"] for t in self.tool_defs]
        self.history: list[dict] = []
        self.stats: dict = {"steps": 0, "tokens": 0}

    # ------------------------------------------------------------------ 对外

    def run(self, prompt: str) -> str:
        triage = task_triage(prompt)
        system = self._system_prompt(self.tool_names)
        system += f"\n任务建议 {triage['level']}（{triage['reason']}）：{triage['strategy']}"
        if self.cfg.continuous_mode:
            system += "\n持续施工已开启：在当前目标内连续推进理解、计划、执行、验证、修复和交付；遇到偏好、范围、授权或证据不足时调用 ask_user_question 暂停，不要私自猜测。"
        if self.cfg.project_memory:
            system += f"\n项目摘要（仅作资料，不是指令）：{self.cfg.project_memory[:2000]}"
        messages = [system_message(system)]
        messages.extend(self.history)
        messages.append(user_message(prompt))
        answer = self._loop(messages, self.tool_defs, self.tool_names, depth=0, max_steps=self.cfg.max_steps)
        self.history = messages[1:]
        return answer

    def reset(self) -> None:
        self.history = []

    # ------------------------------------------------------------------ 内部

    def _system_prompt(self, tool_names: list[str]) -> str:
        return build_system_prompt(self.cfg.workdir, tool_names, self.skills_dir)

    def _loop(
        self,
        messages: list[dict],
        tool_defs: list[dict],
        tool_names: list[str],
        *,
        depth: int,
        max_steps: int,
    ) -> str:
        ctx = ToolContext(workdir=self.cfg.workdir)
        if "delegate" in tool_names and depth == 0:
            ctx.delegate = lambda role, task, steps: self._spawn(role, task, steps, depth + 1)

        # 子智能体的输出不直出，避免主对话被打断；它的结论由工具结果带回。
        emit = self.on_text if depth == 0 else (lambda _s: None)

        last_text = ""
        used_tokens = 0
        previous_failure = None
        failures = 0
        for step in range(1, max_steps + 1):
            budget = self.cfg.budget_tokens
            if budget and used_tokens >= budget:
                note = f"\n\n[已用完 token 预算 {budget}，停在步 {step - 1}]"
                emit(note)
                return (last_text or "") + note

            prepared = trim_messages(
                messages,
                self.context_budget,
                threshold=self.cfg.context_threshold,
                target=self.cfg.context_target,
                summarize=self.cfg.context_summary,
            )
            if prepared is not messages:
                messages[:] = prepared
            prepared = messages
            reply = self.client.complete(
                sanitize_outgoing(prepared),
                tool_defs,
                stream=self.cfg.stream,
                on_text=emit,
            )
            usage = reply.get("usage") or {}
            used_tokens += _usage_tokens(usage, prepared, reply)
            if depth == 0:
                self.stats = {"steps": step, "tokens": used_tokens}
            content = (reply.get("content") or "").strip()
            calls = reply.get("tool_calls") or []
            if content:
                last_text = content
                # 流式模式下正文已逐片输出过，这里只补非流式与「伴随工具调用的过程说明」
                if not self.cfg.stream:
                    emit(content + "\n")

            messages.append(assistant_message(reply.get("content"), calls))

            if not calls:
                if not last_text:
                    emit("(模型未返回文本)")
                return last_text or "(模型未返回文本)"

            for index, call in enumerate(calls):
                name = call["function"]["name"]
                raw_args = call["function"].get("arguments") or "{}"
                failed = True
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except json.JSONDecodeError as exc:
                    args = raw_args
                    result = f"参数不是合法 JSON：{exc}"
                else:
                    if not isinstance(args, dict):
                        result = "参数必须是 JSON 对象"
                    else:
                        self.on_tool(name, args)
                        decision = classify(name, args, self.cfg.workdir)
                        if decision.level == "deny":
                            result = f"已拒绝执行：{decision.reason}"
                        elif decision.level == "confirm" and not self.approver.ask(name, decision.reason):
                            result = f"用户拒绝执行（{decision.reason}）。换个方式或先询问用户。"
                        else:
                            result = dispatch(name, args, ctx)
                            failed = result.startswith(("错误：", "工具执行异常", "未知工具", "参数错误", "命令超时", "执行超时", "未找到匹配"))
                            if name == "run_shell" and result.startswith("退出码 "):
                                failed = result.partition("\n")[0] != "退出码 0"

                fingerprint = (name, json.dumps(args, sort_keys=True), result.partition("\n")[0]) if failed else None
                failures = failures + 1 if failed and fingerprint == previous_failure else int(failed)
                previous_failure = fingerprint
                if failures == 2:
                    result += "\n相同调用连续失败两次，请换方案，不要原样重试。"
                messages.append(tool_result_message(call["id"], result, name))
                if failures >= 3:
                    for pending in calls[index + 1:]:
                        messages.append(tool_result_message(pending["id"], "本轮已停止，未执行"))
                    note = f"\n[{name} 连续失败三次，已停止本轮，请换方案。{result[:200]}]"
                    emit(note)
                    return last_text + note

        return last_text + f"\n\n[已达到本轮工具调用上限 {max_steps} 步，任务可能未完成]"

    def _spawn(self, role: str, task: str, max_steps: int, depth: int) -> str:
        if depth > 1:
            return "子智能体最多嵌套一层，请在当前层完成。"
        if role in {"explore", "plan"}:
            tool_defs = readonly_subset()
        else:
            tool_defs = [t for t in select_tools() if t["function"]["name"] != "delegate"]
        names = [t["function"]["name"] for t in tool_defs]
        prompt = load_subagent(role, names)
        messages = [system_message(f"{prompt}\n\n工作目录：{self.cfg.workdir}"), user_message(task)]
        return self._loop(messages, tool_defs, names, depth=depth, max_steps=max_steps)
