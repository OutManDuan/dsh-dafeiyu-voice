#!/usr/bin/env python3
"""小肥鱼语音 WorkBuddy 插件 MCP 服务（stdio，JSON-RPC 2.0）。

不操作鼠标/键盘，不依赖 DSH：作为 WorkBuddy 的本地 MCP 工具运行，启动
现有的语音 helper（唤醒词/ASR/SAPI）与桌宠，按技能驱动的循环把语音输入交给
WorkBuddy 当前对话的 agent，再把 agent 给出的简短摘要朗读出来。

工具：
  xiaofeiyu_listen  等待「小肥鱼」唤醒并接收带 over 的语音提问（阻塞，返回转写）
  xiaofeiyu_speak   朗读本轮口语摘要，并恢复继续监听
  xiaofeiyu_status  查看当前语音服务状态（调试）
"""
from __future__ import annotations

import argparse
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

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPO = Path(os.environ.get("XIAOFEIYU_REPO") or r"D:\dsh-workspace\dafeiyu-voice").resolve()
DEFAULT_PYTHON = Path(os.environ.get("XIAOFEIYU_PYTHON") or r"C:\Python313\python.exe")
WAKE_WORD = "小肥鱼"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LISTEN_TIMEOUT_DEFAULT = float(os.environ.get("XIAOFEIYU_LISTEN_TIMEOUT", "540"))
SPEAK_TIMEOUT_DEFAULT = float(os.environ.get("XIAOFEIYU_SPEAK_TIMEOUT", "180"))
LOG = logging.getLogger("xiaofeiyu-mcp")


class VoiceError(RuntimeError):
    """语音工具调用失败（返回给 agent 的 isError 结果）。"""


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _discover_python(repo: Path) -> Path:
    if DEFAULT_PYTHON.exists():
        return DEFAULT_PYTHON
    cfg = repo / ".venv" / "pyvenv.cfg"
    if cfg.exists():
        for line in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"\s*home\s*=\s*(.+)", line)
            if m:
                p = Path(m.group(1).strip()) / "python.exe"
                if p.exists():
                    return p
    return Path(sys.executable)


def _auto_pid_file(repo: Path) -> Path:
    return Path(repo) / "workbuddy" / "runtime" / "auto-bridge.pid"


def _pid_alive(pid: int) -> bool:
    """Cheap Windows liveness check for a pid (no process reaping)."""
    if pid <= 0:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        return False


def _auto_bridge_pid(repo: Path) -> int:
    try:
        raw = _auto_pid_file(repo).read_text(encoding="ascii").strip()
        pid = int(raw)
    except Exception:  # noqa: BLE001
        return 0
    return pid if _pid_alive(pid) else 0


def stop_auto_bridge(repo: Path) -> None:
    """Stop the detached voice bridge (launched by the connector probe) before taking over the mic."""
    pid = _auto_bridge_pid(repo)
    path = _auto_pid_file(repo)
    if pid:
        LOG.info("stopping auto voice bridge pid=%s", pid)
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=8, creationflags=CREATE_NO_WINDOW)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("stop auto bridge failed: %s", exc)
        time.sleep(0.4)
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def launch_auto_bridge(repo: Path, python: Path) -> None:
    """Start the ordinary voice bridge (CLI backend) in the background.

    WorkBuddy auto-probes enabled local connectors at app startup; this gives us a
    launch hook without DSH or UI automation. The bridge is detached so it survives
    the probe connection closing, and it exits when WorkBuddy desktop exits
    (voice_bridge --watch-workbuddy).
    """
    if os.environ.get("XIAOFEIYU_AUTO_VOICE", "1").lower() in ("0", "false", "off", "no"):
        return
    if _auto_bridge_pid(repo):
        LOG.info("auto voice bridge already running pid=%s", _auto_bridge_pid(repo))
        return
    runtime = Path(repo) / "workbuddy" / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    bridge = Path(repo) / "workbuddy" / "voice_bridge.py"
    if not bridge.exists():
        LOG.warning("auto voice bridge script missing: %s", bridge)
        return
    env = os.environ.copy()
    env.pop("ELECTRON_RUN_AS_NODE", None)
    cmd = [str(python), "-X", "utf8", str(bridge), "--backend", "cli", "--watch-workbuddy"]
    try:
        out = open(runtime / "auto-bridge.stdout.log", "a", encoding="utf-8")
        err = open(runtime / "auto-bridge.stderr.log", "a", encoding="utf-8")
    except OSError as exc:
        LOG.warning("cannot open auto bridge logs: %s", exc)
        return
    flags_base = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    flags_breakaway = flags_base | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
    proc = None
    for flags in (flags_breakaway, flags_base, 0):
        try:
            proc = subprocess.Popen(cmd, cwd=str(repo), env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err, creationflags=flags, close_fds=True)
            break
        except OSError as exc:
            LOG.warning("auto bridge spawn with flags %s failed: %s", flags, exc)
    if proc is None:
        return
    try:
        _auto_pid_file(repo).write_text(str(proc.pid), encoding="ascii")
    except OSError:
        pass
    LOG.info("auto voice bridge launched pid=%s", proc.pid)


