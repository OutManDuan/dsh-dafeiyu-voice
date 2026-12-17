#!/usr/bin/env python3
"""真实扬声器播放测试（不做麦克风唤醒回环）。

helper 通过 pyvenv.cfg 指向的 base Python（非 Low 完整性）启动，以便真实验证
Windows SAPI 离线 say；覆盖：say 合成+播放 -> speak_done、直接 PCM speak ->
speak_done、新 speak 取消旧播报、播报期间 listen 延迟到播报完成。
"""
from __future__ import annotations

import time
import unittest

from helper_harness import BASE_PYTHON, HelperProc, TimeoutWaiting, pcm_tone_base64


class RealPlaybackTests(unittest.TestCase):
    def test_real_say_and_speak_playback(self) -> None:
        helper = HelperProc([], python_exe=BASE_PYTHON, debug=True)
        self.addCleanup(helper.terminate)
        ready = helper.wait_ready(timeout=30.0)
        print(f"[playback] helper python={BASE_PYTHON}; ready output={ready.get('output_device')}")
        helper.wait_for(lambda e: e.get("type") == "status" and e.get("state") == "listening", timeout=2.0)

        # 1) say：真实 PowerShell + System.Speech 合成，再由 helper 通过扬声器播放。
        t0 = time.monotonic()
        helper.send({"type": "say", "id": "say-real", "text": "好的。", "voice": "zh-CN"})
        events: list[dict] = []
        done = helper.wait_for(
            lambda e: e.get("type") == "speak_done" and e.get("id") == "say-real",
            timeout=15.0,
            collect=events,
        )
        say_elapsed = time.monotonic() - t0
        self.assertEqual(done["id"], "say-real")
        self.assertFalse(any(e.get("type") == "error" for e in events), f"say error: {events}")
        self.assertIn("SAPI say ok", helper.stderr_all())
        self.assertGreaterEqual(say_elapsed, 0.55)
        print(f"[playback] say(real SAPI Huihui) -> speak_done: {say_elapsed:.2f}s; events={events}")
        helper.wait_for(lambda e: e.get("type") == "status" and e.get("state") == "processing", timeout=2.0)
        helper.send({"type": "listen"})
        helper.wait_for(lambda e: e.get("type") == "status" and e.get("state") == "listening", timeout=2.0)

        # 2) speak：24 kHz s16le PCM 直接播放，speak_done 应在实际时长之后到达。
        pcm = pcm_tone_base64(24000, 0.8, freq=440.0, peak=0.025)
        t1 = time.monotonic()
        helper.send({"type": "speak", "id": "speak-pcm", "pcm": pcm, "sample_rate": 24000})
        done = helper.wait_for(
            lambda e: e.get("type") == "speak_done" and e.get("id") == "speak-pcm",
            timeout=5.0,
        )
        speak_elapsed = time.monotonic() - t1
        self.assertEqual(done["id"], "speak-pcm")
        self.assertGreaterEqual(speak_elapsed, 0.70)
        self.assertLess(speak_elapsed, 3.0)
        print(f"[playback] speak 0.80s PCM -> speak_done: {speak_elapsed:.2f}s")
        helper.wait_for(lambda e: e.get("type") == "status" and e.get("state") == "processing", timeout=2.0)
        helper.send({"type": "listen"})
        helper.wait_for(lambda e: e.get("type") == "status" and e.get("state") == "listening", timeout=2.0)

        # 3) 新 speak 取消旧 speak：旧 id 不应收到 speak_done，新 id 正常完成。
        helper.send(
            {
                "type": "speak",
                "id": "cancel-me",
                "pcm": pcm_tone_base64(24000, 3.0, freq=330.0, peak=0.02),
                "sample_rate": 24000,
            }
        )
        helper.wait_for(
            lambda e: e.get("type") == "status" and e.get("state") == "speaking" and "cancel-me" in e.get("detail", ""),
            timeout=2.0,
        )
        time.sleep(0.25)
        t2 = time.monotonic()
        helper.send(
            {
                "type": "speak",
                "id": "winner",
                "pcm": pcm_tone_base64(24000, 0.3, freq=660.0, peak=0.03),
                "sample_rate": 24000,
            }
        )
        seen: list[dict] = []
        helper.wait_for(
            lambda e: e.get("type") == "speak_done" and e.get("id") == "winner",
            timeout=5.0,
            collect=seen,
        )
        winner_elapsed = time.monotonic() - t2
        self.assertFalse(
            any(e.get("type") == "speak_done" and e.get("id") == "cancel-me" for e in seen),
            f"cancelled speak unexpectedly emitted speak_done: {seen}",
        )
        # 再观察一小段时间，确认旧播放线程不会迟到地发 speak_done。
        deadline = time.monotonic() + 0.6
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                extra = helper.next_event(timeout=remaining)
            except TimeoutWaiting:
                break
            self.assertFalse(extra.get("type") == "speak_done" and extra.get("id") == "cancel-me", extra)
        self.assertIn("cancel playback generation", helper.stderr_all())
        print(f"[playback] cancel old 3.0s speak with new 0.3s speak -> winner done in {winner_elapsed:.2f}s; no stale cancel-me done")

        helper.send({"type": "listen"})
        helper.wait_for(lambda e: e.get("type") == "status" and e.get("state") == "listening", timeout=2.0)

        # 4) 播报期间收到 listen：不打断当前播放，播放完成发 speak_done 后再进入 listening。
        helper.send(
            {
                "type": "speak",
                "id": "with-pending-listen",
                "pcm": pcm_tone_base64(24000, 0.9, freq=500.0, peak=0.02),
                "sample_rate": 24000,
            }
        )
        helper.wait_for(
            lambda e: e.get("type") == "status" and e.get("state") == "speaking" and "with-pending-listen" in e.get("detail", ""),
            timeout=2.0,
        )
        time.sleep(0.1)
        helper.send({"type": "listen"})
        before_done: list[dict] = []
        helper.wait_for(
            lambda e: e.get("type") == "speak_done" and e.get("id") == "with-pending-listen",
            timeout=5.0,
            collect=before_done,
        )
        self.assertFalse(
            any(e.get("type") == "status" and e.get("state") == "listening" for e in before_done),
            "listening must wait until speak_done for the active playback",
        )
        helper.wait_for(lambda e: e.get("type") == "status" and e.get("state") == "listening", timeout=2.0)

        # 5) 播报过程中收到 shutdown：取消播报并快速优雅退出（不留下阻塞的播放线程）。
        helper.send(
            {
                "type": "speak",
                "id": "shutdown-during-playback",
                "pcm": pcm_tone_base64(24000, 4.0, freq=400.0, peak=0.02),
                "sample_rate": 24000,
            }
        )
        helper.wait_for(
            lambda e: e.get("type") == "status" and e.get("state") == "speaking" and "shutdown-during-playback" in e.get("detail", ""),
            timeout=2.0,
        )
        time.sleep(0.15)
        t_shutdown = time.monotonic()
        helper.send({"type": "shutdown"})
        code = helper.wait_exit(4.0)
        shutdown_elapsed = time.monotonic() - t_shutdown
        self.assertEqual(code, 0)
        helper.assert_stdout_pure_json()
        print(f"[playback] shutdown during 4.0s playback exited code=0 in {shutdown_elapsed:.2f}s")
        print("[playback] pure JSON stdout and graceful shutdown OK")


if __name__ == "__main__":
    unittest.main(verbosity=2)
