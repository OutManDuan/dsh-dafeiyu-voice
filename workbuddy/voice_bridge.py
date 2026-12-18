#!/usr/bin/env python3
"""「小肥鱼」语音前端 —— WorkBuddy（普通桌面版）独立桥接。

复用 dafeiyu-voice 现有的语音 helper（KWS/ASR/「over」/「退下吧」打断/播报）、
桌面小人（pet/desktop_pet.ps1）和模型；查询通过 WorkBuddy 官方 CLI 的无头模式
（-p / --print）交给 WorkBuddy，再把回复按“1–2 句摘要 + 完整正文”的约定朗读摘要。

使用前：
  1. 在 DSH 中暂时停用 dafeiyu-voice 语音插件（避免两个程序同时监听麦克风）。
  2. WorkBuddy 官方 CLI 需要单独登录一次：运行 `workbuddy/login_cli.ps1`，在出现的
     界面里输入 /login 完成浏览器登录后退出。用 `--check-workbuddy` 可检查是否可用。
  3. 运行 `workbuddy/start_voice.ps1`（或直接 `python workbuddy/voice_bridge.py`）。
     默认唤醒词是「小肥鱼」（与 DSH 版的「大肥鱼」区分开），可用 --keyword 修改。

调试：`--mock-backend` 用本地假回复代替 WorkBuddy CLI，用来验证唤醒/收音/播报链路；
`--no-playback` 透传给语音 helper，不实际出声。
"""
from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from desktop_backend import DesktopCancelled, DesktopError, WorkBuddyDesktopBackend

LOG = logging.getLogger("workbuddy-voice")
REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RUNTIME = Path(__file__).resolve().parent / "runtime"
DEFAULT_WORKSPACE = Path(__file__).resolve().parent / "workspace"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

VOICE_GUIDANCE = """## 语音回答格式
你现在通过桌面语音助手与用户对话，用户主要是在听，不一定看得到文字。请始终用与用户相同的语言回答，并严格按以下格式：
1. 第一段必须是 1–2 句适合朗读的简短口播摘要，直接给出结论或关键信息，尽量不超过约 80 个汉字；不要使用 Markdown 标记、列表、代码、链接或客套话。
2. 空一行后，再给出完整、详细的文字回答，可按正常方式使用标题、列表、代码块等。
语音只会朗读第一段；第一段必须能独立回答用户的问题。"""

MOCK_REPLY = (
    "语音桥接测试成功。\n\n"
    "这是一条模拟的 WorkBuddy 回复，用于验证「小肥鱼」唤醒、语音识别、朗读和状态切换。"
    "真实使用时请先登录 WorkBuddy CLI，然后去掉 --mock-backend。"
)


def _workbuddy_desktop_running() -> bool:
    """Return True if either WorkBuddy desktop main process (ordinary or AI) is alive."""
    try:
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_void_p),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
        if snapshot in (None, wintypes.HANDLE(-1).value):
            return True  # fail-open: don't exit the bridge if the OS query fails
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
                return True
            while True:
                exe = entry.szExeFile.lower()
                if exe in ("workbuddy-app.exe", "workbuddyai-app.exe", "workbuddy ai.exe"):
                    return True
                if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                    break
            return False
        finally:
            kernel32.CloseHandle(snapshot)
    except Exception:  # noqa: BLE001 - fail-open; never kill the assistant on a watcher error
        return True


class Cancelled(Exception):
    """当前对话已被新的唤醒或「退下吧」取消。"""


class BackendError(RuntimeError):
    """WorkBuddy CLI 调用或输出解析失败。"""


def _natural_key(value: str) -> list[Any]:
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", value)]


def discover_node() -> Path | None:
    versions = Path.home() / ".workbuddy" / "binaries" / "node" / "versions"
    candidates = list(versions.glob("*/node.exe"))
    if not candidates:
        return None
    return max(candidates, key=lambda p: _natural_key(p.parent.name))


