#!/usr/bin/env python3
"""大肥鱼语音助手本地子进程（stdin/stdout NDJSON）。

进程启动后只向原始 stdout 写 JSON 行；在导入任何原生库之前，fd 1 被重定向到
stderr，因此 sherpa-onnx / PortAudio 的原生日志不会污染协议输出。

顶层只导入标准库；numpy / sounddevice / sherpa_onnx / pypinyin 在 main() 完成
stdout 重定向后再加载。
"""
from __future__ import annotations

import argparse
import base64
import binascii
from collections import deque
from dataclasses import dataclass
import html
import json
import locale
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from typing import Any

_DEBUG = False
np = None              # type: ignore[assignment]
sd = None              # type: ignore[assignment]
sherpa_onnx = None     # type: ignore[assignment]
core = None            # type: ignore[assignment]


def _stderr_log(tag: str, message: str) -> None:
    line = f"[voice-helper {time.strftime('%H:%M:%S')}] {tag} {message}\n"
    try:
        sys.stderr.write(line)
        sys.stderr.flush()
    except Exception:
        pass


def _debug(message: str) -> None:
    if _DEBUG:
        _stderr_log("DEBUG", message)


def _warn(message: str) -> None:
    _stderr_log("WARN", message)


def _log_error(message: str) -> None:
    _stderr_log("ERROR", message)


def _truncate(value: Any, limit: int = 180) -> str:
    text = str(value).replace("\r", "\\r").replace("\n", "\\n")
    return text if len(text) <= limit else text[:limit] + "…"


def _redirect_stdout_to_stderr() -> int:
    """保留原 stdout 写协议，把 fd 1（含原生 C 输出）永久导向 stderr。"""
    try:
        sys.stdout.flush()
    except Exception:
        pass
    protocol_fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    except Exception:
        pass
    return protocol_fd


def _ensure_venv_site_packages() -> None:
    """允许用系统自带 Python（非 Low 完整性的可执行文件）启动本脚本时复用 venv 依赖。

    正常用 .venv\\Scripts\\python.exe 启动时依赖已经在 sys.path 中，此函数是幂等的。
    """
    venv_dir = Path(__file__).resolve().parent.parent / ".venv"
    candidates = [venv_dir / "Lib" / "site-packages"]
    candidates.extend(sorted(venv_dir.glob("lib/python*/site-packages")))
    for candidate in candidates:
        if candidate.is_dir():
            text = str(candidate)
            if text not in sys.path:
                sys.path.insert(0, text)


def _import_runtime() -> None:
    """重定向完成后才导入会加载原生库的模块。"""
    global np, sd, sherpa_onnx, core
    _ensure_venv_site_packages()
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import numpy as _np
    import sounddevice as _sd
    import sherpa_onnx as _sherpa_onnx
    import audio_core as _core

    np = _np
    sd = _sd
    sherpa_onnx = _sherpa_onnx
    core = _core


