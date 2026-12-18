#!/usr/bin/env python3
"""小肥鱼语音外部监控 / Xiaofeiyu Voice monitor.

坐在 WorkBuddy 桌面版外面，只做一件事：当 WorkBuddy 窗口已打开、空闲、输入框为空，
而小肥鱼语音 helper 当前不在运行时，通过 **键盘/无障碍接口**（聚焦输入框 → 粘贴
「开启小肥鱼语音」→ 回车）启动 WorkBuddy 本地插件的语音会话。之后全部语音对话由
WorkBuddy 桌面端插件和智能体完成；「退下吧」后插件继续保持待命，不需要再触发。

- 不使用 CLI 作为大脑、不需要 DSH。
- 不使用鼠标移动/点击（只调用 UIAutomation 的 Input 焦点/键盘 SendKeys）。
- 自动运行：由 HKCU Run 自启动；每 2 秒观察 WorkBuddy 窗口与语音 helper 状态。
- 若 WorkBuddy 正在生成别的任务，或输入框有未发送草稿，则不会插入触发词。
- 若 WorkBuddy 没开、最小化或在托盘，监控不会强行弹出窗口；等用户打开后自动启动。
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import sys
import time
from collections import deque
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
RUNTIME = REPO / "workbuddy" / "runtime"
STATUS = RUNTIME / "status.json"
LOG_PATH = RUNTIME / "monitor.log"
CONVERSATION_FILE = REPO / "workbuddy" / "voice-conversation.json"
VENV_SITE = REPO / ".venv" / "Lib" / "site-packages"
TRIGGER = "开启小肥鱼语音"
LOG = logging.getLogger("xiaofeiyu-monitor")

if str(VENV_SITE) not in sys.path:
    sys.path.insert(0, str(VENV_SITE))
try:
    import uiautomation as auto  # type: ignore
except Exception as exc:  # noqa: BLE001
    auto = None
    _IMPORT_ERROR = exc
else:
    _IMPORT_ERROR = None


def _setup_logging() -> None:
    RUNTIME.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(LOG_PATH, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.INFO)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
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


def voice_is_active() -> bool:
    """True when the plugin's voice helper is alive (listening/active/thinking/speaking)."""
    try:
        data = json.loads(STATUS.read_text(encoding="utf-8"))
        pid = int((data.get("helper") or {}).get("pid") or 0)
        return _pid_alive(pid)
    except Exception:  # noqa: BLE001
        return False


