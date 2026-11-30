#!/usr/bin/env python3
"""voxyctl — one-shot test client for voxyd's transcription path.

Records a fixed-length clip from the default mic and runs it through the
exact same transcribe() the daemon uses. Two modes:

  voxyctl record 5     record 5 seconds from the mic, transcribe, print text
  voxyctl file X.wav   transcribe an existing WAV
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from voxyd import (  # noqa: E402
    DEFAULT_MODEL,
    SAMPLE_RATE,
    load_config,
    load_key,
    transcribe,
)


def record(wav: Path, seconds: float) -> None:
    print(f"recording {seconds}s from default mic ({SAMPLE_RATE} Hz mono)… speak now")
    proc = subprocess.Popen(
        [
            "pw-record",
            "--rate", str(SAMPLE_RATE),
            "--channels", "1",
            "--format", "s16",
            str(wav),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        time.sleep(seconds)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def print_transcript(wav: Path, key: str, model: str) -> None:
    t0 = time.monotonic()
    try:
        text = transcribe(wav, key, model)
    except Exception as exc:
        print(f"FAILED: {exc}")
        raise SystemExit(1)
    dt = time.monotonic() - t0
    print(f"--- transcript ({dt:.2f}s round trip) ---")
    print(text)


def main() -> None:
    cfg = load_config()
    key = load_key(cfg)
    if not key:
        print("no Groq API key — paste it into ~/.config/voxy/config.json (groq_api_key)")
        raise SystemExit(1)
    model = str(cfg.get("model") or DEFAULT_MODEL)
    if len(sys.argv) >= 3 and sys.argv[1] == "file":
        print_transcript(Path(sys.argv[2]), key, model)
        return

    args = sys.argv[2:] if sys.argv[1:2] == ["record"] else sys.argv[1:]
    seconds = float(args[0]) if args else 5.0
    with tempfile.TemporaryDirectory(prefix="voxyctl-") as directory:
        wav = Path(directory) / "clip.wav"
        record(wav, seconds)
        print(f"captured {wav.stat().st_size} bytes → calling Groq {model}…")
        print_transcript(wav, key, model)


if __name__ == "__main__":
    main()