def discover_workbuddy_cli() -> Path | None:
    # Prefer the full interactive CLI we downloaded for /login QR. It can also run
    # headless (-p) and shares the login saved in workbuddy/cli-home.
    full = REPO_ROOT.parent / "_wb_cli_full" / "codebuddy.exe"
    if full.exists():
        return full
    candidates: list[Path] = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(
            Path(local) / "Programs" / "WorkBuddy" / "resources" / "app.asar.unpacked" / "cli" / "dist" / "codebuddy-lite-wb.mjs"
        )
    for base in (Path(r"D:\app\WorkBuddy"), Path(r"C:\Program Files\WorkBuddy")):
        versions = base / "versions"
        if versions.is_dir():
            candidates.extend(versions.glob("*/resources/app.asar.unpacked/cli/dist/codebuddy-lite-wb.mjs"))
    existing = [p for p in candidates if p.exists()]
    if not existing:
        return None
    return max(existing, key=lambda p: _natural_key(p.parts[-6] if len(p.parts) >= 6 else str(p)))


def discover_base_python() -> str:
    cfg = REPO_ROOT / ".venv" / "pyvenv.cfg"
    if cfg.exists():
        for line in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
            match = re.match(r"\s*home\s*=\s*(.+)", line)
            if match:
                candidate = Path(match.group(1).strip()) / "python.exe"
                if candidate.exists():
                    return str(candidate)
    for candidate in (Path(r"C:\Python313\python.exe"), Path(sys.executable)):
        if candidate.exists():
            return str(candidate)
    return sys.executable


