#!/usr/bin/env python3
"""audio_core 纯函数离线单测：不打开麦克风/扬声器、不加载 sherpa 模型。"""
from __future__ import annotations

import math
from pathlib import Path
import sys
import unittest

import numpy as np

HERE = Path(__file__).resolve().parent
HELPER = HERE.parents[1] / "helper"
sys.path.insert(0, str(HELPER))
import audio_core as core  # noqa: E402


class WakeWordTests(unittest.TestCase):
    def test_keyword_line_matches_model_tokens(self) -> None:
        self.assertEqual(core.build_keyword_line("大肥鱼"), "d à f éi y ú @大肥鱼")
        self.assertEqual(
            core.build_keyword_line("小爱同学"),
            "x iǎo ài t óng x ué @小爱同学",
        )
        self.assertEqual(core.wake_syllables("大肥鱼"), ["da", "fei", "yu"])

    def test_homophones_near_beginning(self) -> None:
        for raw in [
            "大肥鱼，今天天气怎么样？",
            "大飞鱼今天天气怎么样？",
            "达菲鱼帮我查一下",
            "嗯，大肥鱼，今天天气怎么样？",
            "请问大飞鱼，现在几点？",
        ]:
            with self.subTest(raw=raw):
                match = core.find_wake(raw, "大肥鱼")
                self.assertIsNotNone(match)

        match = core.find_wake("嗯，大飞鱼，今天天气怎么样？", "大肥鱼")
        self.assertIsNotNone(match)
        assert match is not None
        self.assertEqual(match.leading_units, 1)
        self.assertEqual(match.wake_end, 5)

    def test_rejects_sentence_final_or_too_late(self) -> None:
        for raw in [
            "今天天气怎么样大肥鱼",
            "请问一下大肥鱼今天天气怎么样",
            "我不认识大肥鱼",
            "大肥肉今天天气怎么样",
            "大肥鱼今天天气怎么样大肥鱼",
        ]:
            with self.subTest(raw=raw):
                if raw == "大肥鱼今天天气怎么样大肥鱼":
                    # 第一次出现在开头，应命中的是开头那一次
                    match = core.find_wake(raw, "大肥鱼")
                    self.assertIsNotNone(match)
                    assert match is not None
                    self.assertEqual(match.wake_start, 0)
                else:
                    self.assertIsNone(core.find_wake(raw, "大肥鱼"))

    def test_split_one_shot(self) -> None:
        self.assertEqual(
            core.split_one_shot("大肥鱼，今天天气怎么样？", "大肥鱼")[1],
            "今天天气怎么样？",
        )
        self.assertEqual(
            core.split_one_shot("大飞鱼 帮我查一下。", "大肥鱼")[1],
            "帮我查一下。",
        )
        self.assertEqual(core.split_one_shot("达菲鱼，。！ ", "大肥鱼")[1], "")
        self.assertEqual(core.split_one_shot("大肥鱼", "大肥鱼")[1], "")
        match, question = core.split_one_shot("今天天气怎么样大肥鱼", "大肥鱼")
        self.assertIsNone(match)
        self.assertEqual(question, "")

    def test_clean_query_text(self) -> None:
        cases = {
            "，今天天气怎么样？": "今天天气怎么样？",
            "  ， 帮我查一下， 谢谢！ ": "帮我查一下，谢谢！",
            "“今天天气怎么样？”": "今天天气怎么样？",
            "你好！！": "你好！",
            "今天天气怎么样？！": "今天天气怎么样？",
            "你好。。。": "你好。",
            "，。！？": "",
            "  ": "",
            "（今天天气怎么样？）": "今天天气怎么样？",
            "“”": "",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(core.clean_query_text(raw), expected)
        self.assertTrue(core.has_meaningful_text("今天天气怎么样？"))
        self.assertFalse(core.has_meaningful_text("，。！ "))

    def test_custom_wake_word(self) -> None:
        match = core.find_wake("你好，小爱同学，放首歌", "小爱同学")
        self.assertIsNotNone(match)
        self.assertEqual(
            core.split_one_shot("你好，小爱同学，放首歌", "小爱同学")[1], "放首歌"
        )

    def test_parse_utterance_requires_explicit_over(self) -> None:
        parsed = core.parse_utterance("大肥鱼今天天气怎么样？over.", "大肥鱼")
        self.assertTrue(parsed.had_over)
        self.assertIsNotNone(parsed.wake_match)
        self.assertEqual(parsed.content, "今天天气怎么样？")
        self.assertFalse(parsed.sleep)

        parsed = core.parse_utterance("大肥鱼请帮我查一下明天北京的天气over。", "大肥鱼")
        self.assertTrue(parsed.had_over)
        self.assertEqual(parsed.content, "请帮我查一下明天北京的天气")

        parsed = core.parse_utterance("帮我讲个笑话over。", "大肥鱼")
        self.assertTrue(parsed.had_over)
        self.assertIsNone(parsed.wake_match)
        self.assertEqual(parsed.content, "帮我讲个笑话")

        for raw in ("大肥鱼，今天天气怎么样？", "大肥鱼，帮我讲个故事。", "大肥鱼"):
            with self.subTest(raw=raw):
                self.assertFalse(core.parse_utterance(raw, "大肥鱼").had_over)

        # ASCII words ending in "over" are not terminators; "OVER" is case-insensitive.
        self.assertFalse(core.parse_utterance("discover.", "大肥鱼").had_over)
        self.assertFalse(core.parse_utterance("moreover.", "大肥鱼").had_over)
        parsed = core.parse_utterance("明天见，OVER！", "大肥鱼")
        self.assertTrue(parsed.had_over)
        self.assertEqual(parsed.content, "明天见")

    def test_parse_utterance_wake_over_and_sleep(self) -> None:
        parsed = core.parse_utterance("大肥鱼over。", "大肥鱼")
        self.assertIsNotNone(parsed.wake_match)
        self.assertTrue(parsed.had_over)
        self.assertEqual(parsed.content, "")

        for raw in ("退下吧。", "退下吧，over。", "大肥鱼退下吧。", "大肥鱼，退下吧，over。", "你先退下吧"):
            with self.subTest(raw=raw):
                parsed = core.parse_utterance(raw, "大肥鱼")
                self.assertTrue(parsed.sleep)
                if "大肥鱼" in raw:
                    self.assertIsNotNone(parsed.wake_match)

        for raw in ("他让我退下吧。", "不要退下吧。", "退下吧然后呢？"):
            with self.subTest(raw=raw):
                self.assertFalse(core.parse_utterance(raw, "大肥鱼").sleep)

    def test_dismiss_keyword_monitor_phrase_and_tokens(self) -> None:
        # The always-armed interrupt monitor fires when “退下吧” appears anywhere.
        for raw in ("退下吧。", "大肥鱼，退下吧", "你先退下吧，别说了", "退下 吧！"):
            with self.subTest(raw=raw):
                self.assertTrue(core.contains_dismiss_phrase(raw))
        for raw in ("退下", "先不要退下", "over。", ""):
            with self.subTest(raw=raw):
                self.assertFalse(core.contains_dismiss_phrase(raw))
        line = core.build_keyword_line(core.DISMISS_KEYWORD)
        self.assertEqual(line, "t uì x ià b a @退下吧")


class AudioMathTests(unittest.TestCase):
    def test_resample_lengths(self) -> None:
        x = np.sin(2 * np.pi * 440 * np.arange(4410) / 44100).astype(np.float32)
        y = core.resample_linear(x, 44100, 16000)
        self.assertEqual(y.dtype, np.float32)
        self.assertEqual(y.size, 1600)
        self.assertLess(abs(core.rms(x) - core.rms(y)), 0.01)
        self.assertEqual(core.resample_linear(x, 16000, 16000).size, 4410)
        self.assertEqual(core.resample_linear(np.array([], dtype=np.float32), 48000, 16000).size, 0)

    def test_frame_rms(self) -> None:
        x = np.full(1600, 0.25, dtype=np.float32)
        frames = core.frame_rms(x)
        self.assertEqual(frames.size, 5)
        self.assertTrue(np.allclose(frames, 0.25, atol=1e-5))

    def test_prompt_tone(self) -> None:
        tone = core.make_prompt_tone(16000)
        self.assertEqual(tone.dtype, np.float32)
        self.assertEqual(tone.size, round(0.34 * 16000))
        self.assertAlmostEqual(float(np.max(np.abs(tone))), 0.085, delta=0.003)
        self.assertGreater(core.rms(tone), 0.015)
        self.assertLess(abs(float(tone[0])), 0.002)
        self.assertLess(abs(float(tone[-1])), 0.002)
        for make_tone in (core.make_ready_tone, core.make_ack_tone, core.make_sleep_tone):
            cue = make_tone(16000)
            self.assertEqual(cue.dtype, np.float32)
            self.assertGreater(cue.size, 1000)
            self.assertLess(float(np.max(np.abs(cue))), 0.08)
            self.assertLess(abs(float(cue[0])), 0.002)
            self.assertLess(abs(float(cue[-1])), 0.002)

    def test_s16le_roundtrip(self) -> None:
        x = np.array([-1.0, -0.5, 0.0, 0.25, 0.999], dtype=np.float32)
        raw = core.float32_to_s16le(x)
        self.assertEqual(len(raw), x.size * 2)
        back = core.s16le_to_float32(raw)
        self.assertTrue(np.allclose(x[:-1], back[:-1], atol=1e-3))
        with self.assertRaises(ValueError):
            core.s16le_to_float32(b"\x00")


if __name__ == "__main__":
    unittest.main(verbosity=2)
