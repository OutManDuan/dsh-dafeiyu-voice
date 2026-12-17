"""纯函数音频/文本工具：唤醒词音节匹配、文本清理、重采样、RMS 与提示音。

不包含设备、模型加载或协议 I/O，便于 tests/audio 下的离线测试直接导入。
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata
import wave
from pathlib import Path
from typing import Sequence

import numpy as np
from pypinyin import Style, lazy_pinyin, pinyin

SAMPLE_RATE = 16000
CHUNK_SAMPLES = 1600          # 100 ms
FRAME_SAMPLES = 320           # 20 ms，用于 0.8 s 端点检测
FRAME_SECONDS = FRAME_SAMPLES / SAMPLE_RATE
DEFAULT_WAKE = "大肥鱼"
MAX_LEADING_UNITS = 3         # 唤醒词前最多允许约 3 个音节/词，避免句尾误唤醒
PRE_ROLL_SECONDS = 3.0

_PUNCT_CATEGORIES = ("P", "S", "Z")
_TERMINAL_MARKS = "。．.!！?？"


@dataclass(frozen=True)
class WakeMatch:
    """识别文本中靠近开头的一次唤醒词命中（字符下标左闭右开）。"""

    leading_units: int
    wake_start: int
    wake_end: int


@dataclass(frozen=True)
class UtteranceParse:
    """Parsed active-session utterance with the explicit terminator rules."""

    raw: str
    content: str
    had_over: bool
    wake_match: WakeMatch | None
    sleep: bool


def resample_linear(
    samples: Sequence[float] | np.ndarray,
    src_rate: int,
    dst_rate: int = SAMPLE_RATE,
) -> np.ndarray:
    """线性插值重采样；输入/输出均为一维 float32。"""
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    if x.size == 0 or int(src_rate) == int(dst_rate):
        return x.astype(np.float32, copy=True)
    src_rate = int(src_rate)
    dst_rate = int(dst_rate)
    if src_rate <= 0 or dst_rate <= 0:
        raise ValueError("sample rate must be positive")
    out_len = max(1, int(round(x.size * dst_rate / src_rate)))
    if x.size == 1:
        return np.full(out_len, x[0], dtype=np.float32)
    src_pos = np.arange(x.size, dtype=np.float64)
    dst_pos = np.linspace(0.0, x.size - 1, out_len, dtype=np.float64)
    return np.interp(dst_pos, src_pos, x).astype(np.float32)


def rms(samples: Sequence[float] | np.ndarray) -> float:
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    if x.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))


def frame_rms(
    samples: Sequence[float] | np.ndarray,
    frame_samples: int = FRAME_SAMPLES,
) -> np.ndarray:
    """把音频切成 20 ms 帧并返回每帧 RMS；尾部不足一帧的样本忽略。"""
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    n = x.size // int(frame_samples)
    if n <= 0:
        return np.asarray([rms(x)], dtype=np.float32)
    body = x[: n * frame_samples].reshape(n, frame_samples).astype(np.float64)
    return np.sqrt(np.mean(body * body, axis=1)).astype(np.float32)


def _cjk_syllable(ch: str) -> str | None:
    """返回单个汉字忽略声调后的拼音音节；非汉字/标点返回 None。"""
    parts = lazy_pinyin(ch, style=Style.NORMAL, strict=False)
    syl = (parts[0] if parts else "").strip().lower()
    if not syl:
        return None
    syl = syl.replace("ü", "v").replace("u:", "v")
    if syl == ch.lower() or not re.fullmatch(r"[a-z]+", syl):
        return None
    return syl


def wake_syllables(wake: str) -> list[str]:
    """把中文唤醒词转为无声调音节，例如 大肥鱼 -> ['da', 'fei', 'yu']。"""
    text = unicodedata.normalize("NFKC", wake).strip()
    if not text:
        raise ValueError("唤醒词不能为空")
    result: list[str] = []
    for ch in text:
        if ch.isspace():
            continue
        syl = _cjk_syllable(ch)
        if syl is None:
            raise ValueError(f"唤醒词目前仅支持中文（可含空格），不支持字符: {ch!r}")
        result.append(syl)
    if not result:
        raise ValueError("唤醒词不能为空")
    return result


def _tokens_for_matching(text: str) -> list[tuple[str | None, int]]:
    """构造用于唤醒匹配的 token 序列。

    每个汉字 -> (无调音节, 字符下标)；连续的非中文可见字符（字母/数字）合并为
    一个 (None, 首字符下标) 分隔 token，防止唤醒音节跨过其他实词拼凑命中；
    空白与标点直接忽略。
    """
    tokens: list[tuple[str | None, int]] = []
    in_other_word = False
    for idx, ch in enumerate(text):
        syl = _cjk_syllable(ch)
        if syl is not None:
            tokens.append((syl, idx))
            in_other_word = False
            continue
        cat = unicodedata.category(ch)
        if cat[0] in ("P", "S", "Z") or ch.isspace():
            in_other_word = False
            continue
        if not in_other_word:
            tokens.append((None, idx))
            in_other_word = True
    return tokens


def find_wake(
    text: str,
    wake: str | Sequence[str],
    max_leading_units: int = MAX_LEADING_UNITS,
) -> WakeMatch | None:
    """用无声调音节查找靠近文本开头的唤醒词（兼容同音错字）。

    只接受出现在前 ``max_leading_units`` 个音节/token 内的匹配；出现在句尾或
    中后部的同音词不会命中。返回的字符下标可直接用于切掉唤醒词。
    """
    target = list(wake) if not isinstance(wake, str) else wake_syllables(wake)
    target = [str(s).lower() for s in target]
    if not target:
        return None
    tokens = _tokens_for_matching(text)
    n = len(target)
    for i in range(0, min(len(tokens) - n + 1, max_leading_units + 1)):
        if tokens[i][0] is None:
            continue
        if all(tokens[i + j][0] == target[j] for j in range(n)):
            return WakeMatch(
                leading_units=i,
                wake_start=tokens[i][1],
                wake_end=tokens[i + n - 1][1] + 1,
            )
    return None


def strip_leading_wake(
    text: str,
    wake: str | Sequence[str],
    max_leading_units: int = MAX_LEADING_UNITS,
) -> tuple[str, WakeMatch | None]:
    """若唤醒词位于开头附近，返回唤醒词之后的原始片段与匹配信息。"""
    match = find_wake(text, wake, max_leading_units=max_leading_units)
    if match is None:
        return text, None
    return text[match.wake_end :], match


def clean_query_text(text: str) -> str:
    """清理唤醒词后的片段：去前导标点/空白、多余空格与重复标点，保留问号等句末标点。"""
    if not text:
        return ""
    # 不做 NFKC：需保留中文全角问号/逗号（？，），只归一空白与标点间距。
    s = text.replace("\u3000", " ")
    s = re.sub(r"\s+", " ", s).strip()

    def _strip_leading_junk(value: str) -> str:
        i = 0
        while i < len(value):
            ch = value[i]
            if ch.isspace() or unicodedata.category(ch)[0] in _PUNCT_CATEGORIES:
                i += 1
                continue
            break
        return value[i:].lstrip()

    s = _strip_leading_junk(s)
    # 去掉标点两侧多余空格
    s = re.sub(r"\s*([，。！？；：、,.!?;:…])\s*", r"\1", s)
    # 连续相同标点合并为一个
    s = re.sub(r"([，。！？；：、,.!?;:…])(?:\1)+", r"\1", s)
    s = s.strip()

    # 去掉末尾悬空的分隔符、闭合引号/括号及空白
    while s:
        ch = s[-1]
        if ch.isspace() or ch in "，,、；;：:":
            s = s[:-1].rstrip()
            continue
        cat = unicodedata.category(ch)
        if cat[0] in ("P", "S") and ch not in _TERMINAL_MARKS:
            s = s[:-1].rstrip()
            continue
        break

    # 末尾连续句末标点只留第一个（例如“？！！” -> “？”，“。。。” -> “。”）
    m = re.search(r"[。．.!！?？]+$", s)
    if m and len(m.group(0)) > 1:
        s = s[: m.start()] + m.group(0)[0]
    return s.strip()


_OVER_TRAILING_TRIM = " \t\r\n。．.!！?？,，、;；:：…~～\"'“”‘’）)】]」』》〉"
_OVER_MARKERS = ("over", "欧文", "欧弗", "奥弗", "欧沃", "欧维")
_SLEEP_PHRASES = frozenset({
    "退下",
    "退下吧",
    "先退下吧",
    "你先退下吧",
    "请你退下吧",
    "你可以退下吧",
    "好了退下吧",
    "没事了退下吧",
    "不用了退下吧",
    "退下吧退下",
})
DISMISS_KEYWORD = "退下吧"


def _compact_for_command(text: str) -> str:
    """Lowercase and drop whitespace/punctuation for fixed-phrase command matching."""
    return "".join(
        ch
        for ch in unicodedata.normalize("NFKC", text).casefold()
        if unicodedata.category(ch)[0] not in ("P", "S", "Z") and not ch.isspace()
    )


def strip_over_terminator(text: str) -> tuple[str, bool]:
    """Remove one trailing ``over``/``OVER`` (or common ASR homophone) terminator.

    SenseVoice often writes ``今天天气怎么样？over.`` or ``帮我讲个笑话over。``
    without a space before the English word, so punctuation/whitespace after the
    marker is ignored. A plain ASCII word ending such as ``discover`` is not
    treated as the marker because the character before ``over`` is a Latin letter.
    Returns ``(text_without_marker, found)``.
    """
    raw = str(text or "").rstrip()
    core = raw.rstrip(_OVER_TRAILING_TRIM).rstrip()
    lowered = core.casefold()
    for marker in _OVER_MARKERS:
        if not lowered.endswith(marker):
            continue
        start = len(core) - len(marker)
        if marker == "over" and start > 0:
            before = core[start - 1]
            if before.isascii() and before.isalpha():
                continue
        return core[:start].rstrip(), True
    return raw, False


def is_sleep_command(text: str) -> bool:
    """Whether the complete utterance is the local dismiss command “退下吧”."""
    return _compact_for_command(text) in _SLEEP_PHRASES


def contains_dismiss_phrase(text: str) -> bool:
    """Whether ``text`` contains the three-character interrupt phrase “退下吧”.

    Used by the always-armed dismissal keyword monitor: unlike
    :func:`is_sleep_command` (which still guards the normal session ASR
    checkpoint), the interrupt monitor fires as soon as the phrase appears
    anywhere in the utterance, even if the assistant is busy or speaking.
    """
    return DISMISS_KEYWORD in _compact_for_command(text)


def parse_utterance(raw: str, wake: str | Sequence[str]) -> UtteranceParse:
    """Apply the explicit ``over`` terminator, optional wake prefix and dismiss command.

    * ``had_over`` is true only when a trailing over/OVER marker was present.
    * ``content`` is the cleaned question after removing over and a near-leading wake word.
    * ``sleep`` is true when the remaining complete utterance is the dismiss command.
    """
    text = str(raw or "").strip()
    without_over, had_over = strip_over_terminator(text)
    after_wake, wake_match = strip_leading_wake(without_over, wake)
    content = clean_query_text(after_wake)
    if not has_meaningful_text(content):
        content = ""
    return UtteranceParse(
        raw=text,
        content=content,
        had_over=had_over,
        wake_match=wake_match,
        sleep=is_sleep_command(content),
    )


def has_meaningful_text(text: str) -> bool:
    """是否至少含有一个字母/数字/汉字，而非只有空白或标点。"""
    return any(ch.isalnum() for ch in text)


def split_one_shot(
    raw: str,
    wake: str | Sequence[str],
) -> tuple[WakeMatch | None, str]:
    """拆分一次唤醒识别结果；返回 (开头附近的唤醒匹配, 清洗后的问题)。"""
    raw = raw.strip()
    after, match = strip_leading_wake(raw, wake)
    if match is None:
        return None, ""
    question = clean_query_text(after)
    return match, question if has_meaningful_text(question) else ""


def build_keyword_line(wake: str) -> str:
    """生成 sherpa-onnx KWS 的单条关键词定义（带声调拼音 + @中文）。

    大肥鱼 -> ``d à f éi y ú @大肥鱼``，与 kws-wenetspeech tokens.txt 的
    声母/带调韵母建模单元一致。
    """
    text = unicodedata.normalize("NFKC", wake).strip()
    syllables = wake_syllables(text)
    if not syllables:
        raise ValueError("唤醒词不能为空")
    parts: list[str] = []
    for ch in text:
        if ch.isspace():
            continue
        ini_rows = pinyin(ch, style=Style.INITIALS, strict=False)
        fin_rows = pinyin(ch, style=Style.FINALS_TONE, strict=False)
        ini = (ini_rows[0][0] if ini_rows and ini_rows[0] else "").strip()
        fin = (fin_rows[0][0] if fin_rows and fin_rows[0] else "").strip()
        if not fin:
            raise ValueError(f"无法生成唤醒词拼音: {ch!r}")
        if ini and ini != ch:
            parts.append(ini)
        parts.append(fin)
    if not parts:
        raise ValueError("无法生成唤醒词拼音")
    return " ".join(parts) + " @" + text


def make_prompt_tone(sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    """合成 0.34 s 柔和双音提示音（E5 -> A5），峰值约 -21 dBFS。"""
    sr = int(sample_rate)

    def _note(freq: float, duration: float, peak: float) -> np.ndarray:
        n = max(1, int(round(duration * sr)))
        t = np.arange(n, dtype=np.float64) / sr
        wave_ = peak * np.sin(2.0 * np.pi * freq * t)
        fade_in = max(1, min(n // 2, int(round(0.012 * sr))))
        fade_out = max(1, min(n // 2, int(round(0.035 * sr))))
        env = np.ones(n, dtype=np.float64)
        env[:fade_in] = 0.5 - 0.5 * np.cos(np.linspace(0.0, np.pi, fade_in))
        env[-fade_out:] = 0.5 + 0.5 * np.cos(np.linspace(0.0, np.pi, fade_out))
        return (wave_ * env).astype(np.float32)

    first = _note(659.25, 0.14, 0.075)
    second = _note(880.0, 0.20, 0.085)
    return np.concatenate([first, second]).astype(np.float32)


def _single_soft_note(frequency: float, duration: float, peak: float, sample_rate: int) -> np.ndarray:
    """One short, softly faded sine note used for unobtrusive state cues."""
    sr = int(sample_rate)
    n = max(1, int(round(duration * sr)))
    t = np.arange(n, dtype=np.float64) / sr
    wave_ = peak * np.sin(2.0 * np.pi * frequency * t)
    fade_in = max(1, min(n // 2, int(round(0.012 * sr))))
    fade_out = max(1, min(n // 2, int(round(0.035 * sr))))
    env = np.ones(n, dtype=np.float64)
    env[:fade_in] = 0.5 - 0.5 * np.cos(np.linspace(0.0, np.pi, fade_in))
    env[-fade_out:] = 0.5 + 0.5 * np.cos(np.linspace(0.0, np.pi, fade_out))
    return (wave_ * env).astype(np.float32)


def make_ready_tone(sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    """Soft E5 blip played once when the helper has loaded its models and started listening."""
    return _single_soft_note(659.25, 0.12, 0.055, sample_rate)


def make_ack_tone(sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    """Short A5 blip confirming that a spoken question was captured and handed to DSH."""
    return _single_soft_note(880.0, 0.11, 0.060, sample_rate)


def make_sleep_tone(sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    """Short low G4 blip confirming that the active dialogue was dismissed."""
    return _single_soft_note(392.0, 0.16, 0.050, sample_rate)


def float32_to_s16le(samples: Sequence[float] | np.ndarray) -> bytes:
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    pcm = np.clip(x, -1.0, 1.0) * 32767.0
    return np.rint(pcm).astype("<i2").tobytes()


def s16le_to_float32(raw: bytes | bytearray | memoryview) -> np.ndarray:
    if len(raw) % 2 != 0:
        raise ValueError("s16le byte length must be even")
    pcm = np.frombuffer(raw, dtype="<i2").astype(np.float32)
    return (pcm / 32768.0).astype(np.float32, copy=True)


def load_wav_pcm16(path: str | Path) -> tuple[np.ndarray, int]:
    """读取 16-bit PCM WAV -> (mono float32, sample_rate)。"""
    with wave.open(str(path), "rb") as w:
        channels = w.getnchannels()
        sample_rate = w.getframerate()
        width = w.getsampwidth()
        frames = w.getnframes()
        raw = w.readframes(frames)
    if width != 2:
        raise ValueError(f"仅支持 16-bit PCM WAV，实际 sample width={width}")
    if channels < 1:
        raise ValueError("WAV 没有声道")
    pcm = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        pcm = pcm.reshape(-1, channels).mean(axis=1)
    return pcm.astype(np.float32, copy=True), int(sample_rate)