def _extract_text(value: Any, depth: int = 0) -> str:
    if depth > 8:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        parts = [_extract_text(item, depth + 1) for item in value]
        return "\n".join(part for part in parts if part).strip()
    if isinstance(value, dict):
        if value.get("type") == "text" and isinstance(value.get("text"), str):
            return value["text"].strip()
        for key in ("result", "response", "reply", "answer", "output_text"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        for key in ("message", "assistant", "data", "content", "result", "output"):
            if key in value:
                candidate = value[key]
                if isinstance(candidate, (dict, list)):
                    found = _extract_text(candidate, depth + 1)
                    if found:
                        return found
        return ""
    return ""


def parse_cli_stdout(stdout: str, stderr: str = "") -> str:
    text = (stdout or "").strip()
    if not text:
        tail = (stderr or "").strip().splitlines()[-3:]
        raise BackendError("WorkBuddy CLI 没有输出" + ("：" + " | ".join(tail) if tail else ""))
    obj: Any = None
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        first, last = text.find("{"), text.rfind("}")
        if first != -1 and last > first:
            try:
                obj = json.loads(text[first : last + 1])
            except json.JSONDecodeError:
                obj = None
    if isinstance(obj, dict):
        if obj.get("is_error") or obj.get("subtype") in ("error", "error_during_execution"):
            message = _extract_text(obj) or text
            raise BackendError(message[:500])
        extracted = _extract_text(obj)
        if extracted:
            return extracted
        raise BackendError("无法从 WorkBuddy CLI 的 JSON 输出中找到回复文本")
    if isinstance(obj, list):
        # Full CLI --output-format json returns the whole event list:
        # user message (with memory reminder), reasoning, assistant message, result.
        # Never take the first item's text (it is the user's own prompt!).
        for item in reversed(obj):
            if not isinstance(item, dict):
                continue
            if item.get("type") == "result":
                if item.get("is_error") or item.get("subtype") in ("error", "error_during_execution"):
                    message = str(item.get("result") or "").strip() or "WorkBuddy CLI 返回错误"
                    raise BackendError(message[:500])
                result = item.get("result")
                if isinstance(result, str) and result.strip():
                    return result.strip()
            if item.get("role") == "assistant":
                extracted = _extract_text(item)
                if extracted:
                    return extracted
        raise BackendError("无法从 WorkBuddy CLI 的 JSON 事件列表中找到助手回复")
    return text


def _plain_markdown(text: str) -> str:
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"!\[([^\]]*)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"[`*_#>]+", "", text)
    text = re.sub(r"^\s*[-+•]\s*", "", text, flags=re.M)
    return re.sub(r"\s+", " ", text).strip()


def extract_spoken_summary(text: str, limit: int = 120) -> str:
    """Read only the first paragraph (1–2 sentences, up to ``limit`` chars)."""
    blocks = re.split(r"\n\s*\n", (text or "").strip())
    first = next((block for block in blocks if block.strip()), "")
    plain = _plain_markdown(first) or _plain_markdown(text or "")
    if not plain:
        return "WorkBuddy 没有返回可朗读的内容。"
    if len(plain) <= limit:
        return plain
    sentences = re.findall(r"[^。！？!?；;]+[。！？!?；;]?", plain)
    result = ""
    for sentence in sentences[:2]:
        if len(result) + len(sentence) > limit:
            break
        result += sentence
    if result.strip():
        return result.strip()
    return plain[: max(1, limit - 1)].rstrip() + "…"


def build_prompt(text: str, history: list[tuple[str, str]], max_history: int = 3) -> str:
    parts: list[str] = []
    if history:
        parts.append("以下是本次语音对话之前的交流（仅供理解上下文）：")
        for question, answer in history[-max_history:]:
            parts.append("用户：" + question[:600])
            parts.append("助手：" + answer[:900])
        parts.append("")
    parts.append("请回答用户现在通过语音说的这句话：")
    parts.append(text)
    return "\n".join(parts)


def _kill_process_tree(proc: subprocess.Popen[Any]) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
                timeout=8,
            )
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
                pass


def cli_environment(config_dir: Path | None) -> dict[str, str]:
    """Environment for the standalone full CLI, isolated from a WorkBuddy desktop host.

    Plugin MCP servers inherit WorkBuddy desktop env vars such as
    CODEBUDDY_AUTH_FILE_PATH (pointing to the desktop's encrypted credential file)
    and WORKBUDDY_CONFIG_DIR. If left in place the CLI tries the desktop credential
    file instead of the standalone CLI login in workbuddy/cli-home, and returns
    "Authentication required". Strip those host overrides before launching the CLI.
    """
    env = os.environ.copy()
    env.pop("ELECTRON_RUN_AS_NODE", None)
    drop = {
        "CODEBUDDY_CONFIG_DIR",
        "WORKBUDDY_CONFIG_DIR",
        "CODEBUDDY_AUTH_FILE_PATH",
        "WORKBUDDY_AUTH_FILE_PATH",
        "CODEBUDDY_AUTH_SNAPSHOT_PATH",
        "CODEBUDDY_AUTH_TOKEN",
        "WORKBUDDY_AUTH_TOKEN",
        "CODEBUDDY_API_KEY",
        "WORKBUDDY_API_KEY",
        "CODEBUDDY_AUTH_SOURCE",
    }
    for key in list(env):
        if key.upper() in drop:
            env.pop(key, None)
    if config_dir is not None:
        env["CODEBUDDY_CONFIG_DIR"] = str(config_dir)
    return env


class WorkBuddyCLI:
    """One-shot calls to the official WorkBuddy CLI print mode, with history in the prompt."""

    def __init__(
        self,
        *,
        node: Path,
        cli: Path,
        cwd: Path,
        timeout: float = 240.0,
        mock: bool = False,
        mock_delay: float = 0.8,
        allow_tools: bool = False,
        extra_args: list[str] | None = None,
        config_dir: Path | None = None,
    ) -> None:
        self.node = node
        self.cli = cli
        self.cwd = cwd
        self.timeout = timeout
        self.mock = mock
        self.mock_delay = mock_delay
        self.allow_tools = allow_tools
        self.extra_args = list(extra_args or [])
        self.config_dir = config_dir
        self._proc: subprocess.Popen[Any] | None = None
        self._lock = threading.Lock()

    def command(self, prompt: str) -> list[str]:
        base = [str(self.cli)] if self.cli.suffix.lower() == ".exe" else [str(self.node), str(self.cli)]
        cmd = base + [
            "-p", prompt,
            "--output-format",
            "json",
            "--no-session-persistence",
            "--append-system-prompt",
            VOICE_GUIDANCE,
        ]
        if not self.allow_tools:
            cmd += ["--tools", ""]
        return cmd + self.extra_args

    def cancel(self) -> None:
        with self._lock:
            proc = self._proc
        if proc is not None:
            _kill_process_tree(proc)

    def ask(self, text: str, history: list[tuple[str, str]], cancel_event: threading.Event) -> str:
        if self.mock:
            deadline = time.monotonic() + self.mock_delay
            while time.monotonic() < deadline:
                if cancel_event.is_set():
                    raise Cancelled()
                time.sleep(0.05)
            if cancel_event.is_set():
                raise Cancelled()
            return MOCK_REPLY

        env = cli_environment(self.config_dir)
        cmd = self.command(build_prompt(text, history))
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(self.cwd),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                creationflags=CREATE_NO_WINDOW,
            )
        except OSError as exc:
            raise BackendError(f"无法启动 WorkBuddy CLI：{exc}") from exc
        with self._lock:
            self._proc = proc
        if cancel_event.is_set():
            _kill_process_tree(proc)
        try:
            stdout, stderr = proc.communicate(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            _kill_process_tree(proc)
            try:
                proc.communicate(timeout=3)
            except Exception:
                pass
            raise BackendError(f"WorkBuddy CLI 超过 {int(self.timeout)} 秒没有回答")
        finally:
            with self._lock:
                if self._proc is proc:
                    self._proc = None
        if cancel_event.is_set():
            raise Cancelled()
        if proc.returncode != 0:
            tail = " | ".join((stderr or "").strip().splitlines()[-4:])
            raise BackendError(f"WorkBuddy CLI 退出码 {proc.returncode}" + (f"：{tail[:500]}" if tail else ""))
        return parse_cli_stdout(stdout, stderr)


class VoiceBridge:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.runtime = Path(args.runtime_dir).resolve()
        self.runtime.mkdir(parents=True, exist_ok=True)
        self.status_path = self.runtime / "status.json"
        self.log_path = self.runtime / "workbuddy-voice.log"
        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.stop_event = threading.Event()
        self.generation = 0
        self.cancel_event = threading.Event()
        self.helper: subprocess.Popen[Any] | None = None
        self.pet: subprocess.Popen[Any] | None = None
        self.helper_stderr = None
        self.helper_ready = False
        self.state = "starting"
        self.history: list[tuple[str, str]] = []
        self.speak_events: dict[str, threading.Event] = {}
        self.write_lock = threading.Lock()
        if args.mock_backend:
            self.backend = WorkBuddyCLI(
                node=Path(args.node),
                cli=Path(args.workbuddy_cli),
                cwd=Path(args.workspace_dir).resolve(),
                timeout=args.reply_timeout,
                mock=True,
                mock_delay=args.mock_delay,
                allow_tools=args.allow_tools,
                extra_args=args.extra_arg,
                config_dir=Path(args.config_dir),
            )
        elif args.backend == "desktop":
            self.backend = WorkBuddyDesktopBackend(timeout=args.reply_timeout)
        else:
            self.backend = WorkBuddyCLI(
                node=Path(args.node),
                cli=Path(args.workbuddy_cli),
                cwd=Path(args.workspace_dir).resolve(),
                timeout=args.reply_timeout,
                allow_tools=args.allow_tools,
                extra_args=args.extra_arg,
                config_dir=Path(args.config_dir),
            )

    # ---- status file (same schema as the DSH voice plugin) ----
    def set_status(self, state: str, detail: str = "") -> None:
        self.state = state
        payload = {
            "state": state,
            "detail": detail,
            "processing": state == "processing",
            "wakeWord": self.args.keyword,
            "helper": {
                "state": "ready" if self.helper_ready else "starting",
                "ready": self.helper_ready,
                "pid": self.helper.pid if self.helper else None,
            },
            "updatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        tmp = self.status_path.with_suffix(".json.tmp")
        try:
            with self.write_lock:
                tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, self.status_path)
        except OSError as exc:
            LOG.warning("写状态文件失败: %s", exc)
        LOG.info("status -> %s (%s)", state, detail)

    # ---- helper child process ----
    def start_helper(self) -> None:
        args = [self.args.python, "-X", "utf8", self.args.helper, "--models-dir", self.args.models_dir]
        args += ["--keyword", self.args.keyword]
        if self.args.no_playback:
            args.append("--no-playback")
        if self.args.debug_helper:
            args.append("--debug")
        self.helper_stderr = open(self.runtime / "helper.stderr.log", "a", encoding="utf-8")
        env = os.environ.copy()
        env.pop("ELECTRON_RUN_AS_NODE", None)
        self.helper = subprocess.Popen(
            args,
            cwd=str(REPO_ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.helper_stderr,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            creationflags=CREATE_NO_WINDOW,
        )
        threading.Thread(target=self._helper_reader, name="helper-reader", daemon=True).start()
        LOG.info("voice helper started pid=%s", self.helper.pid)

    def _helper_reader(self) -> None:
        assert self.helper is not None and self.helper.stdout is not None
        try:
            for line in self.helper.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    self.events.put(("helper", json.loads(line)))
                except json.JSONDecodeError:
                    LOG.warning("helper 非 JSON 输出: %s", line[:200])
        finally:
            self.events.put(("helper-eof", None))

    def send_helper(self, payload: dict[str, Any]) -> None:
        if self.helper is None or self.helper.stdin is None:
            return
        try:
            self.helper.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self.helper.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            LOG.warning("写入 helper 失败: %s", exc)

    # ---- desktop pet ----
    def start_pet(self) -> None:
        if self.args.no_pet:
            return
        pet_script = Path(self.args.pet_script)
        if not pet_script.exists():
            LOG.warning("找不到桌面小人脚本: %s", pet_script)
            return
        cmd = [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-STA",
            "-WindowStyle",
            "Hidden",
            "-File",
            str(pet_script),
            "-StatusPath",
            str(self.status_path),
            "-PositionFile",
            str(self.runtime / "pet-position.json"),
            "-LogFile",
            str(self.runtime / "pet.log"),
            "-ParentPid",
            str(os.getpid()),
        ]
        try:
            self.pet = subprocess.Popen(cmd, creationflags=CREATE_NO_WINDOW)
            LOG.info("desktop pet started pid=%s", self.pet.pid)
        except OSError as exc:
            LOG.warning("启动桌面小人失败: %s", exc)

    # ---- events ----
    def handle_helper_event(self, event: dict[str, Any]) -> None:
        kind = str(event.get("type") or "")
        if kind == "ready":
            self.helper_ready = True
            self.set_status("listening", "等待唤醒词")
        elif kind == "status":
            state = str(event.get("state") or "")
            detail = str(event.get("detail") or "")
            if state == "listening":
                if detail == "sleep" and self.state == "listening":
                    # _on_sleep already wrote the human-friendly "已退下" detail.
                    return
                self.set_status("listening", detail or "等待唤醒词")
            elif state in ("awake", "session"):
                if self.state not in ("processing", "speaking"):
                    self.set_status("active", detail)
            elif state == "processing":
                if detail == "awaiting_listen":
                    # Reply playback just finished; _say_and_finish already sent
                    # listen(session). Don't flash the mascot back to "工作中".
                    if self.state != "listening":
                        self.set_status("active", "在听 · 说完请带 over")
                else:
                    self.set_status("processing", detail)
            elif state == "speaking":
                # The helper also uses state "speaking" for its short prompt tones
                # (detail=prompt_tone). Our own reply playback sets "speaking"
                # explicitly in _say_and_finish, so don't let a prompt tone make
                # the mascot show "回复中".
                pass
            elif state == "muted":
                self.set_status("muted", detail)
        elif kind == "wake":
            self._begin_session()
        elif kind == "query":
            self._begin_query(event)
        elif kind == "sleep":
            self._on_sleep(str(event.get("reason") or ""))
        elif kind == "speak_done":
            waiter = self.speak_events.get(str(event.get("id") or ""))
            if waiter is not None:
                waiter.set()
        elif kind == "error":
            LOG.warning("helper error: %s", json.dumps(event, ensure_ascii=False)[:400])

    def _cancel_current(self) -> None:
        self.generation += 1
        self.cancel_event.set()
        self.backend.cancel()
        self.cancel_event = threading.Event()

    def _begin_session(self) -> None:
        self._cancel_current()
        self.history = []
        LOG.info("new voice session (generation=%s)", self.generation)
        self.set_status("active", "对话中，请说完带 over")

    def _begin_query(self, event: dict[str, Any]) -> None:
        text = str(event.get("text") or "").strip()
        if not text:
            return
        generation = self.generation
        cancel_event = self.cancel_event
        history = list(self.history)
        self.set_status("processing", "WorkBuddy 正在思考")
        threading.Thread(
            target=self._answer,
            args=(text, generation, history, cancel_event),
            name="workbuddy-query",
            daemon=True,
        ).start()

    def _answer(self, text: str, generation: int, history: list[tuple[str, str]], cancel_event: threading.Event) -> None:
        LOG.info("query: %s", text)
        try:
            reply = self.backend.ask(text, history, cancel_event)
        except (Cancelled, DesktopCancelled):
            return
        except Exception as exc:  # backend error should speak and return to session
            LOG.error("WorkBuddy 回复失败: %s", exc)
            if generation == self.generation and not self.stop_event.is_set():
                self._say_and_finish("WorkBuddy 暂时没有回答上来，请检查电脑上的 WorkBuddy 或网络。", generation)
            return
        if generation != self.generation or self.stop_event.is_set():
            return
        self.history = (history + [(text, reply)])[-3:]
        try:
            (self.runtime / "last_reply.txt").write_text(reply, encoding="utf-8")
        except OSError:
            pass
        summary = extract_spoken_summary(reply)
        LOG.info("reply (%s chars), spoken summary: %s", len(reply), summary)
        self._say_and_finish(summary, generation)

    def _say_and_finish(self, text: str, generation: int) -> None:
        if generation != self.generation or self.stop_event.is_set():
            return
        self.set_status("speaking", "正在朗读 WorkBuddy 的回复")
        say_id = "wb-" + uuid.uuid4().hex[:12]
        waiter = threading.Event()
        with self.write_lock:
            self.speak_events[say_id] = waiter
        self.send_helper({"type": "say", "id": say_id, "text": text})
        while not waiter.wait(timeout=0.1):
            if self.stop_event.is_set() or generation != self.generation:
                break
        with self.write_lock:
            self.speak_events.pop(say_id, None)
        if self.stop_event.is_set() or generation != self.generation:
            return
        self.set_status("active", "在听 · 说完请带 over")
        self.send_helper({"type": "listen", "mode": "session"})

    def _on_sleep(self, reason: str) -> None:
        self._cancel_current()
        self.history = []
        self.set_status("listening", "已退下，等待唤醒词" if reason == "dismissed" else "等待唤醒词")

    # ---- lifecycle ----
    def run(self) -> int:
        logging.basicConfig(
            level=logging.DEBUG if self.args.debug_helper else logging.INFO,
            format="%(asctime)s %(levelname)s %(message)s",
            handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(self.log_path, encoding="utf-8")],
        )
        Path(self.args.workspace_dir).mkdir(parents=True, exist_ok=True)
        self.set_status("starting", "语音助手正在准备")
        try:
            self.start_helper()
            self.start_pet()
            next_watch = time.monotonic() + 2.0
            while not self.stop_event.is_set():
                try:
                    kind, event = self.events.get(timeout=0.2)
                except queue.Empty:
                    kind, event = None, None
                if self.args.watch_workbuddy and time.monotonic() >= next_watch:
                    next_watch = time.monotonic() + 2.5
                    if not _workbuddy_desktop_running():
                        LOG.info("WorkBuddy desktop process exited; stopping voice bridge")
                        break
                if kind is None:
                    continue
                if kind == "helper":
                    self.handle_helper_event(event)
                elif kind == "helper-eof":
                    LOG.error("语音 helper 已退出，详见 %s", self.runtime / "helper.stderr.log")
                    self.set_status("fatal", "语音 helper 已退出，请查看运行日志")
                    return 1
            return 0
        except KeyboardInterrupt:
            return 0
        finally:
            self.close()

    def close(self) -> None:
        self.stop_event.set()
        try:
            self.generation += 1
            self.cancel_event.set()
            self.backend.cancel()
        except Exception:
            pass
        if self.pet is not None and self.pet.poll() is None:
            try:
                self.pet.terminate()
            except Exception:
                pass
        if self.helper is not None and self.helper.poll() is None:
            try:
                self.send_helper({"type": "shutdown"})
                self.helper.wait(timeout=3)
            except Exception:
                try:
                    self.helper.terminate()
                except Exception:
                    pass
        if self.helper_stderr is not None:
            try:
                self.helper_stderr.close()
            except Exception:
                pass
        self.set_status("stopped", "WorkBuddy 语音桥接已停止")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="小肥鱼语音前端 → WorkBuddy（普通桌面版）")
    parser.add_argument("--keyword", default="小肥鱼", help="唤醒词（默认「小肥鱼」，与 DSH 版的「大肥鱼」区分）")
    parser.add_argument("--python", default=discover_base_python(), help="启动语音 helper 的基础 Python（默认从 .venv/pyvenv.cfg 探测）")
    parser.add_argument("--helper", default=str(REPO_ROOT / "helper" / "voice_helper.py"))
    parser.add_argument("--models-dir", default=str(REPO_ROOT / "models"))
    parser.add_argument("--runtime-dir", default=str(DEFAULT_RUNTIME))
    parser.add_argument("--workspace-dir", default=str(DEFAULT_WORKSPACE))
    parser.add_argument("--pet-script", default=str(REPO_ROOT / "pet" / "desktop_pet.ps1"))
    parser.add_argument("--node", default=str(discover_node() or ""))
    parser.add_argument("--workbuddy-cli", default=str(discover_workbuddy_cli() or ""))
    parser.add_argument("--config-dir", default=str(REPO_ROOT / "workbuddy" / "cli-home"), help="WorkBuddy CLI 配置/登录目录")
    parser.add_argument(
        "--backend",
        choices=("desktop", "cli"),
        default="cli",
        help="回答来源：cli=登录后的 WorkBuddy 无头 CLI（默认）；desktop=实验性 UI 自动化后端（需要点击鼠标，不推荐；桌面端请用 WorkBuddy 插件）",
    )
    parser.add_argument("--reply-timeout", type=float, default=240.0)
    parser.add_argument("--extra-arg", action="append", default=[], help="额外传给 WorkBuddy CLI 的参数（可重复）")
    parser.add_argument("--allow-tools", action="store_true", help="允许 WorkBuddy 使用工具（默认关闭，只做问答）")
    parser.add_argument("--no-pet", action="store_true")
    parser.add_argument("--no-playback", action="store_true", help="透传 helper：不实际播放声音（调试协议）")
    parser.add_argument("--debug-helper", action="store_true")
    parser.add_argument("--mock-backend", action="store_true", help="不调用 WorkBuddy；用固定假回复验证语音链路")
    parser.add_argument("--mock-delay", type=float, default=0.8)
    parser.add_argument("--check-workbuddy", action="store_true", help="发送一条最小测试提示，检查当前后端是否可用后退出")
    parser.add_argument("--watch-workbuddy", action="store_true", help="当 WorkBuddy 桌面进程全部退出时自动停止（插件自动启动时使用）")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.check_workbuddy:
        if args.mock_backend:
            print("mock-backend：跳过 WorkBuddy CLI 检查")
            return 0
        if args.backend == "desktop":
            backend = WorkBuddyDesktopBackend(timeout=min(args.reply_timeout, 120.0))
            try:
                answer = backend.check()
                print(answer)
                return 0
            except Exception as exc:  # noqa: BLE001
                print("WorkBuddy 桌面版检查失败：", exc)
                return 1
        if not args.node or not args.workbuddy_cli:
            print("找不到 WorkBuddy CLI 或 Node：请用 --node / --workbuddy-cli 指定。")
            return 2
        Path(args.workspace_dir).mkdir(parents=True, exist_ok=True)
        backend = WorkBuddyCLI(
            node=Path(args.node),
            cli=Path(args.workbuddy_cli),
            cwd=Path(args.workspace_dir),
            timeout=90.0,
            allow_tools=args.allow_tools,
            extra_args=args.extra_arg,
            config_dir=Path(args.config_dir),
        )
        try:
            answer = backend.ask("只回复四个字：测试成功", [], threading.Event())
            print(answer)
            return 0
        except Exception as exc:
            print("WorkBuddy CLI 检查失败：", exc)
            print("请先运行 workbuddy/login_cli.ps1 完成一次 /login 登录。")
            return 1
    if not args.mock_backend and args.backend == "cli" and (not args.node or not args.workbuddy_cli):
        print("找不到 WorkBuddy CLI 或 Node。请用 --node / --workbuddy-cli 指定，或先安装/启动普通 WorkBuddy。")
        return 2
    bridge = VoiceBridge(args)
    return bridge.run()


if __name__ == "__main__":
    raise SystemExit(main())
