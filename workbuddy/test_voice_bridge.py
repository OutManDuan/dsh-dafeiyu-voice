#!/usr/bin/env python3
"""Unit tests for the WorkBuddy voice bridge (no audio device / no network)."""
from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import voice_bridge as vb  # noqa: E402


class SummaryTests(unittest.TestCase):
    def test_first_paragraph_is_spoken(self):
        reply = "明天晴，最高 22 度。\n\n## 详细信息\n- 上午多云\n- 下午有风"
        self.assertEqual(vb.extract_spoken_summary(reply), "明天晴，最高 22 度。")

    def test_long_first_paragraph_is_limited_to_two_sentences(self):
        reply = "第一句话给出结论。第二句话补充要点，并且稍微长一些。第三句话不应该被读出来。"
        out = vb.extract_spoken_summary(reply, limit=30)
        self.assertLessEqual(len(out), 30)
        self.assertNotIn("第三句", out)
        self.assertTrue(out.startswith("第一句话"))

    def test_markdown_is_stripped(self):
        reply = "**结论**：可以，`Ctrl+D` 就行。\n\n详细说明：……"
        self.assertEqual(vb.extract_spoken_summary(reply), "结论：可以，Ctrl+D 就行。")

    def test_empty_reply_has_fallback(self):
        self.assertIn("没有返回", vb.extract_spoken_summary(""))


class OutputParsingTests(unittest.TestCase):
    def test_result_field(self):
        out = '{"type":"result","subtype":"success","result":"第一段。\\n\\n完整正文","session_id":"abc"}'
        self.assertEqual(vb.parse_cli_stdout(out), "第一段。\n\n完整正文")

    def test_nested_content_blocks(self):
        out = '{"message":{"content":[{"type":"text","text":"嵌套回复"}]}}'
        self.assertEqual(vb.parse_cli_stdout(out), "嵌套回复")

    def test_full_cli_event_list_uses_result_not_user_prompt(self):
        out = (
            '[{"type":"message","role":"user","content":[{"type":"input_text","text":"memory reminder + prompt"}]},'
            '{"type":"reasoning"},'
            '{"type":"message","role":"assistant","content":[{"type":"output_text","text":"测试成功"}]},'
            '{"type":"result","subtype":"success","is_error":false,"result":"测试成功"}]'
        )
        self.assertEqual(vb.parse_cli_stdout(out), "测试成功")

    def test_full_cli_event_list_error(self):
        out = '[{"type":"result","is_error":true,"result":"Authentication required"}]'
        with self.assertRaises(vb.BackendError):
            vb.parse_cli_stdout(out)

    def test_plain_text_fallback(self):
        self.assertEqual(vb.parse_cli_stdout(" 纯文本回复 \n"), "纯文本回复")

    def test_error_json_raises(self):
        with self.assertRaises(vb.BackendError) as ctx:
            vb.parse_cli_stdout('{"is_error":true,"result":"Authentication required"}')
        self.assertIn("Authentication", str(ctx.exception))

    def test_empty_stdout_raises(self):
        with self.assertRaises(vb.BackendError):
            vb.parse_cli_stdout("", "some stderr")


class PromptTests(unittest.TestCase):
    def test_history_and_current_question(self):
        prompt = vb.build_prompt("那明天呢？", [("今天天气？", "晴天。")])
        self.assertIn("今天天气？", prompt)
        self.assertIn("晴天。", prompt)
        self.assertTrue(prompt.rstrip().endswith("那明天呢？"))

    def test_command_disables_tools_by_default(self):
        backend = vb.WorkBuddyCLI(node=Path("node.exe"), cli=Path("cli.mjs"), cwd=Path("."))
        cmd = backend.command("你好")
        self.assertIn("-p", cmd)
        self.assertIn("--output-format", cmd)
        self.assertEqual(cmd[-2:], ["--tools", ""])
        self.assertIn("--no-session-persistence", cmd)
        self.assertEqual(cmd[cmd.index("--append-system-prompt") + 1], vb.VOICE_GUIDANCE)

    def test_mock_backend_can_be_cancelled(self):
        backend = vb.WorkBuddyCLI(node=Path("node.exe"), cli=Path("cli.mjs"), cwd=Path("."), mock=True, mock_delay=5.0)
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(vb.Cancelled):
            backend.ask("你好", [], cancel)

    def test_full_cli_executable_runs_without_node_prefix(self):
        backend = vb.WorkBuddyCLI(node=Path("node.exe"), cli=Path("codebuddy.exe"), cwd=Path("."))
        cmd = backend.command("你好")
        self.assertEqual(cmd[0], "codebuddy.exe")
        self.assertNotIn("node.exe", cmd)


class DiscoveryTests(unittest.TestCase):
    def test_discover_paths_on_this_machine(self):
        node = vb.discover_node()
        cli = vb.discover_workbuddy_cli()
        self.assertIsNotNone(node)
        self.assertTrue(node.exists())
        self.assertIsNotNone(cli)
        self.assertTrue(cli.exists())
        self.assertTrue(Path(vb.discover_base_python()).exists())

    def test_default_wake_word_is_xiaofeiyu(self):
        args = vb.build_parser().parse_args([])
        self.assertEqual(args.keyword, "小肥鱼")


if __name__ == "__main__":
    unittest.main()
