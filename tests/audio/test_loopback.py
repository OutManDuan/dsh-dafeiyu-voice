#!/usr/bin/env python3
"""真实扬声器 -> 麦克风回环测试（NDJSON 子进程，真实 KWS/SenseVoice/播放）。

协议重点：唤醒“大肥鱼”后进入持续对话；用户说“over/OVER”才提交本轮问题；
说“退下吧”结束整次对话，只保留“大肥鱼”唤醒待命。默认 30 秒无新指令也会自动退下。

本机建议用 base Python（Medium 完整性）运行，这样 helper 的 SAPI `say` 才可用：
  C:\\Python313\\python.exe -X utf8 tests\\audio\\test_loopback.py
"""
from __future__ import annotations

import base64
from pathlib import Path
import sys
import time
import unittest

from helper_harness import BASE_PYTHON, HERE, HelperProc, PYTHON, TimeoutWaiting, pcm_tone_base64

# 用 base Python 跑本测试时，补上 venv 依赖（与 helper 的自举逻辑一致）。
sys.path.insert(0, str(HERE.parents[1] / "helper"))
import voice_helper as _vh  # noqa: E402

_vh._ensure_venv_site_packages()
import numpy as np  # noqa: E402
import sounddevice as sd  # noqa: E402
import audio_core as core  # noqa: E402

FIXTURES = HERE / "fixtures"


def _play_wav(samples: np.ndarray, sample_rate: int, device: int | None = None) -> None:
    pcm = core.float32_to_s16le(samples)
    block = max(256, int(sample_rate * 0.05))
    with sd.RawOutputStream(
        device=device,
        channels=1,
        samplerate=int(sample_rate),
        dtype="int16",
        blocksize=block,
    ) as stream:
        stream.write(pcm)


def _load_fixture(name: str) -> tuple[np.ndarray, int]:
    return core.load_wav_pcm16(FIXTURES / name)


def _text_without_over(text: str) -> str:
    without, found = core.strip_over_terminator(text)
    return without.strip() if found else text.strip()


