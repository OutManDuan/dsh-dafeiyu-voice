"""Play one or more WAV files through the default Windows output device."""

from __future__ import annotations

import argparse
import time
import wave

import numpy as np
import sounddevice as sd


def read_wav(path: str) -> tuple[np.ndarray, int]:
    with wave.open(path, "rb") as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        rate = handle.getframerate()
        raw = handle.readframes(handle.getnframes())
    if width != 2:
        raise ValueError(f"Only 16-bit PCM WAV is supported: {path}")
    samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    return samples, rate


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav", nargs="+", help="WAV files to play in order")
    parser.add_argument("--gap-ms", type=int, default=0, help="Silence between files")
    parser.add_argument("--output-device", default=None, help="sounddevice output index or name")
    args = parser.parse_args()

    device: int | str | None = args.output_device
    if isinstance(device, str) and device.isdigit():
        device = int(device)

    for index, path in enumerate(args.wav):
        if index and args.gap_ms > 0:
            time.sleep(args.gap_ms / 1000.0)
        samples, rate = read_wav(path)
        sd.play(samples, rate, device=device, blocking=True)
    sd.wait()


if __name__ == "__main__":
    main()
