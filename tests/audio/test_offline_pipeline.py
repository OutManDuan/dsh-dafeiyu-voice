#!/usr/bin/env python3
"""离线流水线验证：真实 KWS 模型 + 真实 SenseVoice 模型 + 参考 WAV（不打开设备）。

模拟 helper 的 listening -> KWS hit -> pre-roll+后续音频 -> SenseVoice -> 开头唤醒词校验。
"""
from __future__ import annotations

from collections import deque
from pathlib import Path
import sys
import time
import unittest

import numpy as np
import sherpa_onnx

HERE = Path(__file__).resolve().parent
VOICE_DIR = HERE.parents[1]
HELPER = VOICE_DIR / "helper"
MODELS = VOICE_DIR / "models"
FIXTURE = HERE / "fixtures" / "sapi_wake_weather_22k.wav"
sys.path.insert(0, str(HELPER))
import audio_core as core  # noqa: E402


class OfflinePipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        kws_dir = MODELS / "kws-wenetspeech"
        encoder = next(kws_dir.glob("encoder*.onnx"))
        decoder = next(kws_dir.glob("decoder*.onnx"))
        joiner = next(kws_dir.glob("joiner*.onnx"))
        cls.kws = sherpa_onnx.KeywordSpotter(
            tokens=str(kws_dir / "tokens.txt"),
            encoder=str(encoder),
            decoder=str(decoder),
            joiner=str(joiner),
            keywords_file=str(kws_dir / "keywords.txt"),
            num_threads=2,
            keywords_score=1.0,
            keywords_threshold=0.18,
            provider="cpu",
        )
        asr_dir = MODELS / "sensevoice-int8"
        cls.recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(asr_dir / "model.int8.onnx"),
            tokens=str(asr_dir / "tokens.txt"),
            num_threads=4,
            language="zh",
            use_itn=True,
        )

    def _kws_first_hit(self, audio: np.ndarray) -> tuple[str | None, int | None]:
        stream = self.kws.create_stream()
        for i in range(0, audio.size, core.CHUNK_SAMPLES):
            chunk = np.ascontiguousarray(audio[i : i + core.CHUNK_SAMPLES], dtype=np.float32)
            if chunk.size < core.CHUNK_SAMPLES:
                break
            stream.accept_waveform(16000, chunk)
            while self.kws.is_ready(stream):
                self.kws.decode_stream(stream)
                result = self.kws.get_result(stream)
                if result:
                    return str(result), i + chunk.size
        return None, None

    def _asr(self, audio: np.ndarray) -> tuple[str, float]:
        started = time.monotonic()
        stream = self.recognizer.create_stream()
        stream.accept_waveform(16000, np.ascontiguousarray(audio, dtype=np.float32))
        self.recognizer.decode_stream(stream)
        return str(stream.result.text).strip(), time.monotonic() - started

    def test_keyword_file_is_exact_utf8_without_bom(self) -> None:
        kw_path = MODELS / "kws-wenetspeech" / "keywords.txt"
        raw = kw_path.read_bytes()
        self.assertEqual(raw, "d à f éi y ú @大肥鱼\n".encode("utf-8"))
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", raw)

    def test_wake_only_and_followup_fixtures(self) -> None:
        wake_wav, sr = core.load_wav_pcm16(HERE / "fixtures" / "wake_only.wav")
        wake_audio = core.resample_linear(wake_wav, sr, 16000)
        padded = np.concatenate([wake_audio, np.zeros(16000, dtype=np.float32)])
        hit, hit_index = self._kws_first_hit(padded)
        self.assertIsNotNone(hit, "KWS did not hit SAPI wake_only fixture")
        assert hit_index is not None
        raw, asr_elapsed = self._asr(padded)
        match, question = core.split_one_shot(raw, "大肥鱼")
        print(
            f"[offline] wake_only: KWS hit={hit!r}@{hit_index / 16000:.2f}s, "
            f"ASR raw={raw!r}, question={question!r}, decode={asr_elapsed * 1000:.0f} ms"
        )
        self.assertIsNotNone(match)
        self.assertEqual(question, "")

        follow_wav, sr2 = core.load_wav_pcm16(HERE / "fixtures" / "followup_weather.wav")
        follow_audio = core.resample_linear(follow_wav, sr2, 16000)
        raw2, asr_elapsed2 = self._asr(np.concatenate([follow_audio, np.zeros(1600, dtype=np.float32)]))
        after, match2 = core.strip_leading_wake(raw2, "大肥鱼")
        question2 = core.clean_query_text(after if match2 is not None else raw2)
        hit2, hit_index2 = self._kws_first_hit(
            np.concatenate([follow_audio, np.zeros(16000, dtype=np.float32)])
        )
        print(
            f"[offline] followup_weather: ASR raw={raw2!r}, question={question2!r}, "
            f"decode={asr_elapsed2 * 1000:.0f} ms; KWS without wake={hit2!r}@{None if hit_index2 is None else round(hit_index2 / 16000, 2)}"
        )
        self.assertEqual(question2, "今天天气怎么样？")
        # 即便无唤醒词的句子偶然触发 KWS，ASR 校验也不会通过（near-leading wake 不存在）。
        self.assertIsNone(core.find_wake(raw2, "大肥鱼"))

    def test_kws_sensevoice_reference_wav(self) -> None:
        wav, sr = core.load_wav_pcm16(FIXTURE)
        audio = core.resample_linear(wav, sr, 16000)
        self.assertEqual(sr, 22050)
        self.assertEqual(audio.dtype, np.float32)
        print(f"[offline] fixture: {FIXTURE.name}, {wav.size / sr:.2f}s @ {sr}Hz -> {audio.size / 16000:.2f}s @ 16000Hz")
        # 参考 WAV 几乎没有尾部静音；真实麦克风在播放结束后会继续送环境静音。
        # 末尾补 1.0 s 静音，模拟麦克风流继续，从而让 0.8 s 尾静音端点在离线测试里收尾。
        audio = np.concatenate([audio, np.zeros(16000, dtype=np.float32)])

        kws_dir = MODELS / "kws-wenetspeech"
        encoder = next(kws_dir.glob("encoder*.onnx"))
        decoder = next(kws_dir.glob("decoder*.onnx"))
        joiner = next(kws_dir.glob("joiner*.onnx"))
        t0 = time.monotonic()
        kws = sherpa_onnx.KeywordSpotter(
            tokens=str(kws_dir / "tokens.txt"),
            encoder=str(encoder),
            decoder=str(decoder),
            joiner=str(joiner),
            keywords_file=str(kws_dir / "keywords.txt"),
            num_threads=2,
            keywords_score=1.0,
            keywords_threshold=0.18,
            provider="cpu",
        )
        kws_load = time.monotonic() - t0
        stream = kws.create_stream()

        pre_roll = deque(maxlen=30)
        hit = None
        hit_index = None
        kws_started = time.monotonic()
        for i in range(0, audio.size, core.CHUNK_SAMPLES):
            chunk = np.ascontiguousarray(audio[i : i + core.CHUNK_SAMPLES], dtype=np.float32)
            if chunk.size < core.CHUNK_SAMPLES:
                break
            pre_roll.append(chunk)
            stream.accept_waveform(16000, chunk)
            while kws.is_ready(stream):
                kws.decode_stream(stream)
                result = kws.get_result(stream)
                if result:
                    hit = str(result)
                    hit_index = i + chunk.size
                    break
            if hit is not None:
                break
        kws_decode_elapsed = time.monotonic() - kws_started
        self.assertIsNotNone(hit, "KWS did not hit reference WAV at threshold 0.18")
        assert hit_index is not None
        print(f"[offline] KWS hit: {hit!r} at {hit_index / 16000:.2f}s; load={kws_load:.2f}s, stream_decode={kws_decode_elapsed:.3f}s")

        # 模拟 helper：停止喂 KWS，继续收集后续音频直到 0.8s 尾静音 / 0.95s 无声。
        threshold = 0.007
        pre = list(pre_roll)
        post: list[np.ndarray] = []
        speech_seen = False
        trailing = 0.0
        silence_without_speech = 0.0
        finalize_reason = None
        for i in range(hit_index, audio.size, core.CHUNK_SAMPLES):
            chunk = np.ascontiguousarray(audio[i : i + core.CHUNK_SAMPLES], dtype=np.float32)
            if chunk.size < core.CHUNK_SAMPLES:
                break
            post.append(chunk)
            for r in core.frame_rms(chunk):
                if float(r) >= threshold:
                    speech_seen = True
                    trailing = 0.0
                elif speech_seen:
                    trailing += core.FRAME_SECONDS
                else:
                    silence_without_speech += core.FRAME_SECONDS
            if speech_seen and trailing >= 0.8:
                finalize_reason = "trailing_silence"
                break
            if not speech_seen and silence_without_speech >= 0.95:
                finalize_reason = "no_speech_after_hit"
                break
        self.assertEqual(finalize_reason, "trailing_silence")
        self.assertTrue(speech_seen)
        combined = np.concatenate(pre + post).astype(np.float32)
        print(
            f"[offline] endpointer: pre={sum(c.size for c in pre) / 16000:.2f}s, "
            f"post={sum(c.size for c in post) / 16000:.2f}s, "
            f"combined={combined.size / 16000:.2f}s, reason={finalize_reason}"
        )

        asr_dir = MODELS / "sensevoice-int8"
        t1 = time.monotonic()
        recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(asr_dir / "model.int8.onnx"),
            tokens=str(asr_dir / "tokens.txt"),
            num_threads=4,
            language="zh",
            use_itn=True,
        )
        asr_load = time.monotonic() - t1
        t2 = time.monotonic()
        rec_stream = recognizer.create_stream()
        rec_stream.accept_waveform(16000, combined)
        recognizer.decode_stream(rec_stream)
        raw = str(rec_stream.result.text).strip()
        asr_elapsed = time.monotonic() - t2

        match, question = core.split_one_shot(raw, "大肥鱼")
        print(
            f"[offline] SenseVoice: raw={raw!r}, question={question!r}, "
            f"load={asr_load:.2f}s, decode={asr_elapsed * 1000:.0f} ms"
        )
        self.assertIsNotNone(match)
        self.assertEqual(question, "今天天气怎么样？")

    def test_over_and_dismiss_fixture_transcripts(self) -> None:
        cases = [
            ("wake_weather_over.wav", True, True, "今天天气", False),
            ("followup_weather_over.wav", True, False, "今天天气", False),
            ("sleep_only_over.wav", True, False, "", True),
            ("sleep_only.wav", False, False, "", True),
            ("wake_sleep.wav", False, True, "", True),
        ]
        for filename, want_over, want_wake, content_prefix, want_sleep in cases:
            with self.subTest(filename=filename):
                wav, sr = core.load_wav_pcm16(HERE / "fixtures" / filename)
                audio = core.resample_linear(wav, sr, 16000)
                raw, elapsed = self._asr(np.concatenate([audio, np.zeros(1600, dtype=np.float32)]))
                parsed = core.parse_utterance(raw, "大肥鱼")
                print(
                    f"[offline] {filename}: raw={raw!r}, over={parsed.had_over}, "
                    f"wake={parsed.wake_match is not None}, sleep={parsed.sleep}, "
                    f"content={parsed.content!r}, decode={elapsed * 1000:.0f} ms"
                )
                self.assertEqual(parsed.had_over, want_over)
                self.assertEqual(parsed.wake_match is not None, want_wake)
                self.assertEqual(parsed.sleep, want_sleep)
                if content_prefix:
                    self.assertTrue(parsed.content.startswith(content_prefix), parsed.content)


if __name__ == "__main__":
    unittest.main(verbosity=2)
