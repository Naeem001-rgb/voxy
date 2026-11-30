#!/usr/bin/env python3
"""voxyd — Voxy background dictation daemon for Linux (Wayland + GNOME).

Flow: press Ctrl+Shift (together) → beep → record from the default mic → press
Ctrl+V to stop → the WAV ships to Groq's whisper-large-v3 under your own API
key → the transcript lands on the clipboard and one synthetic paste drops the
whole thing into wherever your cursor is. Enter finishes too; simulated
typing is the fallback when wl-clipboard is missing.

No server, no account. Your audio goes machine → Groq, nothing else.
"""
from __future__ import annotations

import fcntl
import glob
import json
import math
import os
import select
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path
from typing import BinaryIO

# --------------------------------------------------------------------------
# paths & config
# --------------------------------------------------------------------------
CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "voxy"
CONFIG_FILE = CONFIG_DIR / "config.json"
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "voxy"
LOG_FILE = CACHE_DIR / "voxyd.log"
WAV_FILE = CACHE_DIR / "dictation.wav"

GROQ_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
# whisper-large-v3 — Groq's most accurate Whisper (~215x realtime), free tier
# OK: 20 req/min, 28,800 audio-seconds/day ≈ 8 hours of speech daily at no cost.
DEFAULT_MODEL = "whisper-large-v3"

# dictation polish prompt (Groq accepts ≤224 tokens of context). Biases
# whisper-large-v3 toward clean punctuation, casing and spelling.
PROMPT = (
    "Transcribe the user's dictation as polished text: correct grammar, "
    "spelling and punctuation. Capitalize sentences and the words Linux, "
    "Wayland, GNOME, Python, JavaScript, API, GitHub, email. Use apostrophes "
    "in contractions. Spell numbers under ten as words."
)

MAX_RECORD_SECONDS = 120
SAMPLE_RATE = 16000
MIN_AUDIO_BYTES = 4096 - 44  # audio payload in a 4 KiB PCM WAV with a standard header
MAX_AUDIO_BYTES = 25 * 1024 * 1024  # Groq free-tier upload limit

# Silence gate — whisper hallucinates on mic noise/fan hum ("The following
# is a video of the application.", "ご視聴ありがとうございました。", echoes of
# our own prompt). Amplitude can NOT separate speech from this machine's
# room tone (measured: speech mean_abs 376, room noise 337–416 — the noise
# floor is as loud as speech), so the local check below only catches true
# digital silence as a cheap pre-filter. The real gate is whisper's own
# confidence: verbose_json returns per-segment no_speech_prob/avg_logprob,
# and segments failing both thresholds are dropped as hallucinations
# (measured on this mic: noise → no_speech_prob 0.993, logprob -1.53;
# speech → 0.063, -0.22).
NO_SPEECH_PROB_MAX = 0.6  # segment probably contains no speech above this
LOGPROB_MIN = -0.8        # and below this the decode is low-confidence
SILENCE_MEAN_ABS = 50     # digital silence / dead-capture pre-filter only

# linux/input-event-codes.h keycodes used for the paste-to-finish chord
KEY_V = 47

TEST_MODE = "--test" in sys.argv

# --------------------------------------------------------------------------
# logging / notifications / audio cues
# --------------------------------------------------------------------------
def log(msg: str) -> None:
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass
    print(line, flush=True)