def find_workbuddy_window() -> int:
    """Return the visible, non-minimized ordinary WorkBuddy main window (0 if none)."""
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [EnumProc, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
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

    ordinary: list[int] = []
    ai_windows: list[int] = []

    @EnumProc
    def enum_proc(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if title not in ("WorkBuddy", "WorkBuddy AI"):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        path = process_path(pid.value)
        base = os.path.basename(path).lower()
        if base == "workbuddy-app.exe":
            ordinary.append(int(hwnd))
        elif base == "workbuddyai-app.exe":
            ai_windows.append(int(hwnd))
        return True

    user32.EnumWindows(enum_proc, 0)
    if ordinary:
        return ordinary[0]
    return ai_windows[0] if ai_windows else 0


def _activate_window(hwnd: int) -> None:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    try:
        user32.ShowWindow(hwnd, 5)  # SW_SHOW
        user32.SetForegroundWindow(hwnd)
        user32.BringWindowToTop(hwnd)
    except Exception:  # noqa: BLE001
        pass
    time.sleep(0.25)


def _walk(win, max_depth: int = 18, time_limit: float = 12.0):
    queue: deque = deque([(win, 0)])
    nodes = []
    start = time.monotonic()
    while queue and time.monotonic() - start < time_limit:
        control, depth = queue.popleft()
        nodes.append(control)
        if depth >= max_depth:
            continue
        try:
            for child in control.GetChildren():
                queue.append((child, depth + 1))
        except Exception:  # noqa: BLE001
            pass
    return nodes


def _find_composer(nodes):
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
        return None, None
    edits.sort(key=lambda item: item[0], reverse=True)
    edit = edits[0][1]
    send = None
    for node in nodes:
        try:
            if node.ControlTypeName == "ButtonControl" and (node.Name or "").strip() in ("发送", "Send"):
                send = node
                break
        except Exception:  # noqa: BLE001
            continue
    return edit, send


def _is_empty_composer(value: str) -> bool:
    s = (value or "").replace("\ufeff", "").strip()
    if not s:
        return True
    lowered = s.lower()
    if "今天帮你做些什么" in s or "添加上下文" in s and "调用技能" in s:
        return True
    return any(x in lowered for x in ("what can i help", "how can i help", "what would you like", "add context"))


def fixed_conversation_id() -> str:
    try:
        data = json.loads(CONVERSATION_FILE.read_text(encoding="utf-8"))
        return str(data.get("sessionId") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def open_fixed_conversation() -> bool:
    """Navigate WorkBuddy to the pinned voice conversation using its supported chat deep link."""
    sid = fixed_conversation_id()
    if not sid:
        LOG.warning("missing fixed conversation id in %s", CONVERSATION_FILE)
        return False
    url = f"workbuddy://chat/{sid}"
    old = os.environ.pop("ELECTRON_RUN_AS_NODE", None)
    try:
        os.startfile(url)  # protocol handler forwards the URL to the running WorkBuddy instance
        time.sleep(1.3)
        LOG.info("opened pinned voice conversation %s", sid)
        return True
    except Exception as exc:  # noqa: BLE001
        LOG.warning("open pinned conversation failed: %s", exc)
        return False
    finally:
        if old is not None:
            os.environ["ELECTRON_RUN_AS_NODE"] = old


def probe_composer(hwnd: int) -> str:
    """Inspect the currently visible conversation before navigating or triggering."""
    if auto is None:
        return "failed"
    try:
        auto.SetGlobalSearchTimeout(2)
        win = auto.ControlFromHandle(hwnd)
        nodes = _walk(win)
        edit, send = _find_composer(nodes)
        if edit is None:
            return "busy"
        if not _is_empty_composer(edit.GetValuePattern().Value or ""):
            return "draft"
        if send is None:
            return "busy"
        return "idle"
    except Exception:  # noqa: BLE001
        return "busy"


def send_trigger(hwnd: int) -> str:
    """Send TRIGGER into the visible WorkBuddy composer via UIA keyboard only.

    Returns: sent | draft | busy | failed.
    """
    if auto is None:
        LOG.error("uiautomation unavailable: %s", _IMPORT_ERROR)
        return "failed"
    try:
        auto.SetGlobalSearchTimeout(2)
        _activate_window(hwnd)
        win = auto.ControlFromHandle(hwnd)
        nodes = _walk(win)
        edit, send = _find_composer(nodes)
        if edit is None:
            return "busy"
        raw = edit.GetValuePattern().Value or ""
        if not _is_empty_composer(raw):
            LOG.info("WorkBuddy composer has an unsent draft; not injecting trigger")
            return "draft"
        if send is None:
            # a running agent replaces 发送 with 停止; wait until idle
            return "busy"
        old_clipboard = None
        if hasattr(auto, "GetClipboardText"):
            try:
                old_clipboard = auto.GetClipboardText()
            except Exception:  # noqa: BLE001
                old_clipboard = None
        try:
            auto.SetClipboardText(TRIGGER)
            edit.SetFocus()
            time.sleep(0.2)
            edit.SendKeys("{Ctrl}v")
            time.sleep(0.6)
            value = edit.GetValuePattern().Value or ""
            if TRIGGER not in value:
                LOG.warning("composer did not receive trigger text")
                return "failed"
            edit.SendKeys("{Enter}")
            # UIA ValuePattern can lag behind the DOM clear/login transition; when
            # SendKeys Enter is delivered to the focused Electron composer it does
            # submit (verified by the resulting user bubble). Don't poll the stale
            # ValuePattern and accidentally send a second trigger.
            time.sleep(1.2)
            LOG.info("trigger sent to WorkBuddy via keyboard/UIA (no mouse)")
            return "sent"
        finally:
            if old_clipboard is not None:
                try:
                    auto.SetClipboardText(old_clipboard)
                except Exception:  # noqa: BLE001
                    pass
    except Exception as exc:  # noqa: BLE001
        LOG.warning("send_trigger failed: %s", exc)
        return "failed"


def main() -> int:
    _setup_logging()
    # single instance lock
    lock_path = RUNTIME / "monitor.lock"
    lock_file = open(lock_path, "a+b")
    try:
        import msvcrt

        lock_file.seek(0)
        msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
    except Exception:  # noqa: BLE001
        LOG.info("another monitor instance already running; exit")
        return 0
    LOG.info("monitor started pid=%s repo=%s", os.getpid(), REPO)
    last_state = ""
    next_attempt = 0.0
    attempts_since_active = 0
    last_window = 0
    try:
        while True:
            hwnd = find_workbuddy_window()
            if not hwnd:
                if last_window:
                    LOG.info("WorkBuddy window not visible/available; wait")
                    last_window = 0
                time.sleep(2)
                continue
            if hwnd != last_window:
                LOG.info("WorkBuddy window detected handle=%s", hwnd)
                last_window = hwnd
                attempts_since_active = 0
            if voice_is_active():
                if last_state != "voice":
                    LOG.info("voice helper active; monitor idle")
                    last_state = "voice"
                    attempts_since_active = 0
                time.sleep(3)
                continue
            if last_state == "voice":
                LOG.info("voice helper not active; will re-arm when WorkBuddy is idle")
                last_state = "idle"
                next_attempt = time.monotonic() + 1.5
            now = time.monotonic()
            if now < next_attempt:
                time.sleep(1)
                continue
            # Only switch to the pinned conversation when the current page is idle
            # with an empty composer; never clobber a draft or interrupt another task.
            page_state = probe_composer(hwnd)
            if page_state != "idle":
                if page_state == "draft":
                    LOG.info("current WorkBuddy page has unsent draft; not switching/triggering")
                next_attempt = time.monotonic() + (5 if page_state == "draft" else 3)
                time.sleep(1)
                continue
            open_fixed_conversation()
            result = send_trigger(hwnd)
            if result == "sent":
                attempts_since_active += 1
                # wait up to ~20 s for the agent + plugin to bring the helper up
                next_attempt = time.monotonic() + 20
                LOG.info("trigger attempt %s sent; waiting for voice helper", attempts_since_active)
                if attempts_since_active >= 4:
                    next_attempt = time.monotonic() + 180
                    LOG.warning("too many trigger attempts without voice helper; backing off 180s")
            elif result == "draft":
                next_attempt = time.monotonic() + 5
            elif result == "busy":
                next_attempt = time.monotonic() + 3
            else:
                next_attempt = time.monotonic() + 15
            time.sleep(1)
    except KeyboardInterrupt:
        return 0
    finally:
        try:
            import msvcrt

            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        except Exception:  # noqa: BLE001
            pass
        lock_file.close()
        LOG.info("monitor stopped")


if __name__ == "__main__":
    raise SystemExit(main())
