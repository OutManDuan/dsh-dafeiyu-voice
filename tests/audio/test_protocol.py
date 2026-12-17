#!/usr/bin/env python3
"""NDJSON 协议测试：--no-playback，不依赖扬声器/麦克风回环。"""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import time
import unittest

from helper_harness import HelperProc, pcm_tone_base64


class ProtocolTests(unittest.TestCase):
    def _start_ready(self) -> tuple[HelperProc, float]:
        helper = HelperProc(["--no-playback"])
        self.addCleanup(helper.terminate)
        t0 = time.monotonic()
        ready = helper.wait_ready(timeout=20.0)
        elapsed = time.monotonic() - t0
        self.assertEqual(ready.get("type"), "ready")
        self.assertEqual(ready.get("wake"), "大肥鱼")
        self.assertIsInstance(ready.get("input_device"), str)
        self.assertTrue(ready["input_device"])
        self.assertIsInstance(ready.get("output_device"), str)
        self.assertTrue(ready["output_device"])
        # ready 之后应紧跟 status listening（中间可能有其他事件则容忍）
        status = helper.wait_for(
            lambda e: e.get("type") == "status" and e.get("state") == "listening",
            timeout=2.0,
        )
        self.assertEqual(status.get("state"), "listening")
        return helper, elapsed

    def test_startup_ready_and_graceful_shutdown(self) -> None:
        helper, elapsed = self._start_ready()
        print(f"[protocol] startup to ready: {elapsed:.2f}s; ready={helper.events[0]}")
        helper.send({"type": "shutdown"})
        code = helper.wait_exit(5.0)
        self.assertEqual(code, 0)
        helper.assert_stdout_pure_json()
        self.assertNotIn("Traceback", helper.stderr_all())

    def test_speak_say_validation_mute_listen_and_purity(self) -> None:
        helper, _ = self._start_ready()

        # 无效 JSON / 未知指令 / 非对象 JSON 都只产生非致命 error，不污染 stdout
        helper.send_raw(b"this is not json\n")
        err = helper.wait_for(lambda e: e.get("type") == "error", timeout=2.0)
        self.assertTrue(err.get("message", "").startswith("invalid_json"))
        self.assertFalse(err.get("fatal"))
        helper.send_raw(b"[1,2,3]\n")
        err = helper.wait_for(lambda e: e.get("type") == "error", timeout=2.0)
        self.assertTrue(err.get("message", "").startswith("invalid_command"))
        helper.send({"type": "definitely_unknown"})
        err = helper.wait_for(lambda e: e.get("type") == "error", timeout=2.0)
        self.assertTrue(err.get("message", "").startswith("unknown_command"))

        # speak：PNG 风格 id + 24k PCM，--no-playback 下仍发 speaking/status 与 speak_done
        pcm = pcm_tone_base64(24000, 0.25)
        t0 = time.monotonic()
        helper.send({"type": "speak", "id": "speak-1", "pcm": pcm, "sample_rate": 24000})
        speaking = helper.wait_for(
            lambda e: e.get("type") == "status" and e.get("state") == "speaking",
            timeout=2.0,
        )
        self.assertIn("speak-1", speaking.get("detail", ""))
        done = helper.wait_for(
            lambda e: e.get("type") == "speak_done" and e.get("id") == "speak-1",
            timeout=2.0,
        )
        self.assertEqual(done, {"type": "speak_done", "id": "speak-1"})
        print(f"[protocol] no-playback speak -> done: {(time.monotonic() - t0) * 1000:.0f} ms")

        # 播放完成后、未收到 listen 前保持 processing
        helper.wait_for(
            lambda e: e.get("type") == "status" and e.get("state") == "processing",
            timeout=2.0,
        )
        helper.send({"type": "listen"})
        helper.wait_for(
            lambda e: e.get("type") == "status" and e.get("state") == "listening",
            timeout=2.0,
        )

        # say：--no-playback 跳过 SAPI 合成，但仍发出 speak_done
        helper.send({"type": "say", "id": "say-1", "text": "你好，大肥鱼。", "voice": "zh-CN"})
        done = helper.wait_for(
            lambda e: e.get("type") == "speak_done" and e.get("id") == "say-1",
            timeout=2.0,
        )
        self.assertEqual(done.get("id"), "say-1")

        # 新 speak 替换旧 speak 的活跃 id，只允许最新 id 的 done 生效（no-playback 下快速连发）
        helper.send({"type": "speak", "id": "old-a", "pcm": pcm_tone_base64(24000, 1.0), "sample_rate": 24000})
        helper.send({"type": "speak", "id": "new-b", "pcm": pcm, "sample_rate": 24000})
        seen: list[dict] = []
        helper.wait_for(
            lambda e: e.get("type") == "speak_done" and e.get("id") == "new-b",
            timeout=2.0,
            collect=seen,
        )
        done_ids = [e.get("id") for e in seen if e.get("type") == "speak_done"]
        self.assertIn("new-b", done_ids)
        # 不能有 stale old-a 在 new-b 之后才到达
        idx_new = next(i for i, e in enumerate(seen) if e.get("id") == "new-b")
        self.assertFalse(any(e.get("id") == "old-a" for e in seen[idx_new + 1 :]))

        # 非法 speak：error + 对应 speak_done，避免插件挂起；后续仍可处理命令
        helper.send({"type": "speak", "id": "bad-b64", "pcm": "!!!not-base64!!!", "sample_rate": 24000})
        bad_seen: list[dict] = []
        helper.wait_for(
            lambda e: e.get("type") == "speak_done" and e.get("id") == "bad-b64",
            timeout=2.0,
            collect=bad_seen,
        )
        self.assertTrue(any(e.get("type") == "error" and not e.get("fatal") for e in bad_seen))
        helper.send({"type": "speak", "id": "bad-odd", "pcm": "AAA=", "sample_rate": 24000})
        helper.wait_for(
            lambda e: e.get("type") == "speak_done" and e.get("id") == "bad-odd",
            timeout=2.0,
        )
        helper.send({"type": "speak", "id": "bad-rate", "pcm": "AAAA", "sample_rate": 5})
        helper.wait_for(
            lambda e: e.get("type") == "speak_done" and e.get("id") == "bad-rate",
            timeout=2.0,
        )

        # mute -> muted；listen -> listening
        helper.send({"type": "mute", "reason": "unit-test"})
        muted = helper.wait_for(
            lambda e: e.get("type") == "status" and e.get("state") == "muted",
            timeout=2.0,
        )
        self.assertEqual(muted.get("detail"), "unit-test")
        helper.send({"type": "listen"})
        helper.wait_for(
            lambda e: e.get("type") == "status" and e.get("state") == "listening",
            timeout=2.0,
        )
        helper.send({"type": "speak", "id": "after-errors", "pcm": "", "sample_rate": 24000})
        helper.wait_for(
            lambda e: e.get("type") == "speak_done" and e.get("id") == "after-errors",
            timeout=2.0,
        )

        helper.send({"type": "shutdown"})
        self.assertEqual(helper.wait_exit(5.0), 0)
        helper.assert_stdout_pure_json()
        print(f"[protocol] pure JSON stdout lines={len(helper.raw_stdout_lines)} events={len(helper.events)}")

    def test_missing_models_fatal_error_only_json(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dafeiyu_missing_models_") as tmp:
            helper = HelperProc(["--models-dir", tmp, "--no-playback"])
            self.addCleanup(helper.terminate)
            first = helper.next_event(timeout=15.0)
            self.assertEqual(first.get("type"), "error")
            self.assertTrue(first.get("fatal"))
            code = helper.wait_exit(5.0)
            self.assertEqual(code, 1)
            helper.assert_stdout_pure_json()
            print(f"[protocol] missing-models fatal: exit={code}, error={first.get('message')}")

    def test_listen_modes_session_and_wake(self) -> None:
        helper, _ = self._start_ready()
        helper.send({"type": "listen", "mode": "session"})
        entered = helper.wait_for(
            lambda e: e.get("type") == "status" and e.get("state") == "session",
            timeout=2.0,
        )
        self.assertEqual(entered.get("detail"), "listen_session")
        # Invalid mode is a non-fatal error and falls back to passive wake listening.
        helper.send({"type": "listen", "mode": "bogus"})
        seen: list[dict] = []
        helper.wait_for(
            lambda e: e.get("type") == "status" and e.get("state") == "listening" and e.get("detail") == "listen",
            timeout=2.0,
            collect=seen,
        )
        self.assertTrue(any(e.get("type") == "error" and "invalid mode" in e.get("message", "") and not e.get("fatal") for e in seen))
        helper.send({"type": "shutdown"})
        self.assertEqual(helper.wait_exit(5.0), 0)
        helper.assert_stdout_pure_json()

    def test_stdin_eof_exits_without_lingering(self) -> None:
        helper = HelperProc(["--no-playback"])
        self.addCleanup(helper.terminate)
        helper.wait_ready(20.0)
        helper.close_stdin()
        code = helper.wait_exit(5.0)
        self.assertEqual(code, 0)
        helper.assert_stdout_pure_json()

    def test_custom_keyword_and_device_cli_args(self) -> None:
        helper = HelperProc(
            ["--no-playback", "--keyword", "小爱同学", "--input-device", "1", "--output-device", "5"],
            debug=False,
        )
        self.addCleanup(helper.terminate)
        ready = helper.wait_ready(25.0)
        self.assertEqual(ready.get("wake"), "小爱同学")
        self.assertIn("index 1", ready.get("input_device", ""))
        self.assertIn("index 5", ready.get("output_device", ""))
        helper.wait_for(lambda e: e.get("type") == "status" and e.get("state") == "listening", timeout=2.0)
        helper.send({"type": "shutdown"})
        self.assertEqual(helper.wait_exit(5.0), 0)
        helper.assert_stdout_pure_json()
        print(f"[protocol] custom keyword + numeric device args ready: {ready}")

    def test_invalid_keyword_returns_fatal_json(self) -> None:
        helper = HelperProc(["--no-playback", "--keyword", "大肥鱼abc"], debug=False)
        self.addCleanup(helper.terminate)
        first = helper.next_event(timeout=15.0)
        self.assertEqual(first.get("type"), "error")
        self.assertTrue(first.get("fatal"))
        self.assertEqual(helper.wait_exit(5.0), 1)
        helper.assert_stdout_pure_json()
        print(f"[protocol] invalid keyword fatal: {first.get('message')}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
