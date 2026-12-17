#!/usr/bin/env python3
"""离线生成真实测试音频（Windows SAPI 中文语音），输出 16-bit PCM WAV 到 fixtures/。

用法：dafeiyu-voice\\.venv\\Scripts\\python.exe -X utf8 tests\\audio\\make_fixtures.py
参考 WAV sapi_wake_weather_22k.wav 已随测试保留（原 _sapi_test.wav 副本）。
"""
from __future__ import annotations

from pathlib import Path
import sys
import threading
import wave

HERE = Path(__file__).resolve().parent
VOICE_DIR = HERE.parents[1]
sys.path.insert(0, str(VOICE_DIR / "helper"))
import voice_helper as vh  # noqa: E402

vh._ensure_venv_site_packages()
import numpy as np  # noqa: E402


def write_wav(path: Path, samples: np.ndarray, sample_rate: int) -> None:
    pcm = np.rint(np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm.tobytes())


def main() -> None:
    vh._DEBUG = True
    vh._import_runtime()
    fixtures = HERE / "fixtures"
    fixtures.mkdir(exist_ok=True)
    jobs = {
        "wake_only.wav": "大肥鱼。",
        "followup_weather.wav": "今天天气怎么样？",
        "followup_weather_over.wav": "今天天气怎么样，over。",
        "followup_weather_no_over.wav": "请帮我仔细想一想。",
        "wake_weather_over.wav": "大肥鱼，今天天气怎么样，over。",
        "wake_weather_no_over.wav": "大肥鱼，今天天气怎么样？",
        "wake_only_over.wav": "大肥鱼，over。",
        "sleep_only.wav": "退下吧。",
        "sleep_only_over.wav": "退下吧，over。",
        "wake_sleep.wav": "大肥鱼，退下吧。",
        "over_only.wav": "over。",
        "reply_short.wav": "好的，今天晴，二十六度。",
    }
    for filename, text in jobs.items():
        samples, sample_rate = vh.sapi_synthesize(text, "zh-CN", threading.Event())
        path = fixtures / filename
        write_wav(path, samples, sample_rate)
        print(f"wrote {path.name}: {text!r}, {samples.size / sample_rate:.2f}s @ {sample_rate} Hz")


if __name__ == "__main__":
    main()
