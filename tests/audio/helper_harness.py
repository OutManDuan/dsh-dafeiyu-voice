#!/usr/bin/env python3
"""测试用子进程驱动：读取 NDJSON（保留原始行以验证 stdout 纯净）和 stderr。"""
from __future__ import annotations

import json
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
VOICE_DIR = HERE.parents[1]
HELPER = VOICE_DIR / "helper" / "voice_helper.py"
PYTHON = VOICE_DIR / ".venv" / "Scripts" / "python.exe"


def _detect_base_python() -> Path | None:
    """读取 pyvenv.cfg 的 home，找到与 venv 同版本、未继承 Low 标签的基础 Python。"""
    cfg = VOICE_DIR / ".venv" / "pyvenv.cfg"
    try:
        for line in cfg.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key.strip().lower() == "home":
                candidate = Path(value.strip()) / ("python.exe" if sys.platform == "win32" else "python3")
                if candidate.is_file():
                    return candidate
    except OSError:
        pass
    return None


# 本机工作区 ACL 带 Low Mandatory Label，.venv\Scripts\python.exe 启动出来是 Low 完整性，
# Windows SAPI 在 Low 下不可用。需要真实播放 `say` 的测试使用 base Python（Medium）。
BASE_PYTHON = _detect_base_python() or PYTHON


class TimeoutWaiting(RuntimeError):
    pass


class HelperProc:
    def __init__(
        self,
        extra_args: list[str] | None = None,
        *,
        debug: bool = True,
        env_extra: dict[str, str] | None = None,
        python_exe: str | Path | None = None,
    ) -> None:
        executable = Path(python_exe) if python_exe else PYTHON
        if not executable.is_file():
            raise RuntimeError(f"Python executable not found: {executable}")
        args = [str(executable), "-X", "utf8", str(HELPER)]
        if extra_args:
            args.extend(extra_args)
        if debug and "--debug" not in args:
            args.append("--debug")
        env = None
        if env_extra:
            import os

            env = os.environ.copy()
            env.update(env_extra)
        self.started_at = time.monotonic()
        self.proc = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            env=env,
        )
        self.stdout_q: queue.Queue[str] = queue.Queue()
        self.stderr_q: queue.Queue[str] = queue.Queue()
        self.raw_stdout_lines: list[str] = []
        self.events: list[dict[str, Any]] = []
        self.stderr_lines: list[str] = []
        self._lock = threading.Lock()
        self._t_out = threading.Thread(target=self._read_stdout, daemon=True)
        self._t_err = threading.Thread(target=self._read_stderr, daemon=True)
        self._t_out.start()
        self._t_err.start()

    def _read_stdout(self) -> None:
        assert self.proc.stdout is not None
        for raw in self.proc.stdout:
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            with self._lock:
                self.raw_stdout_lines.append(line)
            self.stdout_q.put(line)
        self.stdout_q.put("\x00EOF")

    def _read_stderr(self) -> None:
        assert self.proc.stderr is not None
        for raw in self.proc.stderr:
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            with self._lock:
                self.stderr_lines.append(line)
            self.stderr_q.put(line)
        self.stderr_q.put("\x00EOF")

    def send(self, payload: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        data = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def send_raw(self, data: bytes) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def next_event(self, timeout: float = 5.0) -> dict[str, Any]:
        """读取下一条 stdout 行；必须是合法 JSON 对象（否则抛 AssertionError）。"""
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutWaiting(
                    f"timeout waiting for helper event after {timeout:.1f}s; "
                    f"recent stderr:\n{self.stderr_tail()}"
                )
            try:
                line = self.stdout_q.get(timeout=remaining)
            except queue.Empty as exc:
                raise TimeoutWaiting(
                    f"timeout waiting for helper event after {timeout:.1f}s; "
                    f"recent stderr:\n{self.stderr_tail()}"
                ) from exc
            if line == "\x00EOF":
                raise EOFError(
                    f"helper stdout EOF (exit={self.proc.poll()}); stderr:\n{self.stderr_tail()}"
                )
            try:
                event = json.loads(line)
            except json.JSONDecodeError as exc:
                raise AssertionError(f"non-JSON stdout line: {line!r}") from exc
            if not isinstance(event, dict):
                raise AssertionError(f"stdout JSON is not an object: {line!r}")
            self.events.append(event)
            return event

    def wait_for(
        self,
        predicate: Callable[[dict[str, Any]], bool],
        timeout: float = 10.0,
        *,
        collect: list[dict[str, Any]] | None = None,
        stop_on_error: bool = True,
    ) -> dict[str, Any]:
        """等到满足 predicate 的事件；中间事件存入 collect（若有）。"""
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutWaiting(
                    f"timeout ({timeout:.1f}s) waiting for event; recent events={collect!r}; "
                    f"stderr:\n{self.stderr_tail()}"
                )
            event = self.next_event(remaining)
            if collect is not None:
                collect.append(event)
            if predicate(event):
                return event
            if stop_on_error and event.get("type") == "error" and event.get("fatal"):
                raise AssertionError(f"helper fatal error: {event}")

    def wait_ready(self, timeout: float = 20.0) -> dict[str, Any]:
        return self.wait_for(lambda e: e.get("type") == "ready", timeout)

    def wait_exit(self, timeout: float = 5.0) -> int:
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise TimeoutWaiting(
                f"helper did not exit in {timeout:.1f}s; stderr:\n{self.stderr_tail()}"
            ) from exc

    def stderr_tail(self, n: int = 30) -> str:
        with self._lock:
            lines = list(self.stderr_lines)
        return "\n".join(lines[-n:])

    def stderr_all(self) -> str:
        with self._lock:
            return "\n".join(self.stderr_lines)

    def assert_stdout_pure_json(self) -> None:
        with self._lock:
            lines = list(self.raw_stdout_lines)
        for line in lines:
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                raise AssertionError(f"non-JSON stdout line: {line!r}") from exc
            if not isinstance(obj, dict):
                raise AssertionError(f"stdout line is not a JSON object: {line!r}")

    def _close_pipes(self) -> None:
        for thread in (self._t_out, self._t_err):
            if thread.is_alive():
                thread.join(timeout=1.0)
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass

    def terminate(self) -> None:
        # 先尝试协议退出，再强杀，确保测试不留进程。
        if self.proc.poll() is None:
            try:
                self.send({"type": "shutdown"})
                self.proc.wait(timeout=3.0)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
                try:
                    self.proc.wait(timeout=3.0)
                except Exception:
                    pass
        self._close_pipes()

    def close_stdin(self) -> None:
        if self.proc.stdin is not None:
            try:
                self.proc.stdin.close()
            except Exception:
                pass


def pcm_tone_base64(sample_rate: int, seconds: float, freq: float = 440.0, peak: float = 0.04) -> str:
    """生成 s16le 单声道正弦测试 PCM 的 base64（仅测试协议/播放用，纯标准库）。"""
    import array
    import base64
    import math

    n = int(round(sample_rate * seconds))
    pcm = array.array("h")
    for i in range(n):
        value = int(round(peak * 32767.0 * math.sin(2.0 * math.pi * freq * i / sample_rate)))
        pcm.append(max(-32768, min(32767, value)))
    if sys.byteorder != "little":
        pcm.byteswap()
    return base64.b64encode(pcm.tobytes()).decode("ascii")
