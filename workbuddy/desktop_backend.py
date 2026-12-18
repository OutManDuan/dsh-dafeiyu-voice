#!/usr/bin/env python3
"""WorkBuddy 桌面版后端（普通版 WorkBuddy 5.13.x）。

通过 Windows UI Automation 把语音转写发给 WorkBuddy 桌面窗口当前打开的对话，
再读取该对话落盘的 JSONL 事件流获取最终回答。相比 --backend cli：
  - 使用桌面版当前账号与其完整 Agent 能力/技能，不依赖单独登录的 CLI；
  - 回复保留在 WorkBuddy 对话里，可继续在界面里查看；
  - 需要 WorkBuddy 桌面版正在运行且窗口未关闭。

安全/扰动：
  - 发送前若发现输入框有未发送的草稿，会放弃本次注入而不是覆盖用户内容；
  - 不会自动切换或创建其他对话（会发给当前对话；新建任务页则创建新对话）；
  - 等待期间「退下吧」只会让语音助手停止等待，不会强制打断 WorkBuddy 里已经开始的回答。
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

LOG = logging.getLogger("workbuddy-voice.desktop")
REPO_ROOT = Path(__file__).resolve().parent.parent
VENV_SITE = REPO_ROOT / ".venv" / "Lib" / "site-packages"
DEFAULT_PROJECTS = Path.home() / ".workbuddy" / "projects"
TERMINAL_REASONS_ERROR = {"cancelled", "canceled", "interrupted", "error", "failed", "aborted"}


class DesktopCancelled(Exception):
    """当前语音会话已被取消（「退下吧」/新唤醒）。"""


class DesktopError(RuntimeError):
    """WorkBuddy 桌面版不可用或桌面交互失败。"""


def _compact(value: str) -> str:
    return "".join((value or "").replace("\ufeff", "").split())


def _event_user_text(event: dict[str, Any]) -> str:
    content = event.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            str(block.get("text") or "")
            for block in content
            if isinstance(block, dict) and block.get("type") in ("input_text", "text", "user_text")
        ]
        return "\n".join(parts)
    return ""


def _event_assistant_text(event: dict[str, Any]) -> str:
    content = event.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            str(block.get("text") or "")
            for block in content
            if isinstance(block, dict) and block.get("type") in ("output_text", "text")
        ]
        return "\n".join(parts).strip()
    return ""


@dataclass
class DesktopTurnState:
    seen_user: bool = False
    reply: str = ""
    done: bool = False
    stop_reason: str | None = None
    error: str | None = None


def analyze_desktop_events(events: Sequence[dict[str, Any]], prompt: str) -> DesktopTurnState:
    """在本次发送之后追加的事件中，定位我们的用户消息及其最终回答。

    只有看到包含本次 prompt 的 user 消息后才开始收集 assistant；之前 turn 的
    残留事件不会误当回答。终态事件是 WorkBuddy 落盘的 acp-terminal-state。
    """
    needle = _compact(prompt)[:32]
    state = DesktopTurnState()
    for event in events:
        if not isinstance(event, dict):
            continue
        etype = event.get("type")
        role = event.get("role")
        if not state.seen_user:
            if etype == "message" and role == "user":
                text = _event_user_text(event)
                if not needle or needle in _compact(text):
                    state.seen_user = True
                    state.reply = ""
                    state.done = False
                    state.stop_reason = None
                    state.error = None
            continue
        if etype == "message" and role == "assistant":
            status = event.get("status")
            if status in (None, "completed"):
                text = _event_assistant_text(event)
                if text:
                    state.reply = text
        elif etype == "acp-terminal-state":
            state.done = True
            reason = event.get("stopReason") or event.get("stop_reason")
            state.stop_reason = str(reason) if reason is not None else None
            if state.stop_reason in TERMINAL_REASONS_ERROR:
                state.error = f"WorkBuddy 中止了回答（{state.stop_reason}）"
        elif etype == "error" or event.get("is_error") is True:
            state.error = str(event.get("message") or event.get("error") or "WorkBuddy 返回错误")[:500]
    return state


def parse_jsonl_events(text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            events.append(obj)
    return events


def _transcript_paths(projects_dir: Path) -> list[Path]:
    try:
        return list(Path(projects_dir).rglob("*.jsonl"))
    except OSError:
        return []


def transcript_snapshot(projects_dir: Path) -> dict[Path, int]:
    snap: dict[Path, int] = {}
    for p in _transcript_paths(projects_dir):
        try:
            snap[p] = p.stat().st_size
        except OSError:
            pass
    return snap


def wait_for_desktop_reply(
    projects_dir: Path,
    prompt: str,
    before: dict[Path, int],
    timeout: float,
    cancel_event: threading.Event,
    on_poll: Callable[[], None] | None = None,
) -> str:
    """等待刚提交到 WorkBuddy 桌面版的 prompt 落盘并返回最终 assistant 文本。"""
    deadline = time.monotonic() + float(timeout)
    candidate: Path | None = None
    start = 0
    while time.monotonic() < deadline:
        if cancel_event.is_set():
            raise DesktopCancelled()
        if on_poll is not None:
            try:
                on_poll()
            except Exception:  # noqa: BLE001
                pass
        for p in _transcript_paths(projects_dir):
            try:
                size = p.stat().st_size
            except OSError:
                continue
            old = before.get(p)
            if old is not None and size <= old:
                continue
            try:
                with p.open("rb") as fh:
                    fh.seek(old or 0)
                    chunk = fh.read()
            except OSError:
                continue
            events = parse_jsonl_events(chunk.decode("utf-8", errors="replace"))
            if analyze_desktop_events(events, prompt).seen_user:
                candidate = p
                start = old or 0
                break
        if candidate is not None:
            break
        time.sleep(0.35)
    if candidate is None:
        raise DesktopError("没有检测到 WorkBuddy 对话写入（可能未发送成功或窗口已切换）")
    LOG.info("desktop transcript=%s start_offset=%s", candidate.parent.name + "/" + candidate.name, start)
    while time.monotonic() < deadline:
        if cancel_event.is_set():
            raise DesktopCancelled()
        if on_poll is not None:
            try:
                on_poll()
            except Exception:  # noqa: BLE001
                pass
        try:
            with candidate.open("rb") as fh:
                fh.seek(start)
                raw = fh.read()
        except OSError:
            raw = b""
        events = parse_jsonl_events(raw.decode("utf-8", errors="replace"))
        state = analyze_desktop_events(events, prompt)
        if state.error:
            raise DesktopError(state.error)
        if state.done:
            if not state.reply.strip():
                raise DesktopError("WorkBuddy 已结束回答，但没有可读取的文字回复")
            return state.reply.strip()
        time.sleep(0.35)
    raise DesktopError(f"等待 WorkBuddy 桌面版回答超时（{timeout:.0f} 秒）")


# ---- ctypes helpers (only used by the desktop backend) -----------------------
def _find_workbuddy_window() -> int:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [EnumProc, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    def process_path(pid: int) -> str:
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(buf))
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value
            return ""
        finally:
            kernel32.CloseHandle(handle)

    found: list[int] = []

    @EnumProc
    def enum_proc(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        if buf.value.strip() != "WorkBuddy":
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        path = process_path(pid.value)
        if os.path.basename(path).lower() == "workbuddy-app.exe":
            found.append(int(hwnd))
        return True

    user32.EnumWindows(enum_proc, 0)
    if not found:
        raise DesktopError("找不到 WorkBuddy 桌面版窗口，请先打开普通版 WorkBuddy（不是 WorkBuddy AI）")
    return found[0]


def _activate_window(hwnd: int) -> None:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    else:
        user32.ShowWindow(hwnd, 5)  # SW_SHOW
    try:
        user32.SetForegroundWindow(hwnd)
        user32.BringWindowToTop(hwnd)
    except Exception:
        pass
    time.sleep(0.25)


def _window_needs_restore(hwnd: int) -> bool:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsIconic.argtypes = [wintypes.HWND]
    return (not user32.IsWindowVisible(hwnd)) or bool(user32.IsIconic(hwnd))


def _is_empty_composer(value: str) -> bool:
    s = (value or "").replace("\ufeff", "").strip()
    if not s:
        return True
    if "今天帮你做些什么" in s:
        return True
    if "添加上下文" in s and "调用技能" in s:
        return True
    lowered = s.lower()
    return any(x in lowered for x in ("what can i help", "what would you like", "how can i help"))


class WorkBuddyDesktopBackend:
    """通过 WorkBuddy 桌面版当前对话回答；与 WorkBuddyCLI.ask 接口兼容。"""

    def __init__(self, timeout: float = 240.0, projects_dir: Path | None = None, window_title: str = "WorkBuddy") -> None:
        self.timeout = float(timeout)
        self.projects_dir = Path(projects_dir) if projects_dir else DEFAULT_PROJECTS
        self.window_title = window_title
        self._closed = False

    def cancel(self) -> None:
        # 取消通过 VoiceBridge 的 cancel_event 传递；桌面端已开始生成的内容不会被强制中止。
        return None

    def _auto(self):
        if str(VENV_SITE) not in sys.path:
            sys.path.insert(0, str(VENV_SITE))
        try:
            import uiautomation as auto  # type: ignore
        except Exception as exc:  # noqa: BLE001
            raise DesktopError(
                "缺少 UI Automation 依赖 uiautomation/comtypes；请在项目 .venv 安装："
                "python -m pip install uiautomation"
            ) from exc
        auto.SetGlobalSearchTimeout(2)
        return auto

    @staticmethod
    def _walk(auto: Any, root: Any, max_depth: int = 18, time_limit: float = 15.0) -> list[Any]:
        queue: deque[tuple[Any, int]] = deque([(root, 0)])
        nodes: list[Any] = []
        start = time.monotonic()
        while queue and time.monotonic() - start < time_limit:
            control, depth = queue.popleft()
            nodes.append(control)
            if depth >= max_depth:
                continue
            try:
                for child in control.GetChildren():
                    queue.append((child, depth + 1))
            except Exception:  # noqa: BLE001 - UIA nodes can disappear while walking
                pass
        return nodes

    @staticmethod
    def _find_edit(nodes: Sequence[Any]) -> Any | None:
        edits = []
        for node in nodes:
            try:
                if node.ControlTypeName != "EditControl" or not node.IsEnabled:
                    continue
                rect = node.BoundingRectangle
                area = max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)
                if area > 0:
                    edits.append((area, node))
            except Exception:  # noqa: BLE001
                continue
        if not edits:
            return None
        edits.sort(key=lambda x: x[0], reverse=True)
        return edits[0][1]

    @staticmethod
    def _find_button(nodes: Sequence[Any], names: set[str]) -> Any | None:
        for node in nodes:
            try:
                if node.ControlTypeName == "ButtonControl" and (node.Name or "").strip() in names:
                    return node
            except Exception:  # noqa: BLE001
                continue
        return None

    def _wait_idle(self, auto: Any, win: Any, cancel_event: threading.Event) -> tuple[Any, list[Any]]:
        deadline = time.monotonic() + self.timeout
        while True:
            if cancel_event.is_set():
                raise DesktopCancelled()
            nodes = self._walk(auto, win)
            edit = self._find_edit(nodes)
            send = self._find_button(nodes, {"发送", "Send"})
            if edit is not None and send is not None:
                return edit, nodes
            if time.monotonic() >= deadline:
                raise DesktopError("WorkBuddy 桌面版当前还在处理上一条消息，暂时无法提交新的语音")
            time.sleep(0.4)

    def _send_prompt(
        self,
        auto: Any,
        edit: Any,
        prompt: str,
        win: Any,
        cancel_event: threading.Event,
    ) -> None:
        old_clipboard: str | None = None
        try:
            if hasattr(auto, "GetClipboardText"):
                try:
                    old_clipboard = auto.GetClipboardText()
                except Exception:  # noqa: BLE001
                    old_clipboard = None
            auto.SetClipboardText(prompt)
            edit.SetFocus()
            time.sleep(0.2)
            edit.SendKeys("{Ctrl}v")
            time.sleep(0.7)
            value = edit.GetValuePattern().Value or ""
            if _compact(prompt) not in _compact(value):
                # one retry after ensuring focus is on the editor
                edit.SetFocus()
                time.sleep(0.15)
                edit.SendKeys("{Ctrl}a")
                time.sleep(0.1)
                edit.SendKeys("{Ctrl}v")
                time.sleep(0.6)
                value = edit.GetValuePattern().Value or ""
                if _compact(prompt) not in _compact(value):
                    raise DesktopError("WorkBuddy 输入框没有接收到语音文字")
            nodes = self._walk(auto, win)
            send = self._find_button(nodes, {"发送", "Send"})
            if send is not None and send.IsEnabled:
                send.Click()
            else:
                edit.SetFocus()
                time.sleep(0.1)
                edit.SendKeys("{Enter}")
            time.sleep(0.2)
        finally:
            if old_clipboard is not None:
                try:
                    auto.SetClipboardText(old_clipboard)
                except Exception:  # noqa: BLE001
                    pass

    def ask(self, text: str, history: list[tuple[str, str]] | None = None, cancel_event: threading.Event | None = None) -> str:
        """把 text 发送到 WorkBuddy 桌面版当前对话，并返回该轮最终回答。"""
        prompt = (text or "").strip()
        if not prompt:
            raise DesktopError("语音问题是空的")
        cancel_event = cancel_event or threading.Event()
        auto = self._auto()
        com_ready = False
        try:
            import comtypes

            comtypes.CoInitialize()
            com_ready = True
        except Exception:  # noqa: BLE001
            # uiautomation calls may already initialize COM in a reused thread; proceed and let UIA report.
            com_ready = False
        try:
            hwnd = _find_workbuddy_window()
            _activate_window(hwnd)
            win = auto.ControlFromHandle(hwnd)
            edit, _nodes = self._wait_idle(auto, win, cancel_event)
            raw_value = edit.GetValuePattern().Value or ""
            if not _is_empty_composer(raw_value):
                raise DesktopError("WorkBuddy 输入框里已有未发送的文字，小肥鱼没有覆盖你的草稿")
            before = transcript_snapshot(self.projects_dir)
            self._send_prompt(auto, edit, prompt, win, cancel_event)

            def keep_visible() -> None:
                # WorkBuddy 在窗口被隐藏到托盘/最小化时会暂停正在生成的回答；
                # 仅在本次语音等待期间，如果窗口被隐藏就重新显示它。
                if _window_needs_restore(hwnd):
                    LOG.info("WorkBuddy 窗口已隐藏或最小化，重新显示以继续本轮回答")
                    _activate_window(hwnd)

            return wait_for_desktop_reply(self.projects_dir, prompt, before, self.timeout, cancel_event, on_poll=keep_visible)
        except (DesktopCancelled, DesktopError):
            raise
        except Exception as exc:  # noqa: BLE001
            raise DesktopError(f"WorkBuddy 桌面版操作失败：{exc}") from exc
        finally:
            if com_ready:
                try:
                    import comtypes

                    comtypes.CoUninitialize()
                except Exception:  # noqa: BLE001
                    pass

    def check(self) -> str:
        return self.ask("只回复四个字：测试成功", [], threading.Event())
