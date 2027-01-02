"""安全边界、流式用量与上下文裁剪的回归测试。"""

from __future__ import annotations

import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from dsh_agent_kit import Agent, Config
from dsh_agent_kit.adapters import deepseek, openai_compat
from dsh_agent_kit.runtime.messages import assistant_message, system_message, tool_result_message, trim_messages
from dsh_agent_kit.runtime.policy import classify
from dsh_agent_kit.tools import dispatch
from dsh_agent_kit.tools.handlers import ToolContext


class FakeResponse:
    def __init__(self, status=200, headers=None, chunks=(), encoding="utf-8"):
        self.status_code = status
        self.headers = headers or {}
        self.chunks = list(chunks)
        self.encoding = encoding
        self.exhausted = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_bytes(self):
        for chunk in self.chunks:
            yield chunk
        self.exhausted = True


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def stream(self, method, url):
        self.requests.append(url)
        if not self.responses:
            raise AssertionError("不应继续发出请求")
        return self.responses.pop(0)


def public_dns(host, port, *args, **kwargs):
    if host in {"127.0.0.1", "localhost"}:
        address = "127.0.0.1"
    elif host.startswith("10."):
        address = host
    else:
        address = "93.184.216.34"
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]


class PolicyRegressionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.workdir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_read_tools_require_confirmation_outside_workdir(self):
        outside = str(self.workdir.parent / "secret.txt")
        self.assertEqual(classify("read_file", {"path": "inside.txt"}, self.workdir).level, "allow")
        self.assertEqual(classify("read_file", {"path": "../secret.txt"}, self.workdir).level, "confirm")
        self.assertEqual(classify("list_dir", {"path": outside}, self.workdir).level, "confirm")
        self.assertEqual(classify("glob_files", {"pattern": "*.txt", "root": outside}, self.workdir).level, "confirm")
        self.assertEqual(classify("grep_text", {"pattern": "x", "root": "../"}, self.workdir).level, "confirm")
        self.assertEqual(classify("glob_files", {"pattern": "*.py", "root": "."}, self.workdir).level, "allow")

    def test_shell_chaining_and_redirection_require_confirmation(self):
        commands = [
            "echo ok && del /s /q important",
            "git status; echo leaked",
            "echo $(cat ../secret.txt)",
            "pytest | tee out.txt",
            "git status > out.txt",
            "cat ../secret.txt",
            "echo %USERPROFILE%",
            "pytest --basetemp=../outside",
        ]
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(classify("run_shell", {"command": command}, self.workdir).level, "confirm")
        self.assertEqual(classify("run_shell", {"command": "git status"}, self.workdir).level, "allow")
        self.assertEqual(classify("run_shell", {"command": "pytest -q"}, self.workdir).level, "allow")
        self.assertEqual(classify("run_shell", {"command": "cat inside.txt"}, self.workdir).level, "allow")
        self.assertEqual(
            classify("run_shell", {"command": "git status", "cwd": "../"}, self.workdir).level,
            "confirm",
        )


class WebFetchRegressionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ctx = ToolContext(workdir=Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_blocks_private_loopback_and_bad_schemes(self):
        with mock.patch("dsh_agent_kit.tools.handlers.socket.getaddrinfo", public_dns):
            for url in ("http://127.0.0.1/admin", "http://localhost/", "http://10.0.0.5/secret"):
                with self.subTest(url=url):
                    out = dispatch("web_fetch", {"url": url}, self.ctx)
                    self.assertIn("非公网", out)
            self.assertIn("http/https", dispatch("web_fetch", {"url": "file:///C:/Windows/win.ini"}, self.ctx))
            self.assertIn("用户名或密码", dispatch("web_fetch", {"url": "http://user:pass@public.test/"}, self.ctx))

    def test_redirect_to_private_address_is_blocked(self):
        client = FakeClient(
            [FakeResponse(302, {"location": "http://127.0.0.1/secret"})]
        )
        with mock.patch("dsh_agent_kit.tools.handlers.socket.getaddrinfo", public_dns), mock.patch.object(
            httpx, "Client", return_value=client
        ):
            out = dispatch("web_fetch", {"url": "http://public.test/start"}, self.ctx)
        self.assertIn("非公网", out)
        self.assertEqual(client.requests, ["http://public.test/start"])

    def test_oversized_response_is_not_fully_downloaded(self):
        response = FakeResponse(chunks=[b"a" * 10_000])
        client = FakeClient([response])
        with mock.patch("dsh_agent_kit.tools.handlers.socket.getaddrinfo", public_dns), mock.patch.object(
            httpx, "Client", return_value=client
        ):
            out = dispatch("web_fetch", {"url": "http://public.test/big", "max_chars": 1000}, self.ctx)
        self.assertIn("已截断", out)
        self.assertLess(len(out), 1100)
        self.assertFalse(response.exhausted)


class StreamUsageRegressionTest(unittest.TestCase):
    def test_stream_payload_requests_usage(self):
        cfg = Config(model="deepseek-chat", api_key="k", stream_usage=True)
        generic = openai_compat.build_payload(cfg, [{"role": "user", "content": "hi"}], stream=True)
        native = deepseek.build_payload(cfg, [{"role": "user", "content": "hi"}], stream=True)
        self.assertEqual(generic["stream_options"], {"include_usage": True})
        self.assertEqual(native["stream_options"], {"include_usage": True})

        cfg.stream_usage = False
        self.assertNotIn(
            "stream_options",
            openai_compat.build_payload(cfg, [{"role": "user", "content": "hi"}], stream=True),
        )

    def test_accumulator_captures_usage_from_empty_choices_chunk(self):
        acc = openai_compat.StreamAccumulator()
        piece = acc.feed({"choices": [{"delta": {"content": "你好"}}]})
        self.assertEqual(piece, "你好")
        acc.feed(
            {
                "choices": [],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }
        )
        self.assertEqual(acc.message()["usage"]["total_tokens"], 15)
        self.assertEqual(acc.message()["content"], "你好")

    def test_budget_still_stops_when_endpoint_omits_usage(self):
        class NoUsageClient:
            def __init__(self):
                self.calls = 0

            def complete(self, messages, tools=None, *, stream=False, on_text=None):
                self.calls += 1
                return {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": f"c{self.calls}",
                            "type": "function",
                            "function": {"name": "list_dir", "arguments": "{}"},
                        }
                    ],
                }

        tmp = tempfile.TemporaryDirectory()
        cfg = Config(workdir=Path(tmp.name), auto_approve=True, budget_tokens=1, max_steps=10, stream=True)
        client = NoUsageClient()
        agent = Agent(cfg, client=client, on_text=lambda _s: None)
        answer = agent.run("继续")
        self.assertIn("预算", answer)
        self.assertEqual(client.calls, 1)
        tmp.cleanup()