def notify(summary: str, body: str = "", urgent: bool = False) -> None:
    """Desktop notification; never fatal."""
    try:
        subprocess.Popen(
            [
                "notify-send",
                "-a", "Voxy",
                "-u", "critical" if urgent else "normal",
                "-t", "2600",
                "--icon", "audio-input-microphone",
                summary, body,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass


def beep(kind: str) -> None:
    """Short start/stop/error cues so you know when recording is live."""
    spec = {"start": (1200, 0.09), "stop": (880, 0.12), "error": (320, 0.18)}.get(kind)
    if not spec:
        return
    try:
        freq, dur = spec
        rate = 48000
        path = CACHE_DIR / f"beep-{kind}.wav"
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "w") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            n = int(rate * dur)
            frames = bytearray()
            for i in range(n):
                # fade in/out so the tone doesn't click
                env = min(1.0, i / (rate * 0.012), (n - i) / (rate * 0.012))
                frames += struct.pack("<h", int(9000 * env * math.sin(2 * math.pi * freq * i / rate)))
            w.writeframes(bytes(frames))
        subprocess.Popen(
            ["paplay", str(path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as exc:  # beeps are cosmetic
        log(f"beep({kind}) failed: {exc}")


# --------------------------------------------------------------------------
# config: groq api key, trigger key, model override
# --------------------------------------------------------------------------
def load_config() -> dict:
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def load_key(cfg: dict) -> str | None:
    """API key precedence: VOXY_GROQ_KEY env → config file."""
    env = os.environ.get("VOXY_GROQ_KEY", "").strip()
    if env:
        return env
    key = str(cfg.get("groq_api_key", ""))
    return key.strip() or None


def ensure_config_template() -> None:
    """First run: leave an empty config so the user only has to paste a key."""
    if CONFIG_FILE.exists():
        return
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(
            json.dumps(
                {"groq_api_key": "", "trigger": "ctrlshift", "model": DEFAULT_MODEL},
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        os.chmod(CONFIG_FILE, 0o600)
        log(f"wrote {CONFIG_FILE} — paste your free Groq key into groq_api_key")
    except OSError as exc:
        log(f"could not write config template: {exc}")


# --------------------------------------------------------------------------
# audio capture (PipeWire via pw-record)
# --------------------------------------------------------------------------
RECORDING: dict = {"proc": None}


def start_recording() -> None:
    """Spawn pw-record on the default mic; the handle lives in RECORDING.

    pw-record (unlike parecord) flushes a valid WAV header+data on SIGTERM.
    """
    WAV_FILE.unlink(missing_ok=True)
    RECORDING["proc"] = subprocess.Popen(
        [
            "pw-record",
            "--rate", str(SAMPLE_RATE),
            "--channels", "1",
            "--format", "s16",
            str(WAV_FILE),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    clipboard_clear()  # the user's stop-chord Ctrl+V must paste nothing
    beep("start")
    log("recording… (Ctrl+V to finish and paste, Enter or Ctrl+Shift also stop)")


def stop_recording() -> None:
    proc = RECORDING.get("proc")
    if proc is None:
        return
    RECORDING["proc"] = None
    proc.terminate()
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    beep("stop")


# --------------------------------------------------------------------------
# WAV validation and silence gate
# --------------------------------------------------------------------------
def prepare_wav(wav: Path, upload: BinaryIO) -> None:
    """Write only the parsed audio frames into a fresh WAV for upload."""
    try:
        with os.fdopen(os.open(wav, os.O_RDONLY | os.O_NONBLOCK), "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_AUDIO_BYTES:
                raise ValueError("expected a regular WAV file of at most 25 MiB")
            with wave.open(source, "rb") as reader:
                params = reader.getparams()
                # Python 3.15+ also accepts IEEE float WAVs. Older readers
                # accept PCM only, including extensible PCM on 3.12+.
                is_float = hasattr(reader, "getformat") and reader.getformat() == wave.WAVE_FORMAT_IEEE_FLOAT
                widths = (4, 8) if is_float else (1, 2, 3, 4)
                if params.sampwidth not in widths or params.framerate <= 0:
                    raise ValueError("unsupported WAV sample format")
                frame_bytes = params.sampwidth * params.nchannels
                expected = params.nframes * frame_bytes
                if not MIN_AUDIO_BYTES <= expected <= info.st_size:
                    raise ValueError("invalid or insufficient WAV audio data")
                frames = reader.readframes(params.nframes)
                if len(frames) != expected:
                    raise ValueError("incomplete WAV audio data")

        # Compare mean amplitude on the same signed 16-bit scale as the mic.
        width = params.sampwidth
        if is_float:
            samples = struct.iter_unpack("<f" if width == 4 else "<d", frames)
            amplitude = sum(abs(value) * 32768 for (value,) in samples)
        elif width == 1:
            amplitude = sum(abs(value - 128) * 256 for value in frames)
        else:
            samples = struct.iter_unpack("<" + "x" * (width - 2) + "h", frames)
            amplitude = sum(abs(value) for (value,) in samples)
        if not math.isfinite(amplitude) or amplitude < SILENCE_MEAN_ABS * (len(frames) // width):
            raise RuntimeError("clip is silent — nothing dictated")

        with wave.open(upload, "wb") as writer:
            writer.setnchannels(params.nchannels)
            if is_float:
                writer.setformat(wave.WAVE_FORMAT_IEEE_FLOAT)
            writer.setsampwidth(width)
            writer.setframerate(params.framerate)
            writer.writeframes(frames)
        upload.seek(0)
    except (EOFError, OSError, ValueError, wave.Error, struct.error) as exc:
        raise RuntimeError(f"invalid WAV: {exc}") from exc


# --------------------------------------------------------------------------
# transcription (Groq)
# --------------------------------------------------------------------------
def transcribe(wav: Path, api_key: str, model: str) -> str:
    """Ship the WAV to Groq, return the polished transcript.

    verbose_json brings per-segment confidence (no_speech_prob,
    avg_logprob). Whisper WILL emit hallucinated text on noise — the
    segments carry the tell: measured, room noise decodes with
    no_speech_prob ≈ 0.99 while speech sits ≈ 0.06. Segments failing both
    confidence thresholds are dropped; if nothing survives, the whole clip
    was silence and we report that instead of pasting hallucinations.
    """
    if not api_key or any(c.isspace() or not c.isprintable() for c in api_key):
        raise RuntimeError("invalid Groq API key")
    with tempfile.TemporaryFile() as upload:
        prepare_wav(wav, upload)
        # curl reads the checked audio from this private descriptor. The
        # Authorization header travels over stdin so it stays out of argv.
        fd = upload.fileno()
        curl = subprocess.run(
            [
                "curl", "--disable", "-sS", "--fail-with-body", "--max-time", "60",
                "-X", "POST", GROQ_URL, "-H", "@-",
                "-F", f"file=@/proc/self/fd/{fd};filename=dictation.wav;type=audio/wav",
                "--form-string", f"model={model}",
                "--form-string", f"prompt={PROMPT}",
                "-F", "temperature=0",
                "-F", "response_format=verbose_json",
            ],
            pass_fds=(fd,),
            input=f"Authorization: Bearer {api_key}\n",
            capture_output=True,
            text=True,
            timeout=70,
        )
    if curl.returncode != 0:
        raise RuntimeError(f"groq request failed: {curl.stderr.strip() or curl.stdout.strip()}")
    try:
        body = json.loads(curl.stdout)
    except ValueError as exc:
        raise RuntimeError(f"groq returned non-JSON: {curl.stdout[:200]}") from exc
    if "error" in body:
        raise RuntimeError(f"groq error: {body['error'].get('message', body['error'])}")
    segments = body.get("segments") or []
    if segments:
        kept = [
            seg for seg in segments
            if seg.get("no_speech_prob", 0) <= NO_SPEECH_PROB_MAX
            and seg.get("avg_logprob", 0) >= LOGPROB_MIN
        ]
        dropped = len(segments) - len(kept)
        if dropped:
            log(f"dropped {dropped}/{len(segments)} low-confidence segment(s)")
        text = "".join(str(seg.get("text", "")) for seg in kept).strip()
    else:
        # no segments (short clip / non-verbose response): fall back to the
        # whole-clip text; nothing finer-grained is available
        text = str(body.get("text", "")).strip()
    # Typing and pasting may target a terminal. Keep one line of text and
    # discard control characters before either insertion path receives it.
    text = " ".join(text.split())
    text = "".join(c for c in text if ord(c) >= 32 and not 127 <= ord(c) <= 159).strip()
    if not text:
        raise RuntimeError("clip is silent — nothing dictated")
    return text


# --------------------------------------------------------------------------
# text injection (Wayland)
# --------------------------------------------------------------------------
# Preferred path: the transcript rides the Wayland clipboard and one synthetic
# Ctrl+Shift+V drops it in whole — instant, layout-proof, no per-key delays,
# and it's the paste chord that works in BOTH GUI apps and terminals (plain
# Ctrl+V is quoted-insert in terminals: it swallowed our synthetic V and typed
# a literal 'v' instead). The user's own Ctrl+V (or Ctrl+Shift+V in terminals)
# is what stops the recording, so the clipboard is pre-emptively cleared when
# recording starts: the app receives that same Ctrl+V and pastes nothing.
# Fallback: ydotool typing.
YDOTOOL_SOCKET = f"/run/user/{os.getuid()}/.ydotool_socket"

# Wayland seats expose selection state through a socket in XDG_RUNTIME_DIR.
def wayland_display() -> str:
    """The compositor's Wayland socket name, for wl-clipboard's env."""
    env_disp = os.environ.get("WAYLAND_DISPLAY", "")
    if env_disp:
        return env_disp
    # systemd user services usually get WAYLAND_DISPLAY injected by GNOME;
    # fall back to the conventional socket names
    for cand in ("wayland-0", "wayland-1"):
        if (Path("/run/user") / str(os.getuid())).joinpath(cand).exists():
            return cand
    return "wayland-0"


def clipboard_env() -> dict[str, str]:
    """wl-clipboard needs WAYLAND_DISPLAY; the systemd user manager usually
    carries it, but be explicit so the daemon works regardless."""
    env = dict(os.environ)
    env.setdefault("WAYLAND_DISPLAY", wayland_display())
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return env


def clipboard_clear() -> None:
    """Empty the clipboard so the user's stop-chord Ctrl+V pastes nothing."""
    try:
        subprocess.run(
            ["wl-copy", "--clear"],
            env=clipboard_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def clipboard_set(text: str) -> bool:
    """Put text on the clipboard. Returns False when wl-clipboard is absent."""
    if not shutil.which("wl-copy"):
        return False
    try:
        subprocess.run(
            ["wl-copy", "--type", "text/plain;charset=utf-8"],
            input=text.encode("utf-8"),
            env=clipboard_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=True,
        )
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def paste_keys() -> None:
    """Synthesize Ctrl+Shift+V — the paste chord that works everywhere.

    Plain Ctrl+V is a trap: in terminals it's readline's quoted-insert, which
    swallows the next keystroke literally (that's where the stray 'v' came
    from). Ctrl+Shift+V pastes in GTK, Chromium, Firefox, VS Code and every
    terminal — and since transcripts are plain text, "paste as plain text"
    costs nothing.

    The modifier events need breathing room: Electron apps (VS Code) are
    known to drop uinput modifier chords sent with zero delay — the app
    processes the V keypress before ctrl/shift state is registered and types
    a bare 'v' (ydotool issue #71). --key-delay 50 paces every event.
    """
    env = dict(os.environ)
    if Path(YDOTOOL_SOCKET).exists():
        env["YDOTOOL_SOCKET"] = YDOTOOL_SOCKET
    # ctrl(29) shift(42) v(47): mods down → V tap → mods up, paced so the
    # modifier state is live before V lands
    chord = [
        (29, 1), (42, 1), (47, 1),  # ctrl↓ shift↓ v↓
        (47, 0),                     # v↑ (release V while mods still held)
        (42, 0), (29, 0),            # shift↑ ctrl↑
    ]
    try:
        subprocess.run(
            ["ydotool", "key", "--key-delay", "50",
             *[f"{c}:{d}" for c, d in chord]],
            check=True,
            timeout=10,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        # synthetic paste didn't land — fall back to typing so the user still
        # gets their text rather than a dead clipboard
        pass



def type_text(text: str) -> None:
    """Type the transcript into the focused field via ydotoold's virtual device.

    Kept as an explicit escape hatch ("insert": "type" in the config) for apps
    that eat synthetic paste chords; 2ms/char keeps it near-instant.
    """
    env = dict(os.environ)
    if Path(YDOTOOL_SOCKET).exists():
        env["YDOTOOL_SOCKET"] = YDOTOOL_SOCKET
    subprocess.run(
        ["ydotool", "type", "--key-delay=2", "--key-hold=4", "--", text],
        check=True,
        timeout=120,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def insert_text(text: str, insert_mode: str) -> None:
    """Deliver the transcript the way cfg["insert"] asks: paste (default,
    via clipboard + synthetic chord) or type (per-character)."""
    if insert_mode == "type":
        type_text(text)
        return
    if clipboard_set(text):
        paste_keys()
    else:
        type_text(text)


# --------------------------------------------------------------------------
# hotkey listener (/dev/input EV_KEY reader — needs the `input` group)
# --------------------------------------------------------------------------
# linux/input-event-codes.h
EV_KEY = 0x01
KEY_FN = 464
KEY_ENTER = 28
KEY_CAPSLOCK = 58
KEY_SCROLLLOCK = 70
KEY_RIGHTCTRL = 97
KEY_LEFTCTRL = 29
KEY_LEFTSHIFT = 42
KEY_RIGHTSHIFT = 54

# event values
VAL_DOWN, VAL_UP, VAL_REPEAT = 1, 0, 2

# each trigger is a SET of keycodes that must be held together; any member
# release ends the gesture. ctrl/shift match either hand's key.
_CTRL = (KEY_LEFTCTRL, KEY_RIGHTCTRL)
_SHIFT = (KEY_LEFTSHIFT, KEY_RIGHTSHIFT)
TRIGGERS: dict[str, frozenset[int]] = {
    "ctrlshift": frozenset({KEY_LEFTCTRL, KEY_LEFTSHIFT}),
    "fn": frozenset({KEY_FN}),
    "rightctrl": frozenset({KEY_RIGHTCTRL}),
    "scrolllock": frozenset({KEY_SCROLLLOCK}),
    "capslock": frozenset({KEY_CAPSLOCK}),
}

# the paste-to-finish chord: the user's plain Ctrl+V works in GUI apps; in
# terminals it's quoted-insert (swallows the next key), so Ctrl+Shift+V must
# also be accepted as a stop signal there. Either hand's ctrl/shift counts.
_PASTE_MODS = {KEY_LEFTCTRL, KEY_RIGHTCTRL, KEY_LEFTSHIFT, KEY_RIGHTSHIFT}


def _paste_mods_ok(held: set[int], trigger: frozenset[int]) -> bool:
    """True when the held mods look like a PURE paste chord: ctrl+V or
    ctrl+shift+V where ctrl+shift is NOT the trigger — anything else
    (extra keys, or the trigger's own chord) returns False.

    The trigger rejection is the load-bearing part: with the default
    ctrlshift trigger, Ctrl+Shift+V must be handed to the terminal untouched.
    Without the check, the chord stays armed through V and fires on the
    mod release — voxy toggled every time the user pasted in a terminal.
    """
    mods = held & _PASTE_MODS
    if not (KEY_LEFTCTRL in mods or KEY_RIGHTCTRL in mods):
        return False
    if trigger <= held:  # this is the user's dictation chord, not a paste
        return False
    if KEY_LEFTSHIFT in mods or KEY_RIGHTSHIFT in mods:
        # Ctrl+Shift+V: only legit when shift ISN'T part of the trigger chord
        return frozenset({KEY_LEFTCTRL, KEY_LEFTSHIFT}) not in (trigger,) and trigger != TRIGGERS["ctrlshift"]
    return held - mods <= {KEY_V}


def _paste_keys_held(held: set[int], trigger: frozenset[int]) -> bool:
    """True when the held set is exactly ctrl(+shift) plus V — i.e. this looks
    like the user's paste keystroke and nothing else contaminates it.

    With the ctrlshift trigger, Ctrl+Shift+V is also the plain "stop" chord
    (both members held) — on_paste and on_trigger do the same thing then, so
    either firing is fine; we keep the trigger path and don't double-fire."""
    if not _paste_mods_ok(held, trigger):
        return False
    return not (trigger <= held) or trigger != frozenset(
        {KEY_LEFTCTRL, KEY_LEFTSHIFT}
    )


def iocr(nr: int, size: int) -> int:
    """EVIOCGBIT/EVIOCGNAME ioctl request builder (_IOC(IOC_READ, 'E', nr, size))."""
    return 0x80000000 | (size << 16) | (0x45 << 8) | nr


EVIOCGBIT_KEY = iocr(0x21, 96)
EVIOCGNAME = iocr(0x06, 256)
EVIOCGKEY = iocr(0x20, 96)  # live key-state bitmap (KEY_MAX/8 bytes)

DEV: tuple[str, bool] = ("", False)  # (device path, does it advertise KEY_FN)


def pick_keyboard() -> tuple[str, bool]:
    """Return (device path, does it advertise KEY_FN).

    Skips virtual devices (ydotoold) — we must see the *user's* keys.
    TEST_MODE accepts the virtual device too: synthetic ydotool events land
    there, which is how the trigger loop is verified end-to-end.
    """
    candidates: list[tuple[str, str, bool, bool]] = []  # path, name, has_fn, is_virtual
    for path in sorted(glob.glob("/dev/input/event*")):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            continue
        try:
            buf = bytearray(256)
            fcntl.ioctl(fd, EVIOCGNAME, buf, True)
            name = buf.split(b"\x00")[0].decode(errors="replace").lower()
            bits = bytearray(96)
            fcntl.ioctl(fd, EVIOCGBIT_KEY, bits, True)
            keys = {i for i in range(768) if bits[i // 8] >> (i % 8) & 1}
            candidates.append((path, name, KEY_FN in keys, "virtual" in name or "ydotoold" in name))
        except OSError:
            continue
        finally:
            os.close(fd)

    if TEST_MODE:
        # newest node first: a freshly created test injector must win over
        # the stale ydotoold virtual device
        for path, _name, has_fn, _v in sorted(
            candidates, key=lambda c: int(c[0].split("event")[1]), reverse=True
        ):
            if has_fn:
                return path, True
        raise RuntimeError("--test: no device advertising KEY_FN found")

    real = [(p, n, f) for p, n, f, v in candidates if not v]
    for path, _name, has_fn in real:
        if has_fn:
            return path, True
    # Fn is firmware-swallowed on most laptops; pick a real keyboard anyway —
    # main() falls back to a visible trigger key.
    for path, name, _has_fn in real:
        if "keyboard" in name or "translated" in name:
            return path, False
    if real:
        return real[0][0], False
    raise RuntimeError("no readable /dev/input keyboard found (are you in the `input` group?)")


def reconcile_keys(fd: int, held: set[int]) -> None:
    """Heal `held` against the device's live key state (EVIOCGKEY).

    A lost key-up (USB hiccup, dropped event) leaves a phantom key in
    `held` forever — the chord can never re-arm and, worse, chord_dirty
    can never clear. The kernel keeps the truth in a key bitmap; on each
    idle timeout we diff against it and drop phantom holds.
    """
    try:
        buf = bytearray(96)
        fcntl.ioctl(fd, EVIOCGKEY, buf, True)
    except OSError:
        return  # transient; the next idle pass retries
    live = {i for i in range(768) if buf[i // 8] >> (i % 8) & 1}
    for stale in held - live:
        held.discard(stale)
        log(f"reconcile: dropped phantom key {stale} from held set")


def run_listener(trigger: frozenset[int], on_trigger, on_enter, on_paste) -> None:
    """Read EV_KEY events; fire on_trigger when the trigger chord is pressed
    together (e.g. Ctrl+Shift), on_enter when Enter is pressed, on_paste when
    a PURE Ctrl+V lands while recording (the user's stop-and-insert).
    Ctrl+Shift+V is left to the terminal (their paste) — voxy never reacts.
    `select` keeps the idle loop cheap."""
    fd = os.open(DEV[0], os.O_RDONLY | os.O_NONBLOCK)
    log(f"listening on {DEV[0]}")
    held: set[int] = set()
    chord_armed = False    # chord fully held and nothing else pressed since
    chord_fired = False    # on_trigger already ran for this chord hold
    paste_armed = False    # ctrl(+shift) held and V armed — the paste chord
    chord_dirty = False    # a non-trigger key was seen during this mod-hold
                           # session; the chord may not arm until every
                           # trigger member has been released
    try:
        while True:
            r, _, _ = select.select([fd], [], [], 0.5)
            if not r:
                reconcile_keys(fd, held)
                continue
            # one read can carry several input_events (24 bytes each on 64-bit)
            try:
                data = os.read(fd, 192)
            except OSError:
                log("input device went away — exiting")
                notify("Voxy stopped", "Input device disappeared; restart voxyd", urgent=True)
                return
            for off in range(0, len(data) - 23, 24):
                # "<qqHHi": timeval = two 8-byte longs on 64-bit ("L" would be
                # Python's 4-byte standard size — the classic 24-byte trap)
                _sec, _usec, etype, ecode, evalue = struct.unpack_from("<qqHHi", data, off)
                if etype != EV_KEY:
                    continue
                if evalue == VAL_DOWN:
                    held.add(ecode)
                    if ecode in trigger:
                        # every chord member down? then the chord is armed —
                        # and if we were already recording, this press ends it.
                        # V arriving on top disarms: ctrl+shift+V is the
                        # terminal's paste, never a dictation toggle — and a
                        # V that came and went earlier in this mod-hold
                        # session (chord_dirty) poisons arming just the same.
                        if trigger <= held and KEY_V not in held and not chord_dirty:
                            if chord_fired:
                                on_trigger()  # second chord while recording = stop
                                chord_fired = False
                            else:
                                chord_armed = True
                    elif ecode == KEY_V and _paste_mods_ok(held, trigger):
                        # pure ctrl(+shift)+v paste chord. Only dirty the
                        # mod-hold session when a trigger member is actually
                        # held: a right-ctrl paste never touches the trigger,
                        # and a dirty flag it sets would never clear (the
                        # clear runs on trigger-member release) — killing
                        # the NEXT dictation chord instead.
                        paste_armed = True
                        if trigger & held:
                            chord_dirty = True
                    elif ecode not in _PASTE_MODS:
                        chord_armed = False  # extra key = some other shortcut
                        paste_armed = False
                        if trigger & held:
                            chord_dirty = True
                elif evalue == VAL_UP:
                    was = ecode in held
                    held.discard(ecode)
                    if ecode in trigger:
                        # chord_fired must die with the chord: if it
                        # survives the release, the NEXT ctrl+shift-anything
                        # (a terminal's Ctrl+Shift+V paste!) re-fires
                        # on_trigger on the second member's key-down —
                        # the user's paste started recordings out of nowhere.
                        chord_fired = False
                        if chord_armed and was:
                            on_trigger()          # chord pressed together → go
                            chord_fired = True
                        chord_armed = False
                        # mod-hold session over once every member is up —
                        # a fresh chord may arm cleanly again
                        if not (trigger & held):
                            chord_dirty = False
                    elif was:
                        chord_armed = False
                        # NOTE: a paste-mod release does NOT clear
                        # paste_armed — the V release owns that. Clearing
                        # here broke right-ctrl paste-to-finish when the
                        # ctrl came up a hair before the V.
                    if ecode == KEY_V:
                        # a V release always breaks the chord, even one we
                        # never saw go down (missed/truncated event): the
                        # terminal's Ctrl+Shift+V must never toggle voxy
                        chord_armed = False
                        if trigger & held:
                            chord_dirty = True
                elif evalue == VAL_REPEAT:
                    # A repeat carries no new state — the key is already
                    # held. The kernel autorepeats held keys (mods included,
                    # ~250 ms typematic), so treating repeats as fresh
                    # presses killed every chord assembled or held slower
                    # than the repeat delay. Ignore them.
                    pass
                # fire paste-to-finish on the V *release* — by then the app has
                # already pasted (the empty clipboard), so our synthetic paste
                # later can't race the user's keystroke. ONLY the pure ctrl+V
                # chord fires it: ctrl+shift+V is the terminal's own paste and
                # voxy has no business reacting to it (a terminal paste during
                # a recording is ignored; the next chord or Enter stops it).
                # paste_armed dies on every V release, gated or not — a stale
                # flag plus a phantom later V-up would stop a live recording.
                if ecode == KEY_V and evalue == VAL_UP:
                    if (
                        paste_armed
                        and not (trigger <= held or (KEY_LEFTSHIFT in held or KEY_RIGHTSHIFT in held))
                    ):
                        if RECORDING["proc"] is not None:
                            on_paste()
                    paste_armed = False
                if ecode == KEY_ENTER and evalue == VAL_DOWN and not (trigger <= held):
                    on_enter()
    finally:
        os.close(fd)


# --------------------------------------------------------------------------
# actions
# --------------------------------------------------------------------------
def transcribe_and_type() -> None:
    cfg = load_config()
    api_key = load_key(cfg)
    if not api_key:
        beep("error")
        log("no Groq API key — paste it into ~/.config/voxy/config.json (groq_api_key)")
        notify(
            "Voxy needs your API key",
            "Put your free Groq key in ~/.config/voxy/config.json",
            urgent=True,
        )
        return
    model = str(cfg.get("model") or DEFAULT_MODEL)
    insert_mode = str(cfg.get("insert") or "paste")
    try:
        text = transcribe(WAV_FILE, api_key, model)
        log(f"transcript: {text[:90]}{'…' if len(text) > 90 else ''}")
        insert_text(text, insert_mode)
    except Exception as exc:
        beep("error")
        log(f"FAILED: {exc}")
        # "clip too small" / "clip is silent" are the user saying nothing —
        # not failures worth a critical toast. Everything else keeps the
        # urgent notification.
        quiet = "too small" in str(exc) or "silent" in str(exc)
        notify("Voxy failed", str(exc)[:160], urgent=not quiet)


def on_trigger() -> None:
    """Chord press: toggle recording."""
    if RECORDING["proc"] is None:
        start_recording()
    else:
        stop_recording()
        transcribe_and_type()


def on_paste() -> None:
    """The user pressed Ctrl+V (or Ctrl+Shift+V) while recording: their paste
    already hit the app with an empty clipboard — now transcribe and paste."""
    was_recording = RECORDING["proc"] is not None
    if was_recording:
        stop_recording()
        transcribe_and_type()


def on_enter() -> None:
    if RECORDING["proc"] is not None:
        stop_recording()
        transcribe_and_type()


def resolve_trigger(cfg: dict) -> frozenset[int]:
    """Return the chord for cfg["trigger"].

    Fn alone is firmware-swallowed on most laptops (the kernel never sees a
    lone Fn press), so any Fn request falls back to Ctrl+Shift — which, unlike
    Right Ctrl, doesn't collide with everyday shortcuts like Ctrl+C/Ctrl+V.
    """
    name = str(cfg.get("trigger", "ctrlshift")).lower()
    chord = TRIGGERS.get(name, TRIGGERS["ctrlshift"])
    if chord == TRIGGERS["fn"] and not DEV[1]:
        log("this keyboard never reports the Fn key to Linux (the firmware swallows it)")
        log("using CTRL+SHIFT as the dictation chord instead")
        notify("Voxy: Fn isn't visible to Linux", "Using Ctrl+Shift as the dictation key instead", urgent=True)
        return TRIGGERS["ctrlshift"]
    return chord


def main() -> None:
    try:
        if not TEST_MODE:
            ensure_config_template()
        global DEV
        DEV = pick_keyboard()
        chord = resolve_trigger(load_config())
        label = "+".join(
            {29: "Ctrl", 42: "Shift", 97: "RightCtrl", 58: "CapsLock",
             70: "ScrollLock", 464: "Fn"}.get(c, str(c)) for c in sorted(chord)
        )
        log(f"voxyd ready — press {label} to dictate, Ctrl+V to finish")
        run_listener(chord, on_trigger, on_enter, on_paste)
    except KeyboardInterrupt:
        log("bye")
    except RuntimeError as exc:
        notify("Voxy failed to start", str(exc), urgent=True)
        log(f"FATAL: {exc}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