def _threshold_type(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("必须是 0~1 之间的小数") from exc
    if not (0.0 < number < 1.0):
        raise argparse.ArgumentTypeError("必须在 0~1 之间（不含端点）")
    return number


def _positive_seconds(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("必须是正数（秒）") from exc
    if not (number > 0.0):
        raise argparse.ArgumentTypeError("必须大于 0 秒")
    return number


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="voice_helper.py",
        description="大肥鱼本地语音助手（stdin/stdout 新行分隔 JSON）",
    )
    parser.add_argument(
        "--models-dir",
        default=None,
        help="模型根目录（默认：脚本上级目录的 models）",
    )
    parser.add_argument(
        "--keyword",
        default="大肥鱼",
        help="中文唤醒词（默认：大肥鱼）",
    )
    parser.add_argument(
        "--input-device",
        default=None,
        help="输入设备索引或名称片段（默认使用系统默认输入，本机为 index 1）",
    )
    parser.add_argument(
        "--output-device",
        default=None,
        help="输出设备索引或名称片段（默认使用系统默认输出，本机为 index 5）",
    )
    parser.add_argument(
        "--no-playback",
        action="store_true",
        help="测试模式：跳过实际音频输出/SAPI 合成，但仍发 speak_done",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="向 stderr 输出详细日志（也可设置环境变量 DAFEIYU_VOICE_DEBUG=1）",
    )
    parser.add_argument(
        "--kws-threshold",
        type=_threshold_type,
        default=0.18,
        help="KWS 触发阈值，越低召回越高（默认 0.18；命中后还会经 SenseVoice 校验）",
    )
    parser.add_argument(
        "--over-silence",
        type=_positive_seconds,
        default=0.7,
        help="对话中一句话后等多少秒静音再做一次识别检查（默认 0.7；只有听到 over 才提交）",
    )
    parser.add_argument(
        "--session-idle-timeout",
        type=_positive_seconds,
        default=30.0,
        help="一次唤醒后连续对话的静默等待秒数，超时自动回到只等唤醒词（默认 30）",
    )
    parser.add_argument(
        "--max-utterance-seconds",
        type=_positive_seconds,
        default=45.0,
        help="一次发言（到 over 为止）累计音频的最长秒数（默认 45）",
    )
    return parser


class SetupError(RuntimeError):
    """启动阶段可报告的致命错误。"""


class PlaybackCancelled(Exception):
    """被新播报/退出取消。只在后台播报线程内部使用。"""


class ProtocolWriter:
    """线程安全的 NDJSON stdout 写入器；任何异常都由调用方转为优雅退出。"""

    def __init__(self, fd: int) -> None:
        self._fd = fd
        self._lock = threading.Lock()
        self.closed = False

    def send(self, event: dict[str, Any]) -> bool:
        try:
            data = (
                json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
            ).encode("utf-8")
        except Exception as exc:
            _log_error(f"cannot serialize protocol event: {exc}")
            return False
        with self._lock:
            if self.closed:
                return False
            view = memoryview(data)
            try:
                while view:
                    written = os.write(self._fd, view)
                    if written <= 0:
                        raise OSError("short write to protocol stdout")
                    view = view[written:]
                return True
            except OSError as exc:
                self.closed = True
                _stderr_log("INFO", f"protocol stdout closed: {exc}")
                return False

    def close(self) -> None:
        with self._lock:
            if self.closed:
                return
            self.closed = True
            try:
                os.close(self._fd)
            except OSError:
                pass


@dataclass
class PlaybackJob:
    generation: int
    kind: str                       # prompt | speak | say
    playback_id: str | None
    payload: Any
    stop_event: threading.Event
    thread: threading.Thread | None = None
    text: str = ""                 # Spoken text when known (for echo self-trigger guard)


_PS_SAPI_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Speech
$textPath = $env:DAFEIYU_SAY_TEXT
$wavPath = $env:DAFEIYU_SAY_WAV
$hint = $env:DAFEIYU_SAY_VOICE
if ([string]::IsNullOrWhiteSpace($textPath)) { throw 'Missing DAFEIYU_SAY_TEXT' }
if ([string]::IsNullOrWhiteSpace($wavPath)) { throw 'Missing DAFEIYU_SAY_WAV' }
$text = [IO.File]::ReadAllText($textPath, [Text.Encoding]::UTF8)
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
  $voices = @($synth.GetInstalledVoices() | Where-Object { $_.Enabled })
  $chosen = $null
  if (-not [string]::IsNullOrWhiteSpace($hint)) {
    $chosen = $voices | Where-Object { $_.VoiceInfo.Name -eq $hint -or $_.VoiceInfo.Culture.Name -eq $hint } | Select-Object -First 1
  }
  if ($null -eq $chosen) {
    $chosen = $voices | Where-Object { $_.VoiceInfo.Name -eq 'Microsoft Huihui Desktop' } | Select-Object -First 1
  }
  if ($null -eq $chosen) {
    $chosen = $voices | Where-Object { $_.VoiceInfo.Culture.Name -like 'zh-CN*' -or $_.VoiceInfo.Culture.Name -like 'zh-*' } | Select-Object -First 1
  }
  if ($null -eq $chosen) { throw 'No Chinese SAPI voice installed' }
  $synth.SelectVoice($chosen.VoiceInfo.Name)
  $synth.Rate = 0
  $synth.Volume = 100
  $synth.SetOutputToWaveFile($wavPath)
  $synth.Speak($text)
} finally {
  $synth.Dispose()
}
"""


def _clean_sapi_stderr(text: str) -> str:
    """把 PowerShell 非交互模式输出的 CLIXML 压成可读的一行错误。"""
    if not text:
        return ""
    cleaned = text
    if "#< CLIXML" in cleaned or "<Objs" in cleaned:
        cleaned = re.sub(r"_x000[Dd]__x000[Aa]_", "\n", cleaned)
        cleaned = re.sub(r"<[^>]+>", " ", cleaned)
        cleaned = html.unescape(cleaned)
        cleaned = cleaned.replace("#< CLIXML", " ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if "security setting" in cleaned or "安全设置" in cleaned:
        cleaned += "（若 helper 进程为 Low 完整性，Windows SAPI 会被系统禁用；请用 Medium 完整性的 Python 启动，见 PROTOCOL.md）"
    return cleaned[-480:]


def _terminate_process(proc: subprocess.Popen[Any]) -> None:
    try:
        if proc.poll() is None:
            proc.terminate()
    except Exception:
        pass
    try:
        proc.wait(timeout=1.0)
        return
    except Exception:
        pass
    try:
        if proc.poll() is None:
            proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=1.0)
    except Exception:
        pass


def sapi_synthesize(
    text: str,
    voice: str,
    stop_event: threading.Event,
    timeout: float = 20.0,
) -> tuple[Any, int]:
    """用 Windows 自带中文 SAPI 合成 WAV，再用 wave 读为 float32 单声道。

    用户文本只写入临时 UTF-8 文件，由固定的 PowerShell 脚本通过环境变量指定的
    路径读入；不把文本或 voice 拼进命令行/脚本文本，避免命令注入。
    """
    if os.name != "nt":
        raise RuntimeError("say 的 SAPI 离线合成仅支持 Windows")
    powershell = os.path.join(
        os.environ.get("SystemRoot", r"C:\Windows"),
        "System32",
        "WindowsPowerShell",
        "v1.0",
        "powershell.exe",
    )
    if not os.path.isfile(powershell):
        found = shutil.which("powershell.exe")
        if found:
            powershell = found
    if not os.path.isfile(powershell):
        raise RuntimeError("找不到 Windows PowerShell / System.Speech")

    encoded_script = base64.b64encode(_PS_SAPI_SCRIPT.encode("utf-16-le")).decode("ascii")
    with tempfile.TemporaryDirectory(
        prefix="dafeiyu_say_", ignore_cleanup_errors=True
    ) as temp_dir:
        tmp = Path(temp_dir)
        text_path = tmp / "say.txt"
        wav_path = tmp / "say.wav"
        err_path = tmp / "ps_stderr.txt"
        text_path.write_bytes(text.encode("utf-8"))  # 无 BOM，脚本显式按 UTF-8 读取

        env = os.environ.copy()
        env["DAFEIYU_SAY_TEXT"] = str(text_path)
        env["DAFEIYU_SAY_WAV"] = str(wav_path)
        env["DAFEIYU_SAY_VOICE"] = str(voice or "")
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        started = time.monotonic()
        with open(err_path, "wb") as err_fp:
            proc = subprocess.Popen(
                [
                    powershell,
                    "-NoLogo",
                    "-NoProfile",
                    "-NonInteractive",
                    "-EncodedCommand",
                    encoded_script,
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=err_fp,
                env=env,
                creationflags=creationflags,
                cwd=temp_dir,
            )
            try:
                while proc.poll() is None:
                    if stop_event.is_set():
                        _terminate_process(proc)
                        raise PlaybackCancelled("say cancelled during synthesis")
                    if time.monotonic() - started > timeout:
                        _terminate_process(proc)
                        raise RuntimeError("SAPI 合成超时（20 秒）")
                    time.sleep(0.025)
            except BaseException:
                if proc.poll() is None:
                    _terminate_process(proc)
                raise
        returncode = proc.returncode
        raw_err = err_path.read_bytes() if err_path.exists() else b""
        try:
            stderr_text = raw_err.decode("utf-8")
        except UnicodeDecodeError:
            # 中文 Windows 上 PowerShell 的本地化错误可能是 ANSI 代码页（如 GBK）。
            # 注意不能用 locale.getpreferredencoding()：Python -X utf8 会把它变成 utf-8。
            fallback_encoding = "mbcs" if os.name == "nt" else (locale.getpreferredencoding(False) or "latin-1")
            stderr_text = raw_err.decode(fallback_encoding, errors="replace")
        if returncode != 0:
            detail = _clean_sapi_stderr(stderr_text)
            raise RuntimeError(f"SAPI 合成失败 (exit {returncode}): {detail or '无 stderr 详情'}")
        if not wav_path.exists() or wav_path.stat().st_size <= 44:
            raise RuntimeError("SAPI 未生成有效 WAV 文件")
        samples, sample_rate = core.load_wav_pcm16(wav_path)
        if samples.size == 0:
            raise RuntimeError("SAPI 生成了空 WAV 文件")
        _debug(
            f"SAPI say ok: voice_hint={voice!r}, sr={sample_rate}, "
            f"frames={samples.size}, elapsed={time.monotonic() - started:.2f}s"
        )
        return samples, int(sample_rate)


class VoiceHelper:
    def __init__(self, args: argparse.Namespace, writer: ProtocolWriter) -> None:
        self.args = args
        self.writer = writer
        self.inbox: queue.Queue[tuple[Any, ...]] = queue.Queue()
        self.audio_queue: queue.Queue[Any] = queue.Queue(maxsize=128)
        self._stdin_stop = threading.Event()
        self._stdin_thread: threading.Thread | None = None
        self._shutdown = False

        self.kws = None
        self.dismiss_kws = None
        self.asr = None
        self.kws_stream = None
        self.dismiss_kws_stream = None
        self._input_stream = None
        self._input_idx: int | None = None
        self._output_idx: int | None = None
        self._input_name = ""
        self._output_name = ""
        self._input_native_rate = core.SAMPLE_RATE

        self.wake = str(args.keyword).strip()
        self.wake_syllables = core.wake_syllables(self.wake)
        self.prompt_tone = core.make_prompt_tone(core.SAMPLE_RATE)
        self.ready_tone = core.make_ready_tone(core.SAMPLE_RATE)
        self.ack_tone = core.make_ack_tone(core.SAMPLE_RATE)
        self.sleep_tone = core.make_sleep_tone(core.SAMPLE_RATE)
        self._cue_stop: threading.Event | None = None
        self._cue_threads: list[threading.Thread] = []
        self._cue_lock = threading.Lock()

        self.state = "starting"
        self.settle_until = 0.0
        self._noise_floor = 0.0015
        self._threshold = 0.007
        self._last_status_log = 0.0

        self._assembler = np.empty(0, dtype=np.float32)
        self._dismiss_assembler = np.empty(0, dtype=np.float32)
        self._dismiss_preroll: deque[Any] = deque(maxlen=30)  # 3.0 s around a dismiss hit
        self._capture_epoch = 0
        self._pre_roll: deque[Any] = deque(
            maxlen=max(1, int(round(core.PRE_ROLL_SECONDS * 10)))
        )
        self._awake_pre: list[Any] = []
        self._awake_post: list[Any] = []
        self._awake_speech_seen = False
        self._awake_silence = 0.0
        self._awake_trailing = 0.0
        self._awake_total = 0.0
        self._awake_hit_wall = 0.0
        self._awake_last_chunk_at = 0.0
        self._awake_last_speech_at: float | None = None
        self._awake_debug_next = 0.0
        self._reset_session_vars()

        self._job_generation = 0
        self._active_job: PlaybackJob | None = None
        self._listen_pending = False
        self._listen_mode_pending: str | None = None
        self._output_lock = threading.Lock()

    # ------------------------------------------------------------------ setup
    def start(self) -> None:
        self._load_models()
        self._resolve_devices()
        self._open_input()
        try:
            self._calibrate()
        except BaseException:
            self._safe_close_input()
            raise

        # Audible readiness cue: lets the user know the 5-9 second model load has
        # finished. Play it before KWS/listening starts and before `ready` is sent,
        # so neither the user's first phrase nor an automated loopback test overlaps it.
        if not self.args.no_playback and self._output_idx is not None and self.ready_tone.size:
            try:
                self._play_audio(self.ready_tone, core.SAMPLE_RATE, threading.Event())
            except Exception as exc:
                _debug(f"ready tone skipped: {type(exc).__name__}: {_truncate(exc, 160)}")

        self._stdin_thread = threading.Thread(
            target=self._stdin_loop, name="voice-stdin", daemon=True
        )
        self._stdin_thread.start()
        self._enter_listening(detail="ready", initial=True, announce=False)
        output_device = (
            f"{self._output_name} (index {self._output_idx})"
            if self._output_idx is not None
            else "unavailable (no-playback)"
        )
        self._send(
            {
                "type": "ready",
                "input_device": f"{self._input_name} (index {self._input_idx})",
                "output_device": output_device,
                "wake": self.wake,
            }
        )
        self._send({"type": "status", "state": "listening", "detail": "ready"})
        _debug(
            f"ready: input={self._input_name!r} idx={self._input_idx} "
            f"native_rate={self._input_native_rate}, output={self._output_name!r} "
            f"idx={self._output_idx}, wake={self.wake!r}, threshold={self._threshold:.4f}, "
            f"no_playback={bool(self.args.no_playback)}"
        )

    def _model_path(self, base: Path, names: list[str]) -> Path | None:
        for name in names:
            candidate = base / name
            if candidate.is_file():
                return candidate
        return None

    def _pick_kws_onnx(self, kws_dir: Path, prefix: str) -> Path:
        candidates = sorted(
            p for p in kws_dir.glob(f"{prefix}*.onnx") if p.is_file()
        )
        if not candidates:
            raise SetupError(f"缺少 KWS 模型文件: {kws_dir / (prefix + '*.onnx')}")
        int8 = [p for p in candidates if ".int8." in p.name]
        return (int8 or candidates)[0]

    def _validate_keyword_tokens(self, keyword_line: str, tokens_path: Path) -> None:
        vocab: set[str] = set()
        for raw_line in tokens_path.read_text(encoding="utf-8-sig").splitlines():
            stripped = raw_line.strip()
            if stripped:
                vocab.add(stripped.rsplit(" ", 1)[0])
        pinyin_part = keyword_line.split(" @", 1)[0]
        missing = [tok for tok in pinyin_part.split() if tok not in vocab]
        if missing:
            raise SetupError(
                f"唤醒词 {self.wake!r} 包含 KWS 模型不支持的拼音单元: {' '.join(missing)}"
            )

    def _load_models(self) -> None:
        models_dir = (
            Path(self.args.models_dir).expanduser()
            if self.args.models_dir
            else Path(__file__).resolve().parent.parent / "models"
        )
        models_dir = models_dir.resolve()
        kws_dir = models_dir / "kws-wenetspeech"
        asr_dir = models_dir / "sensevoice-int8"
        if not models_dir.is_dir():
            raise SetupError(f"模型目录不存在: {models_dir}")
        if not kws_dir.is_dir():
            raise SetupError(f"缺少 KWS 模型目录: {kws_dir}")
        if not asr_dir.is_dir():
            raise SetupError(f"缺少 SenseVoice 模型目录: {asr_dir}")

        kws_tokens = kws_dir / "tokens.txt"
        if not kws_tokens.is_file():
            raise SetupError(f"缺少 KWS tokens: {kws_tokens}")
        encoder = self._pick_kws_onnx(kws_dir, "encoder")
        decoder = self._pick_kws_onnx(kws_dir, "decoder")
        joiner = self._pick_kws_onnx(kws_dir, "joiner")

        asr_model = self._model_path(asr_dir, ["model.int8.onnx", "model.onnx"])
        asr_tokens = asr_dir / "tokens.txt"
        if asr_model is None:
            raise SetupError(
                f"缺少 SenseVoice 模型: {asr_dir / 'model.int8.onnx'}（或 model.onnx）"
            )
        if not asr_tokens.is_file():
            raise SetupError(f"缺少 SenseVoice tokens: {asr_tokens}")

        try:
            keyword_line = core.build_keyword_line(self.wake)
        except ValueError as exc:
            raise SetupError(f"无法构造唤醒词: {exc}") from exc
        self._validate_keyword_tokens(keyword_line, kws_tokens)

        t0 = time.monotonic()
        fd, kw_path = tempfile.mkstemp(prefix="dafeiyu_kws_", suffix=".txt")
        try:
            with os.fdopen(fd, "wb") as kw_file:
                kw_file.write((keyword_line + "\n").encode("utf-8"))  # 无 BOM，LF
            try:
                self.kws = sherpa_onnx.KeywordSpotter(
                    tokens=str(kws_tokens),
                    encoder=str(encoder),
                    decoder=str(decoder),
                    joiner=str(joiner),
                    keywords_file=kw_path,
                    num_threads=2,
                    keywords_score=1.0,
                    keywords_threshold=float(self.args.kws_threshold),
                    provider="cpu",
                )
            except Exception as exc:
                raise SetupError(f"KWS 模型加载失败: {type(exc).__name__}: {exc}") from exc
        finally:
            try:
                os.unlink(kw_path)
            except OSError:
                pass
        if self.kws is None:
            raise SetupError("KWS 模型加载失败（KeywordSpotter 返回 None）")
        self.kws_stream = self.kws.create_stream()
        kws_elapsed = time.monotonic() - t0

        # A second tiny KeywordSpotter listens for “退下吧” in every engaged
        # phase (waiting, plugin processing, spoken reply, muted). It is separate
        # from the wake stream so wake-word resets never blind the interrupt.
        dismiss_keyword_line = core.build_keyword_line(core.DISMISS_KEYWORD)
        self._validate_keyword_tokens(dismiss_keyword_line, kws_tokens)
        fd_dismiss, dismiss_kw_path = tempfile.mkstemp(prefix="dafeiyu_dismiss_", suffix=".txt")
        try:
            with os.fdopen(fd_dismiss, "wb") as kw_file:
                kw_file.write((dismiss_keyword_line + "\n").encode("utf-8"))
            try:
                self.dismiss_kws = sherpa_onnx.KeywordSpotter(
                    tokens=str(kws_tokens),
                    encoder=str(encoder),
                    decoder=str(decoder),
                    joiner=str(joiner),
                    keywords_file=dismiss_kw_path,
                    num_threads=2,
                    keywords_score=1.0,
                    keywords_threshold=float(self.args.kws_threshold),
                    provider="cpu",
                )
            except Exception as exc:
                raise SetupError(
                    f"退下吧 KWS 模型加载失败: {type(exc).__name__}: {exc}"
                ) from exc
        finally:
            try:
                os.unlink(dismiss_kw_path)
            except OSError:
                pass
        if self.dismiss_kws is None:
            raise SetupError("退下吧 KWS 模型加载失败（KeywordSpotter 返回 None）")
        self.dismiss_kws_stream = self.dismiss_kws.create_stream()
        _debug(f"dismiss keyword armed: {dismiss_keyword_line!r}")

        t1 = time.monotonic()
        try:
            self.asr = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(asr_model),
                tokens=str(asr_tokens),
                num_threads=4,
                language="zh",
                use_itn=True,
            )
        except Exception as exc:
            raise SetupError(
                f"SenseVoice 模型加载失败: {type(exc).__name__}: {exc}"
            ) from exc
        if self.asr is None:
            raise SetupError("SenseVoice 模型加载失败（返回 None）")
        asr_elapsed = time.monotonic() - t1

        # 预热一次，把首次 ASR 的线程池/内存初始化成本从首次用户提问中移走。
        t2 = time.monotonic()
        try:
            self._recognize(np.zeros(int(0.2 * core.SAMPLE_RATE), dtype=np.float32), "warmup")
        except Exception as exc:
            raise SetupError(
                f"SenseVoice 预热失败: {type(exc).__name__}: {exc}"
            ) from exc
        warm_elapsed = time.monotonic() - t2

        _debug(
            f"models loaded: keyword={keyword_line!r}; "
            f"KWS files=({encoder.name}, {decoder.name}, {joiner.name}) "
            f"{kws_elapsed:.2f}s; SenseVoice ({asr_model.name}) {asr_elapsed:.2f}s; "
            f"warmup {warm_elapsed:.2f}s"
        )

    def _resolve_devices(self) -> None:
        try:
            devices = list(sd.query_devices())
        except Exception as exc:
            raise SetupError(f"无法枚举音频设备: {type(exc).__name__}: {exc}") from exc
        if not devices:
            raise SetupError("系统没有可用的音频设备")

        try:
            default_pair = sd.default.device
        except Exception:
            default_pair = None

        def find(spec: str | None, kind: str) -> tuple[int, str]:
            cap = "max_input_channels" if kind == "input" else "max_output_channels"
            label = "输入" if kind == "input" else "输出"
            if spec is None:
                default_idx = None
                try:
                    if default_pair is not None:
                        default_idx = int(default_pair[0 if kind == "input" else 1])
                except Exception:
                    default_idx = None
                if default_idx is not None and 0 <= default_idx < len(devices) and devices[default_idx][cap] > 0:
                    idx = default_idx
                else:
                    usable = [i for i, d in enumerate(devices) if d[cap] > 0]
                    if not usable:
                        raise SetupError(f"找不到可用的{label}设备")
                    idx = usable[0]
            else:
                spec_text = str(spec).strip()
                if re.fullmatch(r"-?\d+", spec_text):
                    idx = int(spec_text)
                    if idx < 0 or idx >= len(devices) or devices[idx][cap] <= 0:
                        raise SetupError(
                            f"{label}设备索引无效或没有对应通道: {spec_text}"
                        )
                else:
                    needle = spec_text.casefold()
                    if not needle:
                        raise SetupError(f"{label}设备名称片段不能为空")
                    matches = [
                        i
                        for i, d in enumerate(devices)
                        if d[cap] > 0 and needle in str(d["name"]).casefold()
                    ]
                    if not matches:
                        raise SetupError(f"找不到名称包含 {spec_text!r} 的{label}设备")
                    idx = matches[0]
            return idx, str(devices[idx]["name"])

        self._input_idx, self._input_name = find(self.args.input_device, "input")
        try:
            self._output_idx, self._output_name = find(self.args.output_device, "output")
        except SetupError:
            if self.args.no_playback and self.args.output_device is None:
                self._output_idx = None
                self._output_name = "unavailable"
                _warn("未找到输出设备；--no-playback 下继续运行")
            else:
                raise
        _debug(
            f"devices: input idx={self._input_idx} name={self._input_name!r}; "
            f"output idx={self._output_idx} name={self._output_name!r}"
        )

    def _audio_callback(self, indata: Any, frames: int, time_info: Any, status: Any) -> None:
        try:
            if status and _DEBUG:
                now = time.monotonic()
                if now - self._last_status_log > 3.0:
                    self._last_status_log = now
                    _debug(f"input stream status: {_truncate(status, 240)}")
            data = np.array(indata[:, 0], dtype=np.float32, copy=True)
            try:
                self.audio_queue.put_nowait(data)
            except queue.Full:
                # 只会在主线程长时间卡住时发生；丢弃最旧块以保持实时性。
                try:
                    self.audio_queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self.audio_queue.put_nowait(data)
                except queue.Full:
                    pass
        except Exception:
            # 绝不把异常抛回 PortAudio 回调线程。
            pass

    def _open_input_at(self, sample_rate: int, block_size: int) -> None:
        stream = None
        try:
            stream = sd.InputStream(
                device=self._input_idx,
                channels=1,
                samplerate=int(sample_rate),
                dtype="float32",
                blocksize=int(block_size),
                callback=self._audio_callback,
            )
            stream.start()
            self._input_stream = stream
            self._input_native_rate = int(sample_rate)
            _debug(
                f"input stream started: rate={sample_rate}, blocksize={block_size}, "
                f"latency={getattr(stream, 'latency', None)!r}"
            )
        except Exception:
            if stream is not None:
                try:
                    stream.stop()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
            raise

    def _open_input(self) -> None:
        first_error: Exception | None = None
        try:
            self._open_input_at(core.SAMPLE_RATE, core.CHUNK_SAMPLES)
            return
        except Exception as exc:
            first_error = exc
            _debug(f"16 kHz input open failed: {type(exc).__name__}: {exc}")

        try:
            native_rate = int(
                round(float(sd.query_devices(self._input_idx)["default_samplerate"]))
            )
        except Exception as exc:
            raise SetupError(
                f"打开麦克风失败（16 kHz）: {type(first_error).__name__}: {first_error}; "
                f"读取设备原生采样率也失败: {exc}"
            ) from exc
        if native_rate <= 0 or native_rate == core.SAMPLE_RATE:
            raise SetupError(
                f"无法以 16 kHz 打开麦克风 {self._input_name!r} (index {self._input_idx}): "
                f"{type(first_error).__name__}: {first_error}"
            )
        _warn(
            f"16 kHz 输入流不可用，回退到设备默认 {native_rate} Hz 并在软件中重采样: "
            f"{_truncate(first_error, 200)}"
        )
        try:
            self._open_input_at(native_rate, max(160, int(round(native_rate * 0.1))))
        except Exception as exc:
            raise SetupError(
                f"无法打开麦克风 {self._input_name!r} (index {self._input_idx})："
                f"16 kHz 错误: {type(first_error).__name__}: {first_error}; "
                f"原生 {native_rate} Hz 错误: {type(exc).__name__}: {exc}"
            ) from exc

    def _safe_close_input(self) -> None:
        stream = self._input_stream
        self._input_stream = None
        if stream is None:
            return
        try:
            stream.stop()
        except Exception:
            pass
        try:
            stream.close()
        except Exception:
            pass

    # ---------------------------------------------------------------- audio in
    def _resample_raw_input(self, raw: Any) -> Any:
        x = np.asarray(raw, dtype=np.float32).reshape(-1)
        if self._input_native_rate == core.SAMPLE_RATE:
            return x.astype(np.float32, copy=True)
        return core.resample_linear(x, self._input_native_rate, core.SAMPLE_RATE)

    def _calibrate(self) -> None:
        target = int(round(0.4 * core.SAMPLE_RATE))
        collected: list[Any] = []
        total = 0
        deadline = time.monotonic() + 2.0
        while total < target and time.monotonic() < deadline and not self._shutdown:
            try:
                raw = self.audio_queue.get(timeout=0.05)
            except queue.Empty:
                continue
            block = self._resample_raw_input(raw)
            collected.append(block)
            total += int(block.size)
        if total == 0:
            raise SetupError(
                f"麦克风 {self._input_name!r} (index {self._input_idx}) 输入流已启动，"
                "但 2 秒内没有收到任何音频块（请检查麦克风权限/设备是否被占用）"
            )
        if total < target:
            _warn(f"噪声校准只收到 {total / core.SAMPLE_RATE:.2f}s 音频，继续使用已有样本")
        audio = np.concatenate(collected)[:target]
        frames = core.frame_rms(audio)
        if frames.size:
            noise = float(np.percentile(frames, 30))
        else:
            noise = core.rms(audio)
        self._noise_floor = float(np.clip(noise, 0.0003, 0.04))
        self._threshold = float(
            max(0.003, min(0.015, self._noise_floor * 3.5))
        )
        self._flush_audio()
        _debug(
            f"noise calibration: samples={audio.size / core.SAMPLE_RATE:.2f}s, "
            f"p30_frame_rms={noise:.5f}, noise_floor={self._noise_floor:.5f}, "
            f"speech_threshold={self._threshold:.5f}"
        )

    def _adapt_noise(self, frames: Any) -> None:
        """只在明显安静的 20 ms 帧上缓慢更新底噪，避免被语音/播报拉高。"""
        threshold = self._threshold
        floor = self._noise_floor
        quiet_limit = threshold * 0.8
        changed = False
        for value in frames:
            r = float(value)
            if r < quiet_limit:
                new_floor = 0.985 * floor + 0.015 * max(r, 0.0002)
                if abs(new_floor - floor) > 1e-7:
                    changed = True
                floor = new_floor
        if not changed:
            return
        floor = float(np.clip(floor, 0.0003, 0.04))
        # Keep the adaptive threshold conservative: a moderate multiplier with a
        # low ceiling avoids drifting above quiet/remote speech after long pauses.
        new_threshold = float(max(0.003, min(0.015, floor * 3.5)))
        if abs(new_threshold - threshold) > 0.0003:
            _debug(
                f"adaptive threshold: noise_floor {self._noise_floor:.5f}->{floor:.5f}, "
                f"threshold {threshold:.5f}->{new_threshold:.5f}"
            )
        self._noise_floor = floor
        self._threshold = new_threshold

    def _flush_audio(self) -> None:
        while True:
            try:
                self.audio_queue.get_nowait()
            except queue.Empty:
                return

    def _reset_audio_buffer(self) -> None:
        self._capture_epoch += 1
        self._assembler = np.empty(0, dtype=np.float32)

    def _reset_session_vars(self, initial_audio: list[Any] | None = None) -> None:
        """Reset active-dialogue collection; optionally keep partial wake+content audio."""
        self._session_audio: list[Any] = list(initial_audio) if initial_audio else []
        self._session_pre_ring: deque[Any] = deque(maxlen=4)
        self._session_speech_active = False
        self._session_trailing = 0.0
        self._session_last_chunk_at = 0.0
        self._session_last_speech_at: float | None = None
        self._session_wait_origin = 0.0
        self._session_audio_seconds = (
            sum(int(c.size) for c in self._session_audio) / core.SAMPLE_RATE
        )

    def _cancel_capture_state(self) -> None:
        """取消当前监听/端点收集并丢弃所有旧音频，不触碰 KWS 对象本身。"""
        self._reset_audio_buffer()
        self._flush_audio()
        self._pre_roll.clear()
        self._awake_pre = []
        self._awake_post = []
        self._awake_speech_seen = False
        self._awake_silence = 0.0
        self._awake_trailing = 0.0
        self._awake_total = 0.0
        self._awake_last_speech_at = None
        self._reset_session_vars()

    def _drain_audio(self, _now: float) -> None:
        while True:
            try:
                raw = self.audio_queue.get_nowait()
            except queue.Empty:
                return
            block = self._resample_raw_input(raw)
            # The dedicated “退下吧” keyword monitor runs in every engaged phase,
            # including plugin processing, muted and while our own reply plays.
            if self._dismiss_monitor_should_run():
                self._feed_dismiss_monitor(block)
            if self.state not in ("listening", "awake", "session"):
                continue
            # Read the clock after the optional synchronous dismiss ASR: a
            # checkpoint/dismiss can change state or the settle deadline mid-drain.
            now = time.monotonic()
            if now < self.settle_until:
                continue
            self._feed_resampled(block, now)

    def _feed_resampled(self, samples: Any, now: float) -> None:
        if samples.size == 0:
            return
        epoch = self._capture_epoch
        if self._assembler.size:
            work = np.concatenate((self._assembler, samples))
            self._assembler = np.empty(0, dtype=np.float32)
        else:
            work = samples
        pos = 0
        while work.size - pos >= core.CHUNK_SAMPLES:
            chunk = np.ascontiguousarray(
                work[pos : pos + core.CHUNK_SAMPLES], dtype=np.float32
            )
            pos += core.CHUNK_SAMPLES
            self._handle_chunk(chunk, now)
            if self._capture_epoch != epoch:
                # 状态切换时 _reset_audio_buffer 已清空缓冲；丢弃本次剩余旧样本。
                return
        if pos < work.size:
            self._assembler = np.ascontiguousarray(work[pos:], dtype=np.float32)

    # ------------------------------------------------- global dismiss keyword
    def _dismiss_monitor_should_run(self) -> bool:
        """Whether an utterance is currently owned by the voice assistant."""
        return self._active_job is not None or self.state in (
            "awake", "session", "processing", "muted", "speaking",
        )

    def _reset_dismiss_kws(self) -> None:
        """Drop stale keyword state/pre-roll so a dismiss tail cannot re-fire."""
        self._dismiss_assembler = np.empty(0, dtype=np.float32)
        self._dismiss_preroll.clear()
        if self.dismiss_kws is None:
            return
        try:
            self.dismiss_kws_stream = self.dismiss_kws.create_stream()
        except Exception as exc:
            _warn(f"重置退下吧 KWS 流失败: {_truncate(exc, 160)}")
            self.dismiss_kws_stream = None

    def _feed_dismiss_monitor(self, samples: Any) -> None:
        if samples.size == 0 or self.dismiss_kws is None or self.dismiss_kws_stream is None:
            return
        if self._dismiss_assembler.size:
            work = np.concatenate((self._dismiss_assembler, samples))
            self._dismiss_assembler = np.empty(0, dtype=np.float32)
        else:
            work = samples
        pos = 0
        while work.size - pos >= core.CHUNK_SAMPLES:
            chunk = np.ascontiguousarray(
                work[pos : pos + core.CHUNK_SAMPLES], dtype=np.float32
            )
            pos += core.CHUNK_SAMPLES
            self._handle_dismiss_chunk(chunk)
            if not self._dismiss_monitor_should_run():
                self._dismiss_assembler = np.empty(0, dtype=np.float32)
                return
        if pos < work.size:
            self._dismiss_assembler = np.ascontiguousarray(work[pos:], dtype=np.float32)

    def _handle_dismiss_chunk(self, chunk: Any) -> None:
        if self.dismiss_kws_stream is None:
            return
        self._dismiss_preroll.append(chunk.copy())
        try:
            self.dismiss_kws_stream.accept_waveform(core.SAMPLE_RATE, chunk)
            hit: str | None = None
            while self.dismiss_kws.is_ready(self.dismiss_kws_stream):
                self.dismiss_kws.decode_stream(self.dismiss_kws_stream)
                result = self.dismiss_kws.get_result(self.dismiss_kws_stream)
                if result:
                    hit = str(result)
                    break
        except Exception as exc:
            _warn(f"退下吧 KWS 处理失败，已重置: {_truncate(exc, 160)}")
            self._reset_dismiss_kws()
            return
        if hit is not None:
            self._on_dismiss_kws_hit(hit)

    def _on_dismiss_kws_hit(self, hit: str) -> None:
        """Confirm a dismiss hit with a short ASR check, then stop everything."""
        if not self._dismiss_monitor_should_run():
            return
        job = self._active_job
        if job is not None and core.contains_dismiss_phrase(job.text):
            _debug(
                "dismiss KWS hit ignored: our own playback text contains "
                f"{core.DISMISS_KEYWORD!r} (echo guard)"
            )
            self._reset_dismiss_kws()
            return
        parts = list(self._dismiss_preroll)
        audio = (
            np.concatenate(parts).astype(np.float32, copy=False)
            if parts
            else np.empty(0, dtype=np.float32)
        )
        raw = ""
        asr_failed = False
        try:
            raw = self._recognize(audio, "dismiss").strip()
        except Exception as exc:
            asr_failed = True
            _warn(f"退下吧 KWS 命中后 ASR 校验失败，仍按命中执行: {type(exc).__name__}: {_truncate(exc, 160)}")
        confirmed = asr_failed or core.contains_dismiss_phrase(raw) or core.is_sleep_command(raw)
        if not confirmed:
            _debug(
                f"dismiss KWS hit {hit!r} rejected by ASR "
                f"(raw={_truncate(raw, 180)!r}, state={self.state})"
            )
            self._reset_dismiss_kws()
            return
        _debug(
            f"dismiss KWS confirmed in state={self.state!r}: hit={hit!r}, "
            f"raw={_truncate(raw, 180)!r} -> immediate dismiss"
        )
        self._go_to_sleep("dismissed", raw or hit)

    def _handle_chunk(self, chunk: Any, now: float) -> None:
        if self.state == "listening":
            self._handle_listening_chunk(chunk)
        elif self.state == "awake":
            self._handle_awake_chunk(chunk, now)
        elif self.state == "session":
            self._handle_session_chunk(chunk, now)

    # --------------------------------------------------------------- listening
    def _enter_listening(
        self,
        detail: str = "listening",
        initial: bool = False,
        announce: bool = True,
    ) -> None:
        self._listen_pending = False
        self._listen_mode_pending = None
        self._cancel_capture_state()
        if self.kws is not None:
            # 每次恢复监听都使用全新的 KWS 流：绝不保留上一轮特征/解码状态/尾音。
            try:
                self.kws_stream = self.kws.create_stream()
            except Exception as exc:
                _warn(f"创建新 KWS 流失败，改为 reset 现有流: {_truncate(exc, 180)}")
                if self.kws_stream is None:
                    raise
                self.kws.reset_stream(self.kws_stream)
        self._reset_dismiss_kws()
        self.state = "listening"
        self.settle_until = time.monotonic() + (0.05 if initial else 0.18)
        if announce:
            self._send({"type": "status", "state": "listening", "detail": detail})
        _debug(f"state -> listening ({detail})")

    def _handle_listening_chunk(self, chunk: Any) -> None:
        frames = core.frame_rms(chunk)
        self._adapt_noise(frames)
        self._pre_roll.append(chunk.copy())
        self.kws_stream.accept_waveform(core.SAMPLE_RATE, chunk)
        hit: str | None = None
        while self.kws.is_ready(self.kws_stream):
            self.kws.decode_stream(self.kws_stream)
            result = self.kws.get_result(self.kws_stream)
            if result:
                hit = str(result)
                break
        if hit is not None:
            self._on_kws_hit(hit)

    def _on_kws_hit(self, hit: str) -> None:
        pre = list(self._pre_roll)
        self._pre_roll.clear()
        self._reset_dismiss_kws()
        now = time.monotonic()
        self._awake_pre = pre
        self._awake_post = []
        self._awake_speech_seen = False
        self._awake_silence = 0.0
        self._awake_trailing = 0.0
        self._awake_total = 0.0
        self._awake_hit_wall = now
        self._awake_last_chunk_at = now
        self._awake_last_speech_at = None
        self._awake_debug_next = 0.0
        self.state = "awake"
        pre_seconds = sum(int(c.size) for c in pre) / core.SAMPLE_RATE
        self._send({"type": "status", "state": "awake", "detail": "keyword_detected"})
        _debug(
            f"KWS hit: {hit!r}; pre_roll={pre_seconds:.2f}s, threshold={self._threshold:.5f}; "
            "stop feeding KWS, continue collecting audio into awake buffer"
        )

    def _handle_awake_chunk(self, chunk: Any, now: float) -> None:
        if self.state != "awake":
            return
        self._awake_post.append(chunk.copy())
        self._awake_last_chunk_at = now
        self._awake_total += chunk.size / core.SAMPLE_RATE
        frames = core.frame_rms(chunk)
        self._adapt_noise(frames)
        # 尾静音跨 100 ms 块累计；不能每块从 0 重新数。
        trailing = self._awake_trailing if self._awake_speech_seen else 0.0
        for value in frames:
            if float(value) >= self._threshold:
                self._awake_speech_seen = True
                self._awake_last_speech_at = now
                trailing = 0.0
            elif self._awake_speech_seen:
                trailing += core.FRAME_SECONDS
            else:
                self._awake_silence += core.FRAME_SECONDS
        if self._awake_speech_seen:
            self._awake_trailing = trailing

        if _DEBUG and self._awake_total >= getattr(self, "_awake_debug_next", 0.0):
            self._awake_debug_next = self._awake_total + 1.0
            _debug(
                f"awake t={self._awake_total:.1f}s rms={core.rms(chunk):.5f} "
                f"frame_max={float(np.max(frames)):.5f} thr={self._threshold:.5f} "
                f"seen={self._awake_speech_seen} trailing={self._awake_trailing:.2f}"
            )

        if self._awake_speech_seen and self._awake_trailing >= 0.8:
            self._finalize_awake("trailing_silence")
        elif not self._awake_speech_seen and self._awake_silence >= 0.95:
            self._finalize_awake("no_speech_after_hit")
        elif self._awake_total >= 12.0:
            self._finalize_awake("max_duration")

    def _recognize(self, audio: Any, label: str) -> str:
        t0 = time.monotonic()
        stream = self.asr.create_stream()
        samples = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
        stream.accept_waveform(core.SAMPLE_RATE, samples)
        self.asr.decode_stream(stream)
        text = str(stream.result.text).strip()
        _debug(
            f"ASR[{label}]: audio={samples.size / core.SAMPLE_RATE:.2f}s "
            f"-> {_truncate(text, 260)!r} in {(time.monotonic() - t0) * 1000:.1f} ms"
        )
        return text

    def _finalize_awake(self, reason: str) -> None:
        if self.state != "awake":
            return
        pre = self._awake_pre
        post = self._awake_post
        self._awake_pre = []
        self._awake_post = []
        parts = [c for c in pre + post if c is not None and c.size]
        audio = (
            np.concatenate(parts).astype(np.float32, copy=False)
            if parts
            else np.empty(0, dtype=np.float32)
        )
        pre_s = sum(int(c.size) for c in pre) / core.SAMPLE_RATE
        post_s = sum(int(c.size) for c in post) / core.SAMPLE_RATE
        self.state = "processing"
        self._reset_audio_buffer()
        self._flush_audio()
        _debug(
            f"awake collected ({reason}): pre={pre_s:.2f}s post={post_s:.2f}s "
            f"speech_after_hit={self._awake_speech_seen}; running SenseVoice validation"
        )
        try:
            raw = self._recognize(audio, "one_shot")
        except Exception as exc:
            _log_error(f"SenseVoice decode failed: {type(exc).__name__}: {exc}")
            self._error(f"asr_failed: {type(exc).__name__}: {_truncate(exc, 180)}")
            self._enter_listening(detail="asr_failed")
            return

        raw = raw.strip()
        parsed = core.parse_utterance(raw, self.wake_syllables)
        if parsed.wake_match is None:
            # KWS is the dedicated wake detector and has already fired; ASR is
            # only used to extract one-shot content. Do not silently discard a
            # real user's wake phrase when ASR transcribes it imperfectly.
            # Fall back to the normal audible wake prompt and active session.
            if parsed.sleep:
                _debug(
                    f"ignored non-wake KWS hit containing dismiss phrase "
                    f"(raw={_truncate(raw, 180)!r})"
                )
                self._enter_listening(detail="wake_not_confirmed")
                return
            _warn(
                f"KWS hit but ASR did not confirm wake (raw={_truncate(raw, 180)!r}); "
                "falling back to wake prompt + session"
            )
            self._send({"type": "wake", "mode": "session"})
            self._start_prompt_tone()
            return
        if parsed.sleep:
            _debug(f"dismiss command validated during wake (raw={_truncate(raw, 180)!r})")
            self._go_to_sleep("dismissed", raw)
            return
        if parsed.had_over and parsed.content:
            self._send({"type": "wake", "mode": "one_shot"})
            self._emit_query(parsed.content, raw, "one_shot", "query_one_shot")
            return
        self._send({"type": "wake", "mode": "session"})
        if parsed.had_over and not parsed.content:
            _debug(f"empty utterance after wake (raw={_truncate(raw, 180)!r})")
            self._error("empty_utterance: over 前没有识别到内容，请重新说")
            self._start_prompt_tone()
            return
        if parsed.content and not parsed.had_over:
            # The user already started speaking after the wake word, but has not
            # said over yet. Keep this audio as the beginning of the utterance and
            # wait in the active session for the terminator.
            _debug(
                f"wake + partial content without over (raw={_truncate(raw, 180)!r}); "
                "enter active session and keep audio"
            )
            self._enter_session(
                detail="waiting_for_over",
                pending_audio=[c for c in parts if c is not None and c.size],
                settling=0.05,
            )
            return
        # Pure wake word: play the prompt tone, then enter the active session.
        _debug(f"pure wake validated (raw={_truncate(raw, 180)!r}); emit wake + prompt tone")
        self._start_prompt_tone()

    def _emit_query(
        self, question: str, raw: str, mode: str, status_detail: str
    ) -> None:
        """Send a completed, over-terminated question and wait for the plugin's reply."""
        self._send(
            {
                "type": "query",
                "text": question,
                "raw": raw,
                "mode": mode,
            }
        )
        self._send({"type": "status", "state": "processing", "detail": status_detail})
        self._play_cue("ack", self.ack_tone)
        _debug(f"query emitted mode={mode}: text={question!r}")

    def _start_prompt_tone(self) -> None:
        self._start_playback(
            kind="prompt",
            playback_id=None,
            payload=(self.prompt_tone, core.SAMPLE_RATE),
            detail="prompt_tone",
        )

    def _play_blocking_tone(self, samples: Any, label: str) -> None:
        """Play a short cue synchronously before changing listening state/emitting the next event."""
        if self.args.no_playback or self._output_idx is None or samples.size == 0:
            return
        try:
            self._play_audio(samples, core.SAMPLE_RATE, threading.Event())
        except Exception as exc:
            _debug(f"{label} skipped: {type(exc).__name__}: {_truncate(exc, 160)}")

    def _go_to_sleep(self, reason: str = "dismissed", raw: str = "") -> None:
        """End the active dialogue and return to passive wake-word-only listening."""
        self.state = "sleeping"
        job = self._active_job
        self._active_job = None
        if job is not None:
            job.stop_event.set()
            _debug(
                f"sleep cancels active playback generation={job.generation} kind={job.kind} "
                f"id={job.playback_id!r}"
            )
        self._listen_pending = False
        self._listen_mode_pending = None
        self._cancel_capture_state()
        self._cancel_cue()
        _debug(
            f"session -> sleep reason={reason}; raw={_truncate(raw, 180)!r}; "
            "KWS wake-word standby only"
        )
        # Play the low dismissal tone before passive listening starts, so it cannot
        # overlap and mask the user's next wake word in a tight loopback test.
        self._play_blocking_tone(self.sleep_tone, "sleep tone")
        self._send({"type": "sleep", "reason": reason})
        self._enter_listening(detail="sleep")

    # ------------------------------------------------------------ active session
    def _enter_session(
        self,
        detail: str = "waiting_for_over",
        pending_audio: list[Any] | None = None,
        settling: float = 0.05,
        preserve_queued: bool = False,
    ) -> None:
        """Enter/restart active dialogue mode (no wake word needed; every utterance ends with over)."""
        self._listen_pending = False
        self._listen_mode_pending = None
        self._reset_audio_buffer()
        if not preserve_queued:
            self._flush_audio()
        self._reset_session_vars(pending_audio)
        now = time.monotonic()
        self.settle_until = now + max(0.0, float(settling))
        self._session_wait_origin = self.settle_until
        self._session_last_chunk_at = now
        self.state = "session"
        self._send({"type": "status", "state": "session", "detail": detail})
        _debug(
            f"state -> session ({detail}; pending={self._session_audio_seconds:.2f}s; "
            f"over_silence={self.args.over_silence:.2f}s; idle_timeout={self.args.session_idle_timeout:.1f}s)"
        )

    def _append_session_audio(self, chunks: list[Any]) -> None:
        for chunk in chunks:
            if chunk is None or not chunk.size:
                continue
            self._session_audio.append(chunk)
            self._session_audio_seconds += int(chunk.size) / core.SAMPLE_RATE

    def _handle_session_chunk(self, chunk: Any, now: float) -> None:
        if self.state != "session":
            return
        self._session_last_chunk_at = now
        frames = core.frame_rms(chunk)
        self._adapt_noise(frames)
        flags = frames >= self._threshold
        # Require at least two loud 20 ms frames in this 100 ms chunk to start
        # an utterance (rejects isolated clicks while still accepting quiet speech).
        any_speech = int(np.count_nonzero(flags)) >= 2

        if not self._session_speech_active:
            self._session_pre_ring.append(chunk.copy())
            if not any_speech:
                return
            self._session_speech_active = True
            self._append_session_audio(list(self._session_pre_ring))
            self._session_pre_ring.clear()
            trailing = 0.0
        else:
            self._append_session_audio([chunk.copy()])
            trailing = self._session_trailing

        for flag in flags:
            if bool(flag):
                self._session_last_speech_at = now
                trailing = 0.0
            else:
                trailing += core.FRAME_SECONDS
        self._session_trailing = trailing

        if self._session_trailing >= self.args.over_silence:
            self._finalize_session_checkpoint("trailing_silence")
        elif self._session_audio_seconds >= self.args.max_utterance_seconds:
            self._finalize_session_checkpoint("max_utterance")

    def _finalize_session_checkpoint(self, reason: str) -> None:
        """Transcribe accumulated active-session audio; submit only when a trailing over is present."""
        if self.state != "session":
            return
        audio_parts = [c for c in self._session_audio if c is not None and c.size]
        audio = (
            np.concatenate(audio_parts).astype(np.float32, copy=False)
            if audio_parts
            else np.empty(0, dtype=np.float32)
        )
        audio_seconds = audio.size / core.SAMPLE_RATE
        self.state = "processing"
        self._reset_audio_buffer()
        self._flush_audio()
        self._cancel_cue()
        _debug(
            f"session checkpoint ({reason}): audio={audio_seconds:.2f}s; "
            "running SenseVoice to check for trailing over"
        )
        try:
            raw = self._recognize(audio, "session").strip()
        except Exception as exc:
            _log_error(f"SenseVoice decode failed (session): {type(exc).__name__}: {exc}")
            self._error(f"asr_failed: {type(exc).__name__}: {_truncate(exc, 180)}")
            self._enter_session(detail="asr_failed")
            return

        parsed = core.parse_utterance(raw, self.wake_syllables)
        if parsed.sleep:
            _debug(f"dismiss command validated in session (raw={_truncate(raw, 180)!r})")
            self._go_to_sleep("dismissed", raw)
            return
        if parsed.had_over:
            if parsed.content:
                self._emit_query(parsed.content, raw, "followup", "query_followup")
            else:
                _debug(f"over without content (raw={_truncate(raw, 180)!r})")
                self._error("empty_utterance: over 前没有识别到内容，请重新说")
                self._start_prompt_tone()
            return
        if reason.startswith("max_utterance") or audio_seconds >= self.args.max_utterance_seconds - 0.05:
            _debug(f"utterance too long without over ({audio_seconds:.2f}s); discard and re-prompt")
            self._error("over_timeout: 没有听到结束词 over，请重新说")
            self._start_prompt_tone()
            return
        _debug(
            f"no trailing over yet (raw={_truncate(raw, 220)!r}); keep audio and wait for over"
        )
        self._enter_session(
            detail="waiting_for_over",
            pending_audio=audio_parts,
            settling=0.0,
            preserve_queued=True,
        )

    # --------------------------------------------------------------- main loop
    def _send(self, event: dict[str, Any]) -> bool:
        ok = self.writer.send(event)
        if not ok:
            self._shutdown = True
        return ok

    def _error(self, message: str, fatal: bool = False) -> None:
        self._send({"type": "error", "message": message, "fatal": bool(fatal)})

    def _tick(self, now: float) -> None:
        """处理音频回调偶发停顿时的端点看门狗；正常连续音频由逐块计数收尾。"""
        if self.state == "awake":
            no_chunk_for = now - self._awake_last_chunk_at
            if no_chunk_for < 0.15:
                return
            if not self._awake_speech_seen:
                if now - self._awake_hit_wall >= 0.95:
                    self._finalize_awake("silence_watchdog")
            else:
                if self._awake_last_speech_at is not None and now - self._awake_last_speech_at >= 0.8:
                    self._finalize_awake("trailing_silence_watchdog")
                elif now - self._awake_hit_wall >= 12.0:
                    self._finalize_awake("max_duration_watchdog")
        elif self.state == "session" and now >= self.settle_until:
            no_chunk_for = now - self._session_last_chunk_at
            if self._session_speech_active:
                if no_chunk_for < 0.15:
                    return
                if (
                    self._session_last_speech_at is not None
                    and now - self._session_last_speech_at >= self.args.over_silence
                ):
                    self._finalize_session_checkpoint("trailing_silence_watchdog")
                elif self._session_audio_seconds >= self.args.max_utterance_seconds:
                    self._finalize_session_checkpoint("max_utterance_watchdog")
            elif now - self._session_wait_origin >= self.args.session_idle_timeout:
                _debug(
                    f"session idle timeout ({self.args.session_idle_timeout:.1f}s); "
                    "return to wake-word-only standby"
                )
                self._go_to_sleep("idle_timeout")

    def _handle_item(self, item: tuple[Any, ...]) -> None:
        tag = item[0]
        if tag == "cmd":
            self._handle_command(item[1])
        elif tag == "bad_line":
            self._error(str(item[1]))
        elif tag == "play_done":
            _, generation, playback_id, kind, ok, error = item
            self._on_play_done(generation, playback_id, kind, bool(ok), error)
        elif tag == "eof":
            _debug("stdin EOF; shutting down")
            self._shutdown = True

    def run(self) -> None:
        while not self._shutdown and not self.writer.closed:
            self._tick(time.monotonic())
            if self._shutdown:
                break
            try:
                item = self.inbox.get(timeout=0.02)
            except queue.Empty:
                item = None
            if item is not None:
                self._handle_item(item)
                for _ in range(64):
                    if self._shutdown:
                        break
                    try:
                        pending = self.inbox.get_nowait()
                    except queue.Empty:
                        break
                    self._handle_item(pending)
            if self._shutdown:
                break
            self._drain_audio(time.monotonic())

    def _enqueue_stdin_line(self, raw: bytes) -> None:
        try:
            line = raw.decode("utf-8-sig").strip()
        except UnicodeDecodeError as exc:
            self.inbox.put(("bad_line", f"invalid_utf8: {_truncate(exc, 160)}"))
            return
        if not line:
            return
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            self.inbox.put(
                (
                    "bad_line",
                    f"invalid_json: {exc.msg} (line {exc.lineno} col {exc.colno})",
                )
            )
            return
        if not isinstance(obj, dict):
            self.inbox.put(("bad_line", "invalid_command: expected a JSON object"))
            return
        self.inbox.put(("cmd", obj))

    def _stdin_loop(self) -> None:
        # 直接用 os.read(fd 0)，不用 sys.stdin.buffer.readline：
        # 后者在守护线程阻塞时会持有 BufferedReader 锁，导致解释器退出时
        # 出现 “_enter_buffered_busy ... daemon threads” 致命错误。
        try:
            fd = sys.stdin.fileno()
            pending = bytearray()
            while not self._stdin_stop.is_set():
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                pending.extend(chunk)
                while True:
                    newline = pending.find(b"\n")
                    if newline < 0:
                        break
                    raw = bytes(pending[:newline])
                    del pending[: newline + 1]
                    self._enqueue_stdin_line(raw)
            if pending.strip() and not self._stdin_stop.is_set():
                self._enqueue_stdin_line(bytes(pending))
        except Exception as exc:
            if not self._stdin_stop.is_set():
                self.inbox.put(("bad_line", f"stdin_read_error: {_truncate(exc, 160)}"))
        finally:
            if not self._stdin_stop.is_set():
                self.inbox.put(("eof",))

    # ---------------------------------------------------------------- commands
    def _handle_command(self, msg: dict[str, Any]) -> None:
        ctype = msg.get("type")
        if ctype == "speak":
            self._cmd_speak(msg)
        elif ctype == "say":
            self._cmd_say(msg)
        elif ctype == "mute":
            self._cmd_mute(msg)
        elif ctype == "listen":
            self._cmd_listen(msg)
        elif ctype == "shutdown":
            _debug("shutdown command")
            self._shutdown = True
        else:
            self._error(f"unknown_command: {_truncate(ctype, 80)!r}")

    def _valid_playback_id(self, msg: dict[str, Any], command: str) -> str | None:
        pid = msg.get("id")
        if not isinstance(pid, str) or not pid:
            self._error(f"{command}: missing or invalid string id")
            return None
        return pid

    def _reject_playback(self, pid: str, message: str) -> None:
        # 已带合法 id 的 speak/say 出错时仍发 speak_done，避免插件永远等这一条。
        self._error(message)
        self._send({"type": "speak_done", "id": pid})

    def _cmd_speak(self, msg: dict[str, Any]) -> None:
        pid = self._valid_playback_id(msg, "speak")
        if pid is None:
            return
        pcm = msg.get("pcm")
        if not isinstance(pcm, str):
            self._reject_playback(pid, "speak: pcm must be a base64 string")
            return
        try:
            raw_pcm = base64.b64decode("".join(pcm.split()), validate=True)
        except (binascii.Error, ValueError, UnicodeEncodeError) as exc:
            self._reject_playback(pid, f"speak: invalid base64 pcm: {_truncate(exc, 120)}")
            return
        if len(raw_pcm) % 2 != 0:
            self._reject_playback(pid, "speak: s16le pcm byte length must be even")
            return
        sample_rate = msg.get("sample_rate", 24000)
        if (
            isinstance(sample_rate, bool)
            or not isinstance(sample_rate, (int, float))
            or int(sample_rate) != sample_rate
            or not (8000 <= int(sample_rate) <= 96000)
        ):
            self._reject_playback(pid, "speak: sample_rate must be an integer in 8000..96000")
            return
        try:
            samples = core.s16le_to_float32(raw_pcm)
        except Exception as exc:
            self._reject_playback(pid, f"speak: cannot decode pcm: {_truncate(exc, 120)}")
            return
        spoken_text = msg.get("spoken_text")
        if not isinstance(spoken_text, str):
            spoken_text = ""
        _debug(
            f"speak id={pid!r}: {samples.size / int(sample_rate):.2f}s, "
            f"sr={int(sample_rate)}, samples={samples.size}"
        )
        self._start_playback(
            kind="speak",
            playback_id=pid,
            payload=(samples, int(sample_rate)),
            detail=f"speak id={pid}",
            text=spoken_text,
        )

    def _cmd_say(self, msg: dict[str, Any]) -> None:
        pid = self._valid_playback_id(msg, "say")
        if pid is None:
            return
        text = msg.get("text")
        if not isinstance(text, str) or not text.strip():
            self._reject_playback(pid, "say: text must be a non-empty string")
            return
        voice = msg.get("voice")
        if not isinstance(voice, str) or not voice.strip():
            voice = "zh-CN"
        _debug(f"say id={pid!r}: text={_truncate(text, 120)!r}, voice={voice!r}")
        self._start_playback(
            kind="say",
            playback_id=pid,
            payload=(text, voice.strip()),
            detail=f"say id={pid}",
            text=text,
        )

    def _cmd_mute(self, msg: dict[str, Any]) -> None:
        reason = msg.get("reason")
        if not isinstance(reason, str):
            reason = ""
        self._listen_pending = False
        self._listen_mode_pending = None
        self._cancel_capture_state()
        self.state = "muted"
        self._send({"type": "status", "state": "muted", "detail": _truncate(reason, 200)})
        _debug(f"mute: {_truncate(reason, 200)!r}; active playback (if any) may finish")

    def _enter_after_listen(self, mode: str, detail: str) -> None:
        if mode == "session":
            self._enter_session(detail=detail, settling=0.18)
        else:
            self._enter_listening(detail=detail)

    def _cmd_listen(self, msg: dict[str, Any]) -> None:
        mode_raw = msg.get("mode")
        if mode_raw is None:
            mode = "wake"
        elif mode_raw in ("wake", "session"):
            mode = str(mode_raw)
        else:
            self._error(f"listen: invalid mode {_truncate(mode_raw, 60)!r}; using wake")
            mode = "wake"
        if self._active_job is not None:
            self._listen_pending = True
            self._listen_mode_pending = mode
            self._cancel_capture_state()
            _debug(f"listen({mode}) requested during active playback; defer until playback done")
            return
        if mode == "session":
            self._enter_session(detail="listen_session", settling=0.18)
        else:
            self._enter_listening(detail="listen")

    # ---------------------------------------------------------------- playback
    def _play_cue(self, name: str, samples: Any) -> None:
        """Play a short non-blocking UI cue without touching the main protocol state."""
        if self.args.no_playback or self._output_idx is None or samples.size == 0:
            return
        stop_event = threading.Event()
        with self._cue_lock:
            if self._cue_stop is not None:
                self._cue_stop.set()
            self._cue_stop = stop_event

        def run() -> None:
            try:
                if not stop_event.is_set():
                    self._play_audio(samples, core.SAMPLE_RATE, stop_event)
            except Exception as exc:
                _debug(f"cue {name} skipped: {type(exc).__name__}: {_truncate(exc, 160)}")

        thread = threading.Thread(target=run, name=f"voice-cue-{name}", daemon=True)
        with self._cue_lock:
            self._cue_threads = [item for item in self._cue_threads if item.is_alive()]
            self._cue_threads.append(thread)
        thread.start()

    def _cancel_cue(self) -> None:
        with self._cue_lock:
            if self._cue_stop is not None:
                self._cue_stop.set()
                self._cue_stop = None

    def _start_playback(
        self,
        kind: str,
        playback_id: str | None,
        payload: Any,
        detail: str,
        text: str = "",
    ) -> None:
        self._cancel_cue()
        old = self._active_job
        if old is not None:
            old.stop_event.set()
            _debug(f"cancel playback generation={old.generation} kind={old.kind} id={old.playback_id!r}")
        self._job_generation += 1
        job = PlaybackJob(
            generation=self._job_generation,
            kind=kind,
            playback_id=playback_id,
            payload=payload,
            stop_event=threading.Event(),
            text=text,
        )
        self._active_job = job
        self._listen_pending = False
        self._cancel_capture_state()
        self.state = "speaking"
        self._send({"type": "status", "state": "speaking", "detail": detail})
        thread = threading.Thread(
            target=self._playback_worker,
            args=(job,),
            name=f"voice-playback-{job.generation}",
            daemon=True,
        )
        job.thread = thread
        thread.start()

    def _playback_worker(self, job: PlaybackJob) -> None:
        try:
            if job.stop_event.is_set():
                return
            if not self.args.no_playback:
                if job.kind == "prompt" or job.kind == "speak":
                    samples, sample_rate = job.payload
                elif job.kind == "say":
                    text, voice = job.payload
                    samples, sample_rate = sapi_synthesize(text, voice, job.stop_event)
                else:
                    raise RuntimeError(f"unknown playback kind: {job.kind}")
                if job.stop_event.is_set():
                    return
                if samples.size > 0:
                    played = self._play_audio(samples, int(sample_rate), job.stop_event)
                    if not played:
                        return
            if job.stop_event.is_set():
                return
            self.inbox.put(
                ("play_done", job.generation, job.playback_id, job.kind, True, None)
            )
        except PlaybackCancelled:
            _debug(f"playback generation={job.generation} cancelled during synthesis")
        except Exception as exc:
            if not job.stop_event.is_set():
                self.inbox.put(
                    (
                        "play_done",
                        job.generation,
                        job.playback_id,
                        job.kind,
                        False,
                        f"{type(exc).__name__}: {_truncate(exc, 480)}",
                    )
                )

    def _write_output(self, samples: Any, sample_rate: int, stop_event: threading.Event) -> bool:
        chunk_frames = max(256, int(sample_rate * 0.05))
        pcm = core.float32_to_s16le(samples)
        step = chunk_frames * 2  # int16 = 2 bytes/frame, mono
        stream = None
        try:
            stream = sd.RawOutputStream(
                device=self._output_idx,
                channels=1,
                samplerate=int(sample_rate),
                dtype="int16",
                blocksize=chunk_frames,
            )
            stream.start()
            for offset in range(0, len(pcm), step):
                if stop_event.is_set():
                    return False
                stream.write(pcm[offset : offset + step])
            return not stop_event.is_set()
        finally:
            if stream is not None:
                if stop_event.is_set():
                    try:
                        stream.abort()
                    except Exception:
                        pass
                else:
                    try:
                        stream.stop()
                    except Exception:
                        pass
                try:
                    stream.close()
                except Exception:
                    pass

    def _play_audio(self, samples: Any, sample_rate: int, stop_event: threading.Event) -> bool:
        if samples.size == 0:
            return True
        if self._output_idx is None:
            raise RuntimeError("没有可用的输出设备")
        with self._output_lock:
            if stop_event.is_set():
                return False
            try:
                ok = self._write_output(samples, int(sample_rate), stop_event)
                _debug(
                    f"playback wrote {samples.size / sample_rate:.2f}s at {sample_rate} Hz; ok={ok}"
                )
                return ok
            except Exception as first_exc:
                if stop_event.is_set():
                    return False
                native_rate = int(
                    round(float(sd.query_devices(self._output_idx)["default_samplerate"]))
                )
                if native_rate <= 0 or native_rate == int(sample_rate):
                    raise
                _warn(
                    f"输出设备不接受 {sample_rate} Hz ({_truncate(first_exc, 160)})，"
                    f"重采样到默认 {native_rate} Hz 重试"
                )
                resampled = core.resample_linear(samples, int(sample_rate), native_rate)
                ok = self._write_output(resampled, native_rate, stop_event)
                _debug(
                    f"playback wrote (resampled) {resampled.size / native_rate:.2f}s at {native_rate} Hz; ok={ok}"
                )
                return ok

    def _on_play_done(
        self,
        generation: int,
        playback_id: str | None,
        kind: str,
        ok: bool,
        error: str | None,
    ) -> None:
        job = self._active_job
        if job is None or generation != job.generation:
            _debug(f"ignore stale playback completion generation={generation}")
            return
        self._active_job = None
        if not ok:
            self._error(f"{kind}_failed: {error or 'unknown playback error'}")
            _debug(f"playback error gen={generation} kind={kind}: {error}")
        if kind in ("speak", "say"):
            if playback_id is not None:
                self._send({"type": "speak_done", "id": playback_id})
            if self._listen_pending:
                mode = self._listen_mode_pending or "wake"
                self._listen_pending = False
                self._listen_mode_pending = None
                self._enter_after_listen(mode, "listen_after_playback")
            elif self.state == "muted":
                _debug("playback finished while muted; staying muted")
            else:
                self.state = "processing"
                self._send(
                    {"type": "status", "state": "processing", "detail": "awaiting_listen"}
                )
            return
        # 提示音播放完成
        if self._listen_pending:
            mode = self._listen_mode_pending or "wake"
            self._listen_pending = False
            self._listen_mode_pending = None
            self._enter_after_listen(mode, "listen_after_prompt")
        elif self.state == "muted":
            _debug("prompt finished while muted; staying muted")
        elif self.state == "speaking":
            # Wake prompt / over-without-content prompt opens (or reopens) the
            # active dialogue session, now waiting for an over-terminated utterance.
            self._enter_session(detail="waiting_for_over", settling=0.20)
        else:
            _debug(f"prompt completion ignored in state={self.state!r}")

    # ----------------------------------------------------------------- cleanup
    def close(self) -> None:
        self._shutdown = True
        self._stdin_stop.set()
        self._cancel_cue()
        with self._cue_lock:
            cue_threads = list(self._cue_threads)
            self._cue_threads.clear()
        for thread in cue_threads:
            if thread is not threading.current_thread():
                thread.join(timeout=1.0)
        job = self._active_job
        self._active_job = None
        if job is not None:
            job.stop_event.set()
            if job.thread is not None and job.thread is not threading.current_thread():
                job.thread.join(timeout=1.2)
        self._safe_close_input()
        self._flush_audio()
        _debug("helper closed")


def main(argv: list[str] | None = None) -> int:
    global _DEBUG
    protocol_fd = _redirect_stdout_to_stderr()
    writer = ProtocolWriter(protocol_fd)
    parser = _build_arg_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        writer.close()
        return int(exc.code) if isinstance(exc.code, int) else 2

    _DEBUG = bool(args.debug or os.environ.get("DAFEIYU_VOICE_DEBUG", "").strip() not in ("", "0", "false", "False"))
    helper: VoiceHelper | None = None
    exit_code = 0
    try:
        _import_runtime()
        helper = VoiceHelper(args, writer)
        helper.start()
        helper.run()
    except KeyboardInterrupt:
        _debug("KeyboardInterrupt; shutting down")
    except BaseException as exc:
        message = f"{type(exc).__name__}: {_truncate(exc, 500)}"
        _log_error(message)
        if _DEBUG:
            traceback.print_exc(file=sys.stderr)
        if not writer.closed:
            writer.send({"type": "error", "message": message, "fatal": True})
        exit_code = 1
    finally:
        if helper is not None:
            try:
                helper.close()
            except Exception as exc:
                _log_error(f"cleanup error: {type(exc).__name__}: {_truncate(exc, 200)}")
        writer.close()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
