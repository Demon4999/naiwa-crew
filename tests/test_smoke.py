"""离线冒烟测试：不需要网络，不消耗额度。

    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dsh_agent_kit import Agent, Config
from dsh_agent_kit.adapters import deepseek, openai_compat
from dsh_agent_kit.prompts.loader import build_system_prompt, load_subagent, skills_index
from dsh_agent_kit.runtime.messages import (
    assistant_message,
    sanitize_outgoing,
    system_message,
    tool_result_message,
    trim_messages,
    user_message,
)
from dsh_agent_kit.runtime.policy import classify
from dsh_agent_kit.tools import dispatch, load_schemas, validate_arguments
from dsh_agent_kit.tools.handlers import ToolContext


class SchemaTest(unittest.TestCase):
    def test_shape(self):
        schemas = load_schemas()
        self.assertEqual(len(schemas), 11)
        names = [s["function"]["name"] for s in schemas]
        self.assertEqual(len(names), len(set(names)))
        for item in schemas:
            self.assertEqual(item["type"], "function")
            fn = item["function"]
            self.assertTrue(fn["description"].strip())
            params = fn["parameters"]
            self.assertEqual(params["type"], "object")
            for key in params.get("required", []):
                self.assertIn(key, params["properties"], f"{fn['name']} 的必填项 {key} 未定义")

    def test_validation(self):
        fn = {s["function"]["name"]: s["function"] for s in load_schemas()}["edit_file"]
        self.assertIn("缺少必填参数", validate_arguments(fn, {"path": "a"}))
        self.assertIn("未定义参数", validate_arguments(fn, {"path": "a", "old_string": "", "new_string": "", "x": 1}))
        self.assertIn("类型应为", validate_arguments(fn, {"path": 1, "old_string": "", "new_string": ""}))
        self.assertIsNone(validate_arguments(fn, {"path": "a", "old_string": "", "new_string": ""}))


class HandlerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ctx = ToolContext(workdir=self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_read_write_edit(self):
        (self.root / "a.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
        out = dispatch("read_file", {"path": "a.txt"}, self.ctx)
        self.assertIn("two", out)
        # 写过读检查
        self.assertIn("拒绝覆盖", dispatch("write_file", {"path": "a.txt", "content": "x"}, ToolContext(workdir=self.root)))
        self.assertIn("未找到匹配", dispatch("edit_file", {"path": "a.txt", "old_string": "nope", "new_string": "y"}, self.ctx))
        self.assertIn("已改", dispatch("edit_file", {"path": "a.txt", "old_string": "two", "new_string": "2"}, self.ctx))
        self.assertEqual((self.root / "a.txt").read_text(encoding="utf-8"), "one\n2\nthree\n")

    def test_new_file_and_dirs(self):
        out = dispatch("write_file", {"path": "sub/dir/b.md", "content": "hi"}, self.ctx)
        self.assertIn("新建", out)
        self.assertTrue((self.root / "sub/dir/b.md").exists())

    def test_search(self):
        (self.root / "pkg").mkdir()
        (self.root / "pkg" / "m.py").write_text("def handler():\n    return 1\n", encoding="utf-8")
        self.assertIn("m.py", dispatch("grep_text", {"pattern": "def handler"}, self.ctx))
        self.assertIn("m.py", dispatch("glob_files", {"pattern": "*.py"}, self.ctx))
        self.assertIn("pkg", dispatch("list_dir", {}, self.ctx))

    def test_todo(self):
        out = dispatch("update_todo", {"items": [{"id": "t1", "content": "读代码", "status": "done"}]}, self.ctx)
        self.assertIn("1/1", out)

    def test_question_panel_payload_is_bounded_and_structured(self):
        out = dispatch(
            "ask_user_question",
            {"questions": [{"id": "style", "question": "选择风格", "options": [{"label": "简洁（推荐）"}], "multi_select": False}]},
            self.ctx,
        )
        payload = json.loads(out)
        self.assertEqual(payload["questions"][0]["id"], "style")
        self.assertEqual(payload["questions"][0]["options"][0]["label"], "简洁（推荐）")
        self.assertIn("问答 UI", payload["note"])


class MessageTest(unittest.TestCase):
    def test_sanitize_drops_reasoning(self):
        msgs = [{"role": "assistant", "content": "", "reasoning_content": "内部推理"}]
        cleaned = sanitize_outgoing(msgs)
        self.assertNotIn("reasoning_content", cleaned[0])

    def test_tool_call_arguments_are_strings(self):
        msg = assistant_message(None, [{"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": {"path": "a"}}}])
        cleaned = sanitize_outgoing([msg])
        self.assertIsInstance(cleaned[0]["tool_calls"][0]["function"]["arguments"], str)
        self.assertEqual(json.loads(cleaned[0]["tool_calls"][0]["function"]["arguments"]), {"path": "a"})

    def test_trim_keeps_system_and_tail(self):
        msgs = [system_message("sys")]
        for i in range(40):
            msgs.append(user_message("x" * 4000))
        trimmed = trim_messages(msgs, budget=6000)
        self.assertEqual(trimmed[0]["role"], "system")
        self.assertLess(len(trimmed), len(msgs))
        self.assertEqual(trimmed[-1], msgs[-1])


class PolicyTest(unittest.TestCase):
    def setUp(self):
        self.workdir = Path.cwd()

    def test_levels(self):
        self.assertEqual(classify("read_file", {"path": "a"}, self.workdir).level, "allow")
        self.assertEqual(classify("write_file", {"path": "a"}, self.workdir).level, "allow")
        self.assertEqual(classify("write_file", {"path": str(Path.home() / "x")}, self.workdir).level, "confirm")
        self.assertEqual(classify("run_shell", {"command": "git status"}, self.workdir).level, "allow")
        self.assertEqual(classify("run_shell", {"command": "rm -rf build"}, self.workdir).level, "confirm")
        self.assertEqual(classify("delegate", {"role": "explore"}, self.workdir).level, "allow")
        self.assertEqual(classify("delegate", {"role": "worker"}, self.workdir).level, "confirm")


class AdapterTest(unittest.TestCase):
    def test_deepseek_payload(self):
        cfg = Config(base_url="https://api.deepseek.com", model="deepseek-chat", max_tokens=999999, api_key="k")
        payload = deepseek.build_payload(cfg, [{"role": "user", "content": "hi"}], load_schemas())
        self.assertEqual(payload["max_tokens"], 8192)
        self.assertNotIn("cache_control", payload)
        self.assertEqual(payload["tool_choice"], "auto")
        self.assertEqual(deepseek.headers("k")["Authorization"], "Bearer k")

    def test_reasoner_drops_temperature(self):
        cfg = Config(model="deepseek-reasoner", max_tokens=200000, api_key="k")
        payload = deepseek.build_payload(cfg, [{"role": "user", "content": "hi"}])
        self.assertNotIn("temperature", payload)
        self.assertEqual(payload["max_tokens"], 65536)

    def test_generic_payload(self):
        cfg = Config(base_url="http://localhost:11434/v1", model="qwen", api_key="k")
        payload = openai_compat.build_payload(cfg, [{"role": "user", "content": "hi"}], load_schemas(), stream=True)
        self.assertTrue(payload["stream"])
        self.assertEqual(len(payload["tools"]), 11)


class PromptTest(unittest.TestCase):
    def test_no_placeholder_left(self):
        import inspect

        from dsh_agent_kit.runtime import loop

        names = [s["function"]["name"] for s in load_schemas()]
        text = build_system_prompt(ROOT, names)
        for token in ("{{TOOL_NAMES}}", "{{WORKDIR}}", "{{OS}}", "{{DATE}}", "{{SKILLS_INDEX}}"):
            self.assertNotIn(token, text)
        self.assertIn("code-review.md", text)
        self.assertTrue(skills_index().startswith("- "))

    def test_subagents(self):
        for role in ("explore", "plan", "worker"):
            text = load_subagent(role, ["read_file"])
            self.assertIn("read_file", text)
            self.assertNotIn("{{TOOL_NAMES}}", text)


class FakeClient:
    """两轮就收尾的假客户端：先调一次 read_file，再给结论。"""

    def __init__(self):
        self.calls = 0

    def complete(self, messages, tools=None, *, stream=False, on_text=None):
        self.calls += 1
        if self.calls == 1:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": json.dumps({"path": "x.txt"})},
                    }
                ],
            }
        return {"role": "assistant", "content": "读完了，共三行。", "tool_calls": []}


class LoopTest(unittest.TestCase):
    def test_end_to_end(self):
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        (root / "x.txt").write_text("a\nb\nc\n", encoding="utf-8")
        cfg = Config(workdir=root, auto_approve=True)
        agent = Agent(cfg, client=FakeClient(), on_text=lambda s: None)
        answer = agent.run("看看 x.txt")
        self.assertIn("三行", answer)
        self.assertIsInstance(agent.history, list)
        self.assertEqual(agent.stats["steps"], 2)
        tmp.cleanup()

    def test_budget_stops_the_loop(self):
        """预算用完必须停，并且说清停在哪，而不是继续烧。"""

        class GreedyClient:
            def __init__(self):
                self.calls = 0

            def complete(self, messages, tools=None, *, stream=False, on_text=None):
                self.calls += 1
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": f"c{self.calls}",
                            "type": "function",
                            "function": {"name": "list_dir", "arguments": "{}"},
                        }
                    ],
                    "usage": {"total_tokens": 100},
                }

        tmp = tempfile.TemporaryDirectory()
        cfg = Config(workdir=Path(tmp.name), auto_approve=True, budget_tokens=150, max_steps=50)
        client = GreedyClient()
        agent = Agent(cfg, client=client, on_text=lambda s: None)
        answer = agent.run("一直干活")
        self.assertIn("预算", answer)
        self.assertEqual(client.calls, 2, "预算 150 / 每次 100 应在第二次调用后停下")
        tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