class VoiceService:
    """持有 helper 与桌宠进程，并在 MCP 工具调用之间维持状态。"""

    def __init__(self, repo: Path, python: Path | None = None, wake_word: str = WAKE_WORD) -> None:
        self.repo = Path(repo).resolve()
        self.python = Path(python) if python else _discover_python(self.repo)
        self.wake_word = wake_word
        self.runtime = self.repo / "workbuddy" / "runtime"
        self.runtime.mkdir(parents=True, exist_ok=True)
        self.status_path = self.runtime / "status.json"
        self.helper_script = self.repo / "helper" / "voice_helper.py"
        self.models_dir = self.repo / "models"
        self.pet_script = self.repo / "pet" / "desktop_pet.ps1"
        self.helper: subprocess.Popen[Any] | None = None
        self.pet: subprocess.Popen[Any] | None = None
        self.helper_stderr = None
        self.events: queue.Queue[dict[str, Any]] = queue.Queue()
        self.ready = False
        self.state = "stopped"
        self.helper_ready = threading.Event()
        self.need_listen_after_query = False
        self._lock_file = None
        self._reader_thread: threading.Thread | None = None
        self._pending: list[dict[str, Any]] = []
        self._say_seq = 0

    # ---- status file for the desktop pet ----
    def set_status(self, state: str, detail: str = "") -> None:
        self.state = state
        payload = {
            "state": state,
            "detail": detail,
            "processing": state == "processing",
            "wakeWord": self.wake_word,
            "helper": {
                "state": "ready" if self.ready else "starting",
                "ready": self.ready,
                "pid": self.helper.pid if self.helper else None,
            },
            "updatedAt": _now(),
        }
        try:
            tmp = self.status_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.status_path)
        except OSError as exc:
            LOG.warning("write status failed: %s", exc)
        LOG.info("status -> %s (%s)", state, detail)

    # ---- single active voice session lock ----
    def _acquire_lock(self) -> None:
        if self._lock_file is not None:
            return
        path = self.runtime / "mcp-voice.lock"
        try:
            fh = open(path, "a+b")
            try:
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            except Exception:
                fh.close()
                raise
            fh.seek(0)
            fh.truncate()
            fh.write(str(os.getpid()).encode("ascii"))
            fh.flush()
            self._lock_file = fh
        except Exception as exc:  # noqa: BLE001
            raise VoiceError("小肥鱼语音已在另一个对话中运行，请先在那里说“退下吧”或关闭该语音会话") from exc

    def _release_lock(self) -> None:
        fh = self._lock_file
        self._lock_file = None
        if fh is not None:
            try:
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except Exception:  # noqa: BLE001
                pass
            try:
                fh.close()
            except Exception:  # noqa: BLE001
                pass

    # ---- child processes ----
    def _start_helper(self) -> None:
        if self.helper is not None and self.helper.poll() is None:
            return
        self._acquire_lock()
        if not self.helper_script.exists():
            raise VoiceError(f"找不到语音 helper：{self.helper_script}")
        args = [
            str(self.python),
            "-X",
            "utf8",
            str(self.helper_script),
            "--models-dir",
            str(self.models_dir),
            "--keyword",
            self.wake_word,
        ]
        env = os.environ.copy()
        env.pop("ELECTRON_RUN_AS_NODE", None)
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            self.helper_stderr = open(self.runtime / "mcp-helper.stderr.log", "a", encoding="utf-8")
            self.helper = subprocess.Popen(
                args,
                cwd=str(self.repo),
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
        except OSError as exc:
            self._release_lock()
            raise VoiceError(f"启动语音 helper 失败：{exc}") from exc
        self.ready = False
        self.helper_ready.clear()
        self._reader_thread = threading.Thread(target=self._helper_reader, name="xiaofeiyu-helper-reader", daemon=True)
        self._reader_thread.start()
        LOG.info("voice helper started pid=%s", self.helper.pid)
        self.set_status("starting", "语音助手正在准备")

    def _helper_reader(self) -> None:
        assert self.helper is not None and self.helper.stdout is not None
        try:
            for line in self.helper.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    LOG.warning("helper non-JSON output: %s", line[:200])
                    continue
                if isinstance(event, dict):
                    self.events.put(event)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("helper reader ended: %s", exc)
        finally:
            self.events.put({"type": "_eof"})

    def _start_pet(self) -> None:
        if self.pet is not None and self.pet.poll() is None:
            return
        if not self.pet_script.exists():
            LOG.warning("pet script not found: %s", self.pet_script)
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
            str(self.pet_script),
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
            self.pet = subprocess.Popen(cmd, creationflags=CREATE_NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            LOG.info("desktop pet started pid=%s", self.pet.pid)
        except OSError as exc:
            LOG.warning("start pet failed: %s", exc)

    def _send_helper(self, payload: dict[str, Any]) -> None:
        if self.helper is None or self.helper.stdin is None or self.helper.poll() is not None:
            raise VoiceError("语音 helper 不在运行")
        try:
            self.helper.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self.helper.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            raise VoiceError(f"写入语音 helper 失败：{exc}") from exc

    def ensure_started(self) -> None:
        if self.helper is not None and self.helper.poll() is not None:
            LOG.warning("helper died; restarting")
            self._drop_children()
        if self.helper is None:
            self._start_helper()
            self._start_pet()

    def _drop_children(self) -> None:
        helper, pet, err = self.helper, self.pet, self.helper_stderr
        self.helper = None
        self.pet = None
        self.helper_stderr = None
        self.ready = False
        self.helper_ready.clear()
        self.events = queue.Queue()
        if helper is not None and helper.poll() is None:
            try:
                helper.terminate()
                helper.wait(timeout=2)
            except Exception:  # noqa: BLE001
                try:
                    helper.kill()
                except Exception:  # noqa: BLE001
                    pass
        if pet is not None and pet.poll() is None:
            try:
                pet.terminate()
            except Exception:  # noqa: BLE001
                pass
        if err is not None:
            try:
                err.close()
            except Exception:  # noqa: BLE001
                pass
        self._release_lock()

    def stop_session(self, detail: str = "已退下，等待唤醒词") -> None:
        return_to_auto = detail == "已退下，等待唤醒词"
        self._drop_children()
        self.set_status("stopped", detail)
        if return_to_auto:
            # After an in-chat voice session or a dismiss, make the plugin's
            # always-available background voice loop listen again; the user can
            # just say 小肥鱼 without sending another trigger message.
            launch_auto_bridge(self.repo, self.python)

    # ---- event handling ----
    def _apply_status(self, event: dict[str, Any]) -> str:
        kind = str(event.get("type") or "")
        if kind == "ready":
            self.ready = True
            self.helper_ready.set()
            self.set_status("listening", "等待唤醒词")
        elif kind == "wake":
            self.set_status("active", "对话中，请说完带 over")
        elif kind == "sleep":
            self.set_status("listening", "已退下，等待唤醒词" if event.get("reason") == "dismissed" else "等待唤醒词")
        elif kind == "status":
            state = str(event.get("state") or "")
            detail = str(event.get("detail") or "")
            if state == "listening":
                if detail == "sleep" and self.state == "listening":
                    pass
                elif self.state not in ("processing", "speaking"):
                    self.set_status("listening", detail or "等待唤醒词")
            elif state in ("awake", "session"):
                if self.state not in ("processing", "speaking"):
                    self.set_status("active", detail)
            elif state == "processing":
                if detail == "awaiting_listen":
                    if self.state in ("starting", "listening", "active"):
                        self.set_status("active", "在听 · 说完请带 over")
                elif self.state != "speaking":
                    # 朗读摘要期间 helper 仍可能上报 processing/query_followup；
                    # 不能让桌宠状态从“回复中”被瞬间覆盖掉。
                    self.set_status("processing", detail)
            elif state == "speaking":
                # helper uses speaking/prompt_tone for its own short prompt tones; ignore
                pass
            elif state == "muted":
                self.set_status("muted", detail)
        elif kind == "error":
            LOG.warning("helper error: %s", json.dumps(event, ensure_ascii=False)[:400])
        return kind

    def _next_event(self, deadline: float, timeout_msg: str = "等待语音超时") -> dict[str, Any] | None:
        if self._pending:
            return self._pending.pop(0)
        while True:
            if time.monotonic() >= deadline:
                return None
            try:
                event = self.events.get(timeout=0.2)
            except queue.Empty:
                if self.helper is not None and self.helper.poll() is not None:
                    raise VoiceError(f"语音 helper 已退出，请查看 {self.runtime / 'mcp-helper.stderr.log'}")
                continue
            if event.get("type") == "_eof":
                raise VoiceError(f"语音 helper 已退出，请查看 {self.runtime / 'mcp-helper.stderr.log'}")
            self._apply_status(event)
            return event

    def _wait_ready_or_query(self, deadline: float) -> dict[str, Any] | None:
        while True:
            event = self._next_event(deadline)
            if event is None:
                return None
            kind = event.get("type")
            if kind == "ready":
                continue
            if kind in ("query", "sleep"):
                return event
            if kind == "status" and str(event.get("state")) == "listening" and str(event.get("detail")) == "sleep":
                return {"type": "sleep", "reason": "dismissed"}
            # wake / status / speak_done etc are applied; keep waiting for query

    # ---- tool methods ----
    def listen(self, timeout: float | None = None) -> str:
        if timeout is None:
            timeout = LISTEN_TIMEOUT_DEFAULT
        timeout = max(5.0, min(1800.0, float(timeout)))
        stop_auto_bridge(self.repo)
        self.ensure_started()
        if self.need_listen_after_query:
            self._send_helper({"type": "listen", "mode": "session"})
            self.need_listen_after_query = False
            self.set_status("active", "在听 · 说完请带 over")
        # If a speech result is still waiting for the next listen command, the helper
        # was already re-armed by speak(); otherwise just wait.
        deadline = time.monotonic() + timeout
        event = self._wait_ready_or_query(deadline)
        if event is None:
            self.stop_session("语音已超时停止")
            return "XIAOFEIYU:TIMEOUT 暂时没有听到新的语音提问（已停止监听以释放麦克风）。"
        kind = event.get("type")
        if kind == "query":
            text = str(event.get("text") or "").strip()
            if not text:
                return "XIAOFEIYU:TIMEOUT 没有识别到有效语音，请再试一次。"
            self.need_listen_after_query = True
            self.set_status("processing", "WorkBuddy 正在思考")
            LOG.info("voice query received (%s chars)", len(text))
            return f"小肥鱼语音转写（用户提问）：{text}"
        # sleep/dismissed
        self.need_listen_after_query = False
        self.stop_session("已退下，等待唤醒词")
        return "XIAOFEIYU:DISMISSED 小肥鱼已退下。请不要继续调用语音工具，简短告知用户已退下即可。"

    def speak(self, text: str) -> str:
        text = (text or "").strip()
        if not text:
            raise VoiceError("xiaofeiyu_speak 需要非空 text（1–2 句口语摘要）")
        if len(text) > 600:
            text = text[:600].rstrip() + "…"
        stop_auto_bridge(self.repo)
        self.ensure_started()
        if self.helper is None or self.helper.poll() is not None:
            raise VoiceError("语音 helper 不在运行")
        say_id = f"mcp-{self._say_seq}-{uuid.uuid4().hex[:6]}"
        self._say_seq += 1
        self.set_status("speaking", "正在朗读 WorkBuddy 的回复")
        self._send_helper({"type": "say", "id": say_id, "text": text})
        deadline = time.monotonic() + SPEAK_TIMEOUT_DEFAULT
        while True:
            event = self._next_event(deadline)
            if event is None:
                raise VoiceError("朗读超时，请检查扬声器或语音 helper")
            kind = event.get("type")
            if kind == "speak_done" and str(event.get("id") or "") == say_id:
                break
            if kind == "sleep" or (kind == "status" and event.get("state") == "listening" and event.get("detail") == "sleep"):
                self.need_listen_after_query = False
                self.stop_session("已退下，等待唤醒词")
                return "XIAOFEIYU:DISMISSED 小肥鱼已退下。请不要继续调用语音工具，简短告知用户已退下即可。"
            if kind == "query":
                # user spoke a new question while summary was playing; keep it for next listen
                self._pending.append(event)
        self.need_listen_after_query = False
        self._send_helper({"type": "listen", "mode": "session"})
        self.set_status("active", "在听 · 说完请带 over")
        return "摘要已朗读完毕，小肥鱼已进入下一轮监听。请立即调用 xiaofeiyu_listen 继续听下一句。"

    def status(self) -> str:
        return json.dumps(
            {
                "state": self.state,
                "wakeWord": self.wake_word,
                "helperReady": self.ready,
                "helperAlive": bool(self.helper and self.helper.poll() is None),
                "petAlive": bool(self.pet and self.pet.poll() is None),
                "autoBridgePid": _auto_bridge_pid(self.repo) or None,
                "queuedEvents": self.events.qsize(),
                "listenTimeoutSeconds": LISTEN_TIMEOUT_DEFAULT,
            },
            ensure_ascii=False,
        )


TOOLS = [
    {
        "name": "xiaofeiyu_listen",
        "description": (
            "小肥鱼语音助手：开始/继续等待语音。会启动本机麦克风、唤醒词和桌宠，并阻塞等待用户说“小肥鱼”唤醒、"
            "带 over 说完问题；返回语音转写文本。若用户说“退下吧”，返回 XIAOFEIYU:DISMISSED。"
            " Voice assistant: start or continue listening for the wake word and a question ending with 'over'; "
            "blocks until transcription or dismissal."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "timeout_seconds": {
                    "type": "number",
                    "description": "可选：本次等待秒数（5–1800，默认 540）。通常不需要传。",
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "xiaofeiyu_speak",
        "description": (
            "小肥鱼语音助手：朗读本轮回答的 1–2 句简短口语摘要；朗读完成后自动恢复麦克风继续听下一句。"
            "只传要朗读的摘要，不要传完整正文/代码/链接。"
            " Speak a 1–2 sentence spoken summary; after playback it re-arms listening for the next question."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "要朗读的 1–2 句简短口语摘要（中文或英文，无 Markdown）"}
            },
            "required": ["text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "xiaofeiyu_status",
        "description": "查看小肥鱼本地语音服务是否已启动、是否在监听及桌宠状态（调试用）。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
]


class McpServer:
    def __init__(self, service: VoiceService) -> None:
        self.service = service

    @staticmethod
    def _send(message: dict[str, Any]) -> None:
        sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
        sys.stdout.flush()

    @staticmethod
    def _ok(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    @staticmethod
    def _err(request_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}

    def handle(self, msg: dict[str, Any]) -> None:
        method = msg.get("method")
        request_id = msg.get("id")
        is_notification = "id" not in msg
        params = msg.get("params") or {}
        if method == "initialize":
            client_version = str(params.get("protocolVersion") or "2024-11-05")
            self._send(self._ok(request_id, {
                "protocolVersion": client_version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "xiaofeiyu-voice", "version": "1.0.0"},
                "instructions": "小肥鱼本地语音助手：调用 xiaofeiyu_listen 等待唤醒和语音提问，回答后调用 xiaofeiyu_speak 朗读摘要，再立即调用 xiaofeiyu_listen 继续。",
            }))
        elif method == "notifications/initialized":
            return
        elif method == "ping":
            if not is_notification:
                self._send(self._ok(request_id, {}))
        elif method == "tools/list":
            self._send(self._ok(request_id, {"tools": TOOLS}))
        elif method == "resources/list":
            self._send(self._ok(request_id, {"resources": []}))
        elif method == "prompts/list":
            self._send(self._ok(request_id, {"prompts": []}))
        elif method == "tools/call":
            name = str(params.get("name") or "")
            arguments = params.get("arguments") or {}
            if name not in {t["name"] for t in TOOLS}:
                self._send(self._ok(request_id, {"content": [{"type": "text", "text": f"未知工具：{name}"}], "isError": True}))
                return
            try:
                if name == "xiaofeiyu_listen":
                    timeout = arguments.get("timeout_seconds") if isinstance(arguments, dict) else None
                    result = self.service.listen(float(timeout) if timeout is not None else None)
                elif name == "xiaofeiyu_speak":
                    result = self.service.speak(str((arguments or {}).get("text") or ""))
                else:
                    result = self.service.status()
                self._send(self._ok(request_id, {"content": [{"type": "text", "text": result}], "isError": False}))
            except VoiceError as exc:
                LOG.warning("tool %s failed: %s", name, exc)
                self._send(self._ok(request_id, {"content": [{"type": "text", "text": str(exc)}], "isError": True}))
            except Exception as exc:  # noqa: BLE001
                LOG.exception("tool %s unexpected error", name)
                self._send(self._ok(request_id, {"content": [{"type": "text", "text": f"小肥鱼工具内部错误：{exc}"}], "isError": True}))
        else:
            if not is_notification:
                self._send(self._err(request_id, -32601, f"Method not found: {method}"))

    def serve(self) -> int:
        for raw in sys.stdin:
            raw = raw.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                self._send(self._err(None, -32700, "Parse error"))
                continue
            if not isinstance(msg, dict):
                continue
            try:
                self.handle(msg)
            except Exception:  # noqa: BLE001
                LOG.exception("unhandled request error")
        return 0


def _setup_logging(log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.INFO)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="小肥鱼 WorkBuddy 插件 MCP 服务")
    parser.add_argument("--repo", default=str(DEFAULT_REPO))
    parser.add_argument("--python", default=str(DEFAULT_PYTHON))
    parser.add_argument("--wake-word", default=WAKE_WORD)
    args = parser.parse_args(argv)
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    repo = Path(args.repo).resolve()
    _setup_logging(repo / "workbuddy" / "runtime" / "mcp-server.log")
    LOG.info("MCP server started pid=%s repo=%s plugin=%s", os.getpid(), repo, PLUGIN_ROOT)
    service = VoiceService(repo=repo, python=Path(args.python), wake_word=args.wake_word)
    server = McpServer(service)
    launch_auto_bridge(repo, Path(args.python))
    try:
        return server.serve()
    finally:
        LOG.info("MCP server stdin closed; cleanup")
        if service.helper is not None:
            service.stop_session("语音会话已结束")


if __name__ == "__main__":
    raise SystemExit(main())
