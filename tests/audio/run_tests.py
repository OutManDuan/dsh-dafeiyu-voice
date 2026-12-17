#!/usr/bin/env python3
"""顺序运行 tests/audio 下所有测试。

本机工作区为 Low 完整性标签，`say` 的真实 SAPI 测试需要由 Medium 完整性进程启动
base Python。因此本机运行完整测试请用（在工作区根目录或任意目录）：
  C:\\Python313\\python.exe -X utf8 <此脚本>
仅软件测试（无扬声器/麦克风，--no-device）可用 venv Python。
"""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
VOICE_DIR = HERE.parents[1]
VENV_ROOT = VOICE_DIR / ".venv"


def _venv_python() -> Path:
    if sys.platform == "win32":
        return VENV_ROOT / "Scripts" / "python.exe"
    return VENV_ROOT / "bin" / "python"


def _base_python() -> Path:
    cfg = VENV_ROOT / "pyvenv.cfg"
    try:
        for line in cfg.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key.strip().lower() == "home":
                candidate = Path(value.strip()) / ("python.exe" if sys.platform == "win32" else "python3")
                if candidate.is_file():
                    return candidate
    except OSError:
        pass
    return _venv_python()


def main() -> int:
    parser = argparse.ArgumentParser(description="运行大肥鱼 helper 的全部测试")
    parser.add_argument("--no-device", action="store_true", help="跳过需要扬声器/麦克风回环的 playback/loopback 测试")
    args = parser.parse_args()

    venv_py = _venv_python()
    base_py = _base_python()
    steps: list[tuple[str, Path, Path]] = [
        ("core 纯函数单测", venv_py, HERE / "test_core.py"),
        ("offline KWS+SenseVoice", venv_py, HERE / "test_offline_pipeline.py"),
        ("NDJSON 协议", venv_py, HERE / "test_protocol.py"),
    ]
    if not args.no_device:
        steps.extend(
            [
                ("真实播放 + SAPI say + 取消", base_py, HERE / "test_playback.py"),
                ("真实扬声器→麦克风回环", base_py, HERE / "test_loopback.py"),
            ]
        )
    else:
        steps.extend(
            [
                ("真实播放 + SAPI say + 取消", None, HERE / "test_playback.py"),
                ("真实扬声器→麦克风回环", None, HERE / "test_loopback.py"),
            ]
        )

    failed: list[str] = []
    results: list[tuple[str, int, float]] = []
    for label, python, script in steps:
        if python is None:
            print(f"\n===== SKIP（--no-device）: {label} =====", flush=True)
            continue
        print(f"\n===== {label}: {script.name} (python={python}) =====", flush=True)
        started = time.monotonic()
        code = subprocess.run([str(python), "-X", "utf8", str(script)], cwd=str(HERE)).returncode
        elapsed = time.monotonic() - started
        results.append((label, code, elapsed))
        print(f"===== {label}: exit={code}, {elapsed:.1f}s =====", flush=True)
        if code != 0:
            failed.append(label)

    print("\n===== 汇总 =====")
    for label, code, elapsed in results:
        print(f"{'PASS' if code == 0 else 'FAIL'}  {elapsed:6.1f}s  {label}")
    if failed:
        print("失败项:", "；".join(failed))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
