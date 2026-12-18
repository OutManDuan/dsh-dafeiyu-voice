#!/usr/bin/env python3
"""Unit tests for the WorkBuddy voice bridge (no audio device / no network)."""
from __future__ import annotations

import sys
import threading
import unittest
import json
import os
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import voice_bridge as vb  # noqa: E402
import desktop_backend as db  # noqa: E402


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
    def test_cli_environment_drops_workbuddy_desktop_auth_overrides(self):
        keys = {
            "CODEBUDDY_AUTH_FILE_PATH": r"C:\Users\OutMan\.workbuddy\auth\workbuddy-desktop.info",
            "WORKBUDDY_CONFIG_DIR": r"C:\Users\OutMan\.workbuddy",
            "CODEBUDDY_AUTH_TOKEN": "host-token",
        }
        old = {k: os.environ.get(k) for k in keys}
        try:
            os.environ.update(keys)
            env = vb.cli_environment(Path(r"D:\dsh-workspace\dafeiyu-voice\workbuddy\cli-home"))
            self.assertNotIn("CODEBUDDY_AUTH_FILE_PATH", env)
            self.assertNotIn("WORKBUDDY_CONFIG_DIR", env)
            self.assertNotIn("CODEBUDDY_AUTH_TOKEN", env)
            self.assertTrue(env["CODEBUDDY_CONFIG_DIR"].endswith("workbuddy\\cli-home"))
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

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

    def test_default_backend_is_cli(self):
        args = vb.build_parser().parse_args([])
        self.assertEqual(args.backend, "cli")


class DesktopEventParsingTests(unittest.TestCase):
    def test_uses_latest_assistant_after_our_prompt_only(self):
        events = [
            {"type": "message", "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": "上一条旧回答"}]},
            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<user_query>请只回复：收到。</user_query>"}]},
            {"type": "message", "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": "收到。"}]},
            {"type": "acp-terminal-state", "stopReason": "end_turn"},
        ]
        st = db.analyze_desktop_events(events, "请只回复：收到。")
        self.assertTrue(st.seen_user)
        self.assertTrue(st.done)
        self.assertEqual(st.reply, "收到。")
        self.assertIsNone(st.error)

    def test_tool_intermediate_message_uses_latest_completed_assistant(self):
        events = [
            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "今天天气怎么样？"}]},
            {"type": "message", "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": "正在查天气。"}]},
            {"type": "function_call", "name": "WebSearch"},
            {"type": "message", "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": "今天多云，22 度。"}]},
            {"type": "acp-terminal-state", "stopReason": "end_turn"},
        ]
        st = db.analyze_desktop_events(events, "今天天气怎么样？")
        self.assertEqual(st.reply, "今天多云，22 度。")
        self.assertTrue(st.done)

    def test_terminal_error_is_reported(self):
        events = [
            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "你好"}]},
            {"type": "acp-terminal-state", "stopReason": "error"},
        ]
        st = db.analyze_desktop_events(events, "你好")
        self.assertTrue(st.done)
        self.assertIsNotNone(st.error)

    def test_composer_placeholder_detection(self):
        self.assertTrue(db._is_empty_composer("\ufeff\n今天帮你做些什么？@ 添加上下文，/调用技能与指令"))
        self.assertTrue(db._is_empty_composer(""))
        self.assertFalse(db._is_empty_composer("这是我还没发送的草稿"))

    def test_wait_for_reply_reads_appended_transcript(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "conversation.jsonl"
            report.write_text('{"type":"message","role":"assistant","status":"completed","content":[{"type":"output_text","text":"旧回答"}]}\n', encoding="utf-8")
            before = db.transcript_snapshot(Path(tmp))
            with report.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "message", "role": "user", "content": [{"type": "input_text", "text": "测试桌面后端"}]}, ensure_ascii=False) + "\n")
                fh.write(json.dumps({"type": "message", "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": "桌面后端回复"}]}, ensure_ascii=False) + "\n")
                fh.write(json.dumps({"type": "acp-terminal-state", "stopReason": "end_turn"}) + "\n")
            reply = db.wait_for_desktop_reply(Path(tmp), "测试桌面后端", before, 5.0, threading.Event())
            self.assertEqual(reply, "桌面后端回复")


if __name__ == "__main__":
    unittest.main()