class RuntimeRegressionTest(unittest.TestCase):
    def test_triage_and_failure_limit(self):
        from dsh_agent_kit.runtime.loop import task_triage

        tasks = [task_triage(text) for text in ('生产环境', '重构', '新增', '修复', '解释')]
        self.assertEqual(''.join(t['level'] for t in tasks), 'SABCD')
        self.assertFalse(any(t['subagent'] for t in tasks))
        client = mock.Mock()
        client.complete.side_effect = [
            {'tool_calls': [{'id': str(i), 'function': {'name': 'list_dir', 'arguments': '{}'}}]}
            for i in range(3)
        ]
        agent = Agent(Config(project_memory='x' * 2001), client=client, on_text=lambda _: None)
        with mock.patch('dsh_agent_kit.runtime.loop.dispatch', return_value='错误：目录不存在'):
            answer = agent.run('查询')
        self.assertIn('连续失败三次', answer)
        sent = client.complete.call_args.args[0]
        self.assertIn('换方案', sent[-1]['content'])
        self.assertTrue(sent[0]['content'].endswith('：' + 'x' * 2000))

    def test_threshold_preserves_order_and_original_tool_output(self):
        call = {'id': 'x', 'function': {'name': 'list_dir', 'arguments': '{}'}}
        msgs = [system_message('s'), assistant_message('before'), assistant_message('', [call]),
                tool_result_message('x', 'a' * 1200), assistant_message('last')]
        self.assertEqual(trim_messages(msgs, 500), msgs)
        result = trim_messages(msgs, 500, keep_last=1, threshold=0.5)
        self.assertEqual(result[:3], msgs[:3])
        self.assertIn('缩略', result[3]['content'])
        self.assertEqual(result[-1], msgs[-1])
        self.assertEqual(len(msgs[3]['content']), 1200)

    def test_trim_triggers_at_eighty_percent_and_reclaims_to_target(self):
        from dsh_agent_kit.runtime.messages import estimate_messages_tokens

        call = {'id': 'x', 'function': {'name': 'list_dir', 'arguments': '{}'}}
        msgs = [system_message('s'), assistant_message('before'), assistant_message('', [call]),
                tool_result_message('x', 'a' * 4000), assistant_message('last')]
        self.assertIs(trim_messages(msgs, 1400, threshold=0.8, target=0.6), msgs)
        result = trim_messages(msgs, 1000, threshold=0.8, target=0.6)
        self.assertIsNot(result, msgs)
        self.assertLess(estimate_messages_tokens(result), 800)
        self.assertIn('缩略', result[3]['content'])

    def test_agent_compacts_messages_mid_turn(self):
        from dsh_agent_kit.runtime.messages import estimate_messages_tokens

        class MidTurnClient:
            def __init__(self):
                self.sent = []

            def complete(self, messages, tools=None, *, stream=False, on_text=None):
                self.sent.append(json.loads(json.dumps(messages)))
                if len(self.sent) == 1:
                    return {'tool_calls': [{'id': 'c1', 'type': 'function',
                                            'function': {'name': 'list_dir', 'arguments': '{}'}}]}
                return {'content': 'done'}

        client = MidTurnClient()
        agent = Agent(Config(context_threshold=0.8, context_target=0.6), client=client,
                      context_budget=400, on_text=lambda _s: None)
        agent._system_prompt = lambda _names: 'sys'
        with mock.patch('dsh_agent_kit.runtime.loop.dispatch', return_value='x' * 4000):
            answer = agent.run('go')
        self.assertEqual(answer, 'done')
        self.assertEqual(len(client.sent), 2)
        self.assertIn('缩略', client.sent[1][-1]['content'])
        self.assertLess(estimate_messages_tokens(client.sent[1]), 320)
        self.assertNotIn('x' * 4000, json.dumps(agent.history, ensure_ascii=False))


class TrimRegressionTest(unittest.TestCase):
    def test_tool_call_and_all_results_are_kept_together(self):
        calls = [
            {"id": f"c{i}", "type": "function", "function": {"name": "list_dir", "arguments": "{}"}}
            for i in range(6)
        ]
        msgs = [system_message("sys"), assistant_message("", calls)]
        msgs.extend(tool_result_message(f"c{i}", "x" * 100) for i in range(6))
        trimmed = trim_messages(msgs, budget=1, keep_last=6)
        self.assertEqual(trimmed[0], msgs[0])
        self.assertEqual(trimmed[1]["role"], "assistant")
        self.assertEqual([m["tool_call_id"] for m in trimmed[2:]], [f"c{i}" for i in range(6)])

    def test_old_tool_group_is_dropped_whole(self):
        old_calls = [{"id": "old", "type": "function", "function": {"name": "list_dir", "arguments": "{}"}}]
        new_calls = [
            {"id": f"new{i}", "type": "function", "function": {"name": "list_dir", "arguments": "{}"}}
            for i in range(6)
        ]
        msgs = [
            system_message("sys"),
            assistant_message("", old_calls),
            tool_result_message("old", "old result " + "x" * 400),
            assistant_message("", new_calls),
            *[tool_result_message(f"new{i}", "y" * 50) for i in range(6)],
        ]
        trimmed = trim_messages(msgs, budget=1, keep_last=6)
        self.assertEqual(trimmed[0]["role"], "system")
        self.assertNotIn("old", [m.get("tool_call_id") for m in trimmed])
        self.assertNotIn("old", [call["id"] for m in trimmed for call in m.get("tool_calls", [])])
        self.assertEqual([m.get("tool_call_id") for m in trimmed[2:]], [f"new{i}" for i in range(6)])

    def test_orphan_tool_messages_are_not_returned_when_trimming(self):
        msgs = [system_message("sys"), tool_result_message("ghost", "orphan"), assistant_message("final")]
        trimmed = trim_messages(msgs, budget=1, keep_last=1)
        self.assertEqual([m["role"] for m in trimmed], ["system", "assistant"])


if __name__ == "__main__":
    unittest.main()