class LoopbackTests(unittest.TestCase):
    def _wait_status(
        self,
        helper: HelperProc,
        state: str,
        *,
        detail: str | None = None,
        timeout: float = 3.0,
        collect: list[dict] | None = None,
    ) -> None:
        helper.wait_for(
            lambda e: e.get("type") == "status"
            and e.get("state") == state
            and (detail is None or e.get("detail") == detail),
            timeout=timeout,
            collect=collect,
        )

    def _collect_for(self, helper: HelperProc, seconds: float) -> list[dict]:
        events: list[dict] = []
        deadline = time.monotonic() + seconds
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return events
            try:
                events.append(helper.next_event(timeout=remaining))
            except TimeoutWaiting:
                return events

    def _idle_should_be_quiet(
        self, helper: HelperProc, seconds: float, context: str, forbidden: tuple[str, ...] = ("wake", "query")
    ) -> list[dict]:
        events = self._collect_for(helper, seconds)
        for event in events:
            self.assertNotIn(
                event.get("type"),
                forbidden,
                f"unexpected self-trigger after {context}: {event}; recent stderr:\n{helper.stderr_tail()}",
            )
        return events

    def _print_diagnostics(self, helper: HelperProc) -> None:
        for line in helper.stderr_all().splitlines():
            if any(
                key in line
                for key in (
                    "noise calibration",
                    "KWS hit",
                    "awake collected",
                    "ASR[",
                    "playback wrote",
                    "SAPI say ok",
                    "session checkpoint",
                    "session -> sleep",
                    "state -> session",
                    "no trailing over",
                    "query emitted",
                    "pure wake validated",
                    "input stream started",
                )
            ):
                print("  " + line)

    def test_one_shot_over_speak_listen_loopback(self) -> None:
        helper = HelperProc([], python_exe=BASE_PYTHON, debug=True)
        self.addCleanup(helper.terminate)
        ready = helper.wait_ready(timeout=30.0)
        self._wait_status(helper, "listening", timeout=2.0)
        print(f"[loopback-A] ready input={ready.get('input_device')} output={ready.get('output_device')}")

        audio, sr = _load_fixture("wake_weather_over.wav")
        self.assertEqual(sr, 22050)
        playback_started = time.monotonic()
        _play_wav(audio, sr)
        playback_ended = time.monotonic()
        events: list[dict] = []
        query = helper.wait_for(
            lambda e: e.get("type") == "query",
            timeout=14.0,
            collect=events,
        )
        query_at = time.monotonic()
        self.assertEqual(query.get("mode"), "one_shot")
        self.assertTrue(query.get("text", "").startswith("今天天气"), query)
        self.assertIn("over", query.get("raw", "").lower())
        self.assertTrue(
            any(e.get("type") == "wake" and e.get("mode") == "one_shot" for e in events), events
        )
        print(
            f"[loopback-A] one_shot query in {query_at - playback_started:.2f}s from playback start "
            f"({query_at - playback_ended:.2f}s after playback end): text={query['text']!r}, raw={query['raw']!r}"
        )
        print(f"[loopback-A] events before query: {events}")

        # 插件侧收到 query 后：用 24 kHz PCM 发 speak（用回复 WAV 重采样生成）。
        reply, reply_sr = _load_fixture("reply_short.wav")
        reply_24k = core.resample_linear(reply, reply_sr, 24000).astype(np.float32)
        pcm_b64 = base64.b64encode(core.float32_to_s16le(reply_24k)).decode("ascii")
        speak_t0 = time.monotonic()
        helper.send({"type": "speak", "id": "loopback-reply", "pcm": pcm_b64, "sample_rate": 24000})
        speak_events: list[dict] = []
        done = helper.wait_for(
            lambda e: e.get("type") == "speak_done" and e.get("id") == "loopback-reply",
            timeout=15.0,
            collect=speak_events,
        )
        speak_elapsed = time.monotonic() - speak_t0
        self.assertEqual(done["id"], "loopback-reply")
        self.assertFalse(any(e.get("type") == "error" for e in speak_events), speak_events)
        self.assertGreaterEqual(speak_elapsed, len(reply_24k) / 24000 * 0.85)
        print(
            f"[loopback-A] speak reply PCM {len(reply_24k) / 24000:.2f}s -> speak_done in {speak_elapsed:.2f}s; "
            f"events={speak_events}"
        )

        # 插件回复后发 listen(mode=session)：仍处于同一轮对话，无需再次说“大肥鱼”。
        self._wait_status(helper, "processing", timeout=2.0)
        helper.send({"type": "listen", "mode": "session"})
        self._wait_status(helper, "session", detail="listen_session", timeout=2.0)
        self._idle_should_be_quiet(helper, 2.2, "speak + listen(session)")
        print("[loopback-A] 2.2s quiet after listen(session): no self-trigger")

        helper.send({"type": "shutdown"})
        self.assertEqual(helper.wait_exit(5.0), 0)
        helper.assert_stdout_pure_json()
        print(f"[loopback-A] PASS; stdout JSON lines={len(helper.raw_stdout_lines)}")
        self._print_diagnostics(helper)

    def test_session_over_dismiss_idle_loopback(self) -> None:
        helper = HelperProc(["--session-idle-timeout", "4"], python_exe=BASE_PYTHON, debug=True)
        self.addCleanup(helper.terminate)
        ready = helper.wait_ready(timeout=30.0)
        self._wait_status(helper, "listening", timeout=2.0)
        print(f"[loopback-B] ready input={ready.get('input_device')} output={ready.get('output_device')}")

        # 1) 仅说“大肥鱼” → 进入对话模式，播放提示音，等待带 over 的发言。
        wake_audio, wake_sr = _load_fixture("wake_only.wav")
        wake_started = time.monotonic()
        _play_wav(wake_audio, wake_sr)
        wake_events: list[dict] = []
        wake_event = helper.wait_for(
            lambda e: e.get("type") == "wake", timeout=8.0, collect=wake_events
        )
        wake_at = time.monotonic()
        self.assertEqual(wake_event, {"type": "wake", "mode": "session"})
        self.assertFalse(any(e.get("type") == "query" for e in wake_events))
        status_events: list[dict] = []
        self._wait_status(helper, "session", detail="waiting_for_over", timeout=5.0, collect=status_events)
        session_at = time.monotonic()
        self.assertTrue(
            any(e.get("type") == "status" and e.get("state") == "speaking" and e.get("detail") == "prompt_tone" for e in status_events),
            f"prompt tone status missing: {status_events}",
        )
        print(
            f"[loopback-B] wake(session) in {wake_at - wake_started:.2f}s; "
            f"status session after prompt in {session_at - wake_started:.2f}s; events={wake_events + status_events}"
        )

        # 2) 后续问题带 over → 才产生 query(followup)。
        time.sleep(0.30)
        follow_audio, follow_sr = _load_fixture("followup_weather_over.wav")
        follow_started = time.monotonic()
        _play_wav(follow_audio, follow_sr)
        follow_ended = time.monotonic()
        follow_events: list[dict] = []
        query = helper.wait_for(
            lambda e: e.get("type") == "query", timeout=12.0, collect=follow_events
        )
        query_at = time.monotonic()
        self.assertEqual(query.get("mode"), "followup")
        self.assertTrue(query.get("text", "").startswith("今天天气"), query)
        self.assertIn("over", query.get("raw", "").lower())
        print(
            f"[loopback-B] query followup in {query_at - follow_started:.2f}s "
            f"({query_at - follow_ended:.2f}s after playback end): text={query['text']!r}, raw={query['raw']!r}; "
            f"events={follow_events}"
        )

        # 3) 插件用真实 SAPI say 播报，再 listen(session) 继续对话。
        t0 = time.monotonic()
        helper.send({
            "type": "say", "id": "loopback-say", "text": "好的，今天晴，二十六度。", "voice": "zh-CN",
        })
        say_events: list[dict] = []
        done = helper.wait_for(
            lambda e: e.get("type") == "speak_done" and e.get("id") == "loopback-say",
            timeout=20.0,
            collect=say_events,
        )
        say_elapsed = time.monotonic() - t0
        self.assertEqual(done["id"], "loopback-say")
        self.assertFalse(any(e.get("type") == "error" for e in say_events), say_events)
        self.assertIn("SAPI say ok", helper.stderr_all())
        print(f"[loopback-B] say real SAPI -> speak_done in {say_elapsed:.2f}s; events={say_events}")

        self._wait_status(helper, "processing", timeout=2.0)
        helper.send({"type": "listen", "mode": "session"})
        self._wait_status(helper, "session", detail="listen_session", timeout=2.0)
        self._idle_should_be_quiet(helper, 1.2, "prompt tone + say + listen(session)")
        print("[loopback-B] 1.2s quiet after listen(session): no self-trigger")

        # 4) 没有 over 的发言不会提交；保留音频，等下一句“over”后再提交整段。
        no_over_audio, no_over_sr = _load_fixture("followup_weather_no_over.wav")
        _play_wav(no_over_audio, no_over_sr)
        checkpoint_events: list[dict] = []
        self._wait_status(
            helper, "session", detail="waiting_for_over", timeout=10.0, collect=checkpoint_events
        )
        self.assertFalse(any(e.get("type") == "query" for e in checkpoint_events), checkpoint_events)
        print("[loopback-B] utterance without over stayed in session and produced no query")
        over_audio, over_sr = _load_fixture("over_only.wav")
        _play_wav(over_audio, over_sr)
        combined_query = helper.wait_for(lambda e: e.get("type") == "query", timeout=12.0)
        self.assertEqual(combined_query.get("mode"), "followup")
        self.assertIn("over", combined_query.get("raw", "").lower())
        self.assertTrue(combined_query.get("text"), combined_query)
        print(
            f"[loopback-B] over-only turn submitted accumulated question: "
            f"text={combined_query['text']!r}, raw={combined_query['raw']!r}"
        )
        helper.send({"type": "listen", "mode": "session"})
        self._wait_status(helper, "session", detail="listen_session", timeout=2.0)

        # 5) “退下吧”（不需要 over）结束整次对话 → sleep + 只等唤醒词的 listening。
        sleep_audio, sleep_sr = _load_fixture("sleep_only.wav")
        _play_wav(sleep_audio, sleep_sr)
        sleep_events: list[dict] = []
        sleep_event = helper.wait_for(
            lambda e: e.get("type") == "sleep", timeout=12.0, collect=sleep_events
        )
        self.assertEqual(sleep_event, {"type": "sleep", "reason": "dismissed"})
        self.assertFalse(any(e.get("type") == "query" for e in sleep_events), sleep_events)
        self._wait_status(helper, "listening", detail="sleep", timeout=2.0)
        quiet = self._idle_should_be_quiet(helper, 1.6, "dismiss + passive standby", ("wake", "query", "sleep"))
        print(f"[loopback-B] dismiss -> sleep, status listening; quiet={quiet}")

        # 6) 再次“大肥鱼”可重新对话；短测参数 4 秒无新指令后自动退回唤醒待命。
        _play_wav(wake_audio, wake_sr)
        helper.wait_for(lambda e: e.get("type") == "wake" and e.get("mode") == "session", timeout=8.0)
        self._wait_status(helper, "session", detail="waiting_for_over", timeout=5.0)
        idle_started = time.monotonic()
        idle_events: list[dict] = []
        idle_sleep = helper.wait_for(
            lambda e: e.get("type") == "sleep", timeout=10.0, collect=idle_events
        )
        idle_elapsed = time.monotonic() - idle_started
        self.assertEqual(idle_sleep, {"type": "sleep", "reason": "idle_timeout"})
        self.assertGreaterEqual(idle_elapsed, 3.2)
        self.assertLess(idle_elapsed, 7.0)
        self._wait_status(helper, "listening", detail="sleep", timeout=2.0)
        self.assertFalse(any(e.get("type") == "query" for e in idle_events), idle_events)
        print(f"[loopback-B] idle timeout after {idle_elapsed:.2f}s -> sleep(idle_timeout) + listening")

        helper.send({"type": "shutdown"})
        self.assertEqual(helper.wait_exit(5.0), 0)
        helper.assert_stdout_pure_json()
        print(f"[loopback-B] PASS; stdout JSON lines={len(helper.raw_stdout_lines)}")
        self._print_diagnostics(helper)

    def test_empty_over_retry_and_wake_sleep_loopback(self) -> None:
        helper = HelperProc(["--session-idle-timeout", "10"], python_exe=BASE_PYTHON, debug=True)
        self.addCleanup(helper.terminate)
        helper.wait_ready(timeout=30.0)
        self._wait_status(helper, "listening", timeout=2.0)

        # “大肥鱼，over”没有内容 → 非致命错误 + 提示音，仍在对话中等待。
        audio, sr = _load_fixture("wake_only_over.wav")
        _play_wav(audio, sr)
        retry_events: list[dict] = []
        err = helper.wait_for(
            lambda e: e.get("type") == "error" and "empty_utterance" in e.get("message", ""),
            timeout=12.0,
            collect=retry_events,
        )
        self.assertFalse(err.get("fatal"))
        self.assertFalse(any(e.get("type") == "query" for e in retry_events), retry_events)
        self._wait_status(helper, "session", detail="waiting_for_over", timeout=5.0)
        print("[loopback-C] empty over -> nonfatal empty_utterance + reprompt session")

        # 重试：带 over 的正常问题成功提交。
        follow, follow_sr = _load_fixture("followup_weather_over.wav")
        _play_wav(follow, follow_sr)
        query = helper.wait_for(lambda e: e.get("type") == "query", timeout=12.0)
        self.assertEqual(query.get("mode"), "followup")
        self.assertTrue(query.get("text", "").startswith("今天天气"), query)
        helper.send({"type": "listen", "mode": "session"})
        self._wait_status(helper, "session", detail="listen_session", timeout=2.0)
        # Let the short acknowledgement cue finish before opening the test output stream.
        time.sleep(0.35)

        # 对话中说“大肥鱼，退下吧”（无 over）也直接退下，不提交给助手。
        sleep_audio, sleep_sr = _load_fixture("wake_sleep.wav")
        _play_wav(sleep_audio, sleep_sr)
        sleep_events: list[dict] = []
        sleep_event = helper.wait_for(
            lambda e: e.get("type") == "sleep", timeout=12.0, collect=sleep_events
        )
        self.assertEqual(sleep_event, {"type": "sleep", "reason": "dismissed"})
        self.assertFalse(any(e.get("type") == "query" for e in sleep_events), sleep_events)
        self._wait_status(helper, "listening", detail="sleep", timeout=2.0)
        print("[loopback-C] wake_sleep fixture -> sleep without query; back to listening")

        helper.send({"type": "shutdown"})
        self.assertEqual(helper.wait_exit(5.0), 0)
        helper.assert_stdout_pure_json()
        print(f"[loopback-C] PASS; stdout JSON lines={len(helper.raw_stdout_lines)}")
        self._print_diagnostics(helper)

    def test_dismiss_interrupts_busy_and_speaking_loopback(self) -> None:
        """“退下吧” must dismiss immediately while processing/muted and during spoken reply."""
        helper = HelperProc(["--session-idle-timeout", "20"], python_exe=BASE_PYTHON, debug=True)
        self.addCleanup(helper.terminate)
        helper.wait_ready(timeout=30.0)
        self._wait_status(helper, "listening", timeout=2.0)

        # ---- (1) while the plugin is processing / helper is muted ----
        wake_audio, wake_sr = _load_fixture("wake_only.wav")
        _play_wav(wake_audio, wake_sr)
        wake = helper.wait_for(lambda e: e.get("type") == "wake" and e.get("mode") == "session", timeout=8.0)
        self.assertEqual(wake.get("mode"), "session")
        self._wait_status(helper, "session", detail="waiting_for_over", timeout=5.0)
        helper.send({"type": "mute", "reason": "processing"})
        self._wait_status(helper, "muted", timeout=2.0)
        time.sleep(0.25)
        time.sleep(0.15)
        sleep_audio, sleep_sr = _load_fixture("sleep_only.wav")
        dismiss_started = time.monotonic()
        _play_wav(sleep_audio, sleep_sr)
        muted_events: list[dict] = []
        dismissed = helper.wait_for(
            lambda e: e.get("type") == "sleep" and e.get("reason") == "dismissed",
            timeout=6.0,
            collect=muted_events,
        )
        muted_elapsed = time.monotonic() - dismiss_started
        self.assertFalse(any(e.get("type") == "query" for e in muted_events), muted_events)
        self._wait_status(helper, "listening", detail="sleep", timeout=2.0)
        print(
            f"[loopback-D] muted/processing dismiss -> sleep(dismissed) in {muted_elapsed:.2f}s from playback start; "
            f"events={muted_events}"
        )

        # ---- (2) while a long spoken reply is actively playing ----
        time.sleep(0.35)
        _play_wav(wake_audio, wake_sr)
        helper.wait_for(lambda e: e.get("type") == "wake" and e.get("mode") == "session", timeout=8.0)
        self._wait_status(helper, "session", detail="waiting_for_over", timeout=5.0)
        time.sleep(0.3)
        # A long quiet tone keeps the helper in its speaking playback path without
        # containing any speech that could be mistaken for the dismiss keyword.
        long_tone = pcm_tone_base64(24000, 5.0, freq=330.0, peak=0.012)
        helper.send({"type": "speak", "id": "long-reply", "pcm": long_tone, "sample_rate": 24000})
        self._wait_status(helper, "speaking", timeout=2.0)
        time.sleep(0.45)
        speaking_started = time.monotonic()
        _play_wav(sleep_audio, sleep_sr)
        speaking_events: list[dict] = []
        helper.wait_for(
            lambda e: e.get("type") == "sleep" and e.get("reason") == "dismissed",
            timeout=8.0,
            collect=speaking_events,
        )
        speaking_elapsed = time.monotonic() - speaking_started
        self.assertLess(speaking_elapsed, 5.0, "dismiss should interrupt the 5s reply, not wait for it")
        self.assertFalse(
            any(e.get("type") == "speak_done" and e.get("id") == "long-reply" for e in speaking_events),
            speaking_events,
        )
        self._wait_status(helper, "listening", detail="sleep", timeout=2.0)
        print(
            f"[loopback-D] speaking dismiss -> sleep(dismissed) in {speaking_elapsed:.2f}s "
            f"(5.0s reply aborted); events={speaking_events}"
        )

        helper.send({"type": "shutdown"})
        self.assertEqual(helper.wait_exit(5.0), 0)
        helper.assert_stdout_pure_json()
        print(f"[loopback-D] PASS; stdout JSON lines={len(helper.raw_stdout_lines)}")
        self._print_diagnostics(helper)

    def test_low_integrity_listen_and_speak_pcm(self) -> None:
        """按默认 .venv\\Scripts\\python.exe 启动（本机为 Low 完整性）验证监听与 PCM 播放。

        Low 下 Windows SAPI 不可用（预期限制）：`say` 必须优雅报非致命 error + speak_done，
        不能崩溃；正常监听/唤醒/query 与 `speak` PCM 输出不受影响。
        """
        helper = HelperProc([], python_exe=PYTHON, debug=True)
        self.addCleanup(helper.terminate)
        ready = helper.wait_ready(timeout=30.0)
        self._wait_status(helper, "listening", timeout=2.0)
        print(f"[loopback-low] helper python={PYTHON}; ready output={ready.get('output_device')}")

        audio, sr = _load_fixture("wake_weather_over.wav")
        _play_wav(audio, sr)
        events: list[dict] = []
        query = helper.wait_for(lambda e: e.get("type") == "query", timeout=12.0, collect=events)
        self.assertEqual(query.get("mode"), "one_shot")
        self.assertTrue(query.get("text", "").startswith("今天天气"), query)
        print(f"[loopback-low] query={query}; events={events}")

        pcm = pcm_tone_base64(24000, 0.5, freq=440.0, peak=0.03)
        t0 = time.monotonic()
        helper.send({"type": "speak", "id": "low-speak", "pcm": pcm, "sample_rate": 24000})
        done = helper.wait_for(
            lambda e: e.get("type") == "speak_done" and e.get("id") == "low-speak",
            timeout=5.0,
        )
        elapsed = time.monotonic() - t0
        self.assertEqual(done["id"], "low-speak")
        self.assertGreaterEqual(elapsed, 0.4)
        print(f"[loopback-low] speak 0.50s PCM low-integrity -> speak_done in {elapsed:.2f}s")
        self._wait_status(helper, "processing", timeout=2.0)
        helper.send({"type": "listen", "mode": "session"})
        self._wait_status(helper, "session", detail="listen_session", timeout=2.0)
        self._idle_should_be_quiet(helper, 1.8, "low-integrity speak + listen(session)")
        print("[loopback-low] 1.8s quiet after listen(session): no self-trigger")

        # Low 下的预期限制：say 失败要可恢复（非致命 error + 仍发 speak_done），之后可回到 wake 待命。
        helper.send({"type": "say", "id": "low-say", "text": "好的。", "voice": "zh-CN"})
        say_events: list[dict] = []
        helper.wait_for(
            lambda e: e.get("type") == "speak_done" and e.get("id") == "low-say",
            timeout=10.0,
            collect=say_events,
        )
        low_error = next((e for e in say_events if e.get("type") == "error"), None)
        self.assertIsNotNone(low_error, f"expected Low-integrity SAPI error, got {say_events}")
        self.assertFalse(low_error.get("fatal"))
        print(f"[loopback-low] expected Low-integrity say failure handled gracefully: {low_error.get('message', '')[:180]}")
        self._wait_status(helper, "processing", timeout=2.0)
        helper.send({"type": "listen"})
        self._wait_status(helper, "listening", timeout=2.0)

        helper.send({"type": "shutdown"})
        self.assertEqual(helper.wait_exit(5.0), 0)
        helper.assert_stdout_pure_json()
        print(f"[loopback-low] PASS; stdout JSON lines={len(helper.raw_stdout_lines)}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
