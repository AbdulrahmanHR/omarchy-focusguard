#!/usr/bin/env python3
"""Make the sounds in sounds/airplane/: a chime or tone, then a short spoken line.

Everything is original: the chimes are computed here and the lines are spoken by
Kokoro, a text-to-speech model that runs offline. Nothing is recorded or downloaded.

Only needed to change the sounds; FocusGuard itself just plays the finished files.
  - Python with numpy, onnxruntime and kokoro-onnx (github.com/thewh1teagle/kokoro-onnx)
  - kokoro-v1.0.onnx and voices-v1.0.bin from that project's releases, in
    $KOKORO_DIR (default: ~/.local/share/readaloud/kokoro)
  - ffmpeg with libvorbis

Run from the plugin root, with the Python that has those packages, for example:
  ~/.local/share/readaloud/venv/bin/python tools/make_airplane_sounds.py [event ...]
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import numpy as np

RATE = 32000
VOICE_RATE = 24000  # what Kokoro makes
KOKORO_DIR = Path(os.environ.get("KOKORO_DIR", "~/.local/share/readaloud/kokoro")).expanduser()

LOUDNESS = -18.0  # LUFS, the same as the gentle profile
PEAK = 0.45  # about -7 dBFS, so the encoded file stays below -5 dBTP
LEAD_SEC = 0.3  # faint swell first: some amplifiers drop the first moment after silence
LEAD_LEVEL = 0.02

# Ringing chimes: (pitch ratio, share, seconds to fade).
HALL = ((1.0, 1.0, 0.50), (2.0, 0.30, 0.30), (3.0, 0.10, 0.16), (4.2, 0.05, 0.07))
CABIN = ((1.0, 1.0, 0.45), (2.0, 0.10, 0.20), (3.0, 0.04, 0.10))
# Steady cockpit tones: (pitch ratio, share).
COCKPIT = ((1.0, 1.0), (2.0, 0.25), (3.0, 0.18), (5.0, 0.04))

# How each room sounds: speech band in Hz, echo share, seconds of echo, drive, chime level.
ROOMS = {
    "terminal": {"band": (240, 6000), "echo": 0.30, "echo_sec": 1.1, "drive": 1.2, "chime": 0.68},
    "cabin": {"band": (300, 5000), "echo": 0.12, "echo_sec": 0.35, "drive": 1.5, "chime": 0.55},
    "cockpit": {"band": (400, 3800), "echo": 0.05, "echo_sec": 0.15, "drive": 2.5, "chime": 0.55},
}

# tones: (start second, pitch in Hz, seconds long; None lets it ring).
# say_at: when the voice starts, counted from the first tone.
# repeat: a short call said several times, with "gap" seconds of silence (below 0 they
# overlap). It comes after the line, "before" seconds later, or "after" seconds ahead of it.
SOUNDS = {
    # Three notes climbing: arrived.
    "break": {
        "room": "terminal", "tones": [(0.0, 392.0, None), (0.17, 523.3, None), (0.34, 659.3, None)],
        "say_at": 0.95, "voice": "bf_emma", "speed": 1.1,
        "line": "Your focus flight has landed. Please enjoy your break.",
    },
    # Three notes falling, the usual "listen, please" of a gate.
    "resume": {
        "room": "terminal", "tones": [(0.0, 784.0, None), (0.22, 659.3, None), (0.44, 523.3, None)],
        "say_at": 1.15, "voice": "bf_emma", "speed": 1.0,
        "line": "Now boarding: your next focus session.",
    },
    # High then low, slow and soft: a gate call.
    "nudge": {
        "room": "terminal", "tones": [(0.0, 880.0, None), (0.36, 698.5, None)],
        "say_at": 1.05, "voice": "bf_emma", "speed": 1.15,
        "line": "Attention please. The boarding gate to usefulness is now open.",
    },
    # One single ding: the seatbelt sign.
    "stand": {
        "room": "cabin", "tones": [(0.0, 587.3, None)],
        "say_at": 0.90, "voice": "bf_emma", "speed": 1.0,
        "line": "The seatbelt sign is off. Please stand up and stretch.",
    },
    # Two short low tones.
    "drift": {
        "room": "cockpit", "tones": [(0.0, 370.0, 0.12), (0.19, 370.0, 0.12)],
        "say_at": 0.52, "voice": "bm_george", "speed": 1.05,
        "line": "Check heading.",
    },
    # Two short high tones.
    "warn": {
        "room": "cockpit", "tones": [(0.0, 659.3, 0.11), (0.19, 659.3, 0.11)],
        "say_at": 0.52, "voice": "bm_george", "speed": 1.05,
        "line": "Prepare to land.",
        "repeat": {"line": "Low fuel!", "speed": 1.5, "times": 2, "gap": -0.06, "after": 0.14},
    },
    # Two tones taking turns, high and low.
    "limit": {
        "room": "cockpit",
        "tones": [(0.0, 587.3, 0.13), (0.15, 440.0, 0.13), (0.30, 587.3, 0.13), (0.45, 440.0, 0.13)],
        "say_at": 0.80, "voice": "bm_george", "speed": 1.2,
        "line": "Limit reached.",
        # As in a fighter jet: one clipped call, the same clip again right away.
        "repeat": {"line": "Pull up!", "speed": 1.5, "times": 2, "before": 0.16, "gap": 0.07},
    },
}


def load_voice():
    import onnxruntime
    from kokoro_onnx import Kokoro

    session = onnxruntime.InferenceSession(str(KOKORO_DIR / "kokoro-v1.0.onnx"), providers=["CPUExecutionProvider"])
    return Kokoro.from_session(session, str(KOKORO_DIR / "voices-v1.0.bin"))


def speak(kokoro, line, voice, speed, floor=0.01, margin_sec=0.03):
    """The line at RATE, without the silence around it."""
    audio, _ = kokoro.create(line, voice=voice, speed=speed, lang="en-gb" if voice[0] == "b" else "en-us")
    audio = np.asarray(audio, dtype=np.float64).ravel()
    loud = np.flatnonzero(np.abs(audio) > floor * np.abs(audio).max())
    margin = int(margin_sec * VOICE_RATE)
    audio = audio[max(0, loud[0] - margin) : loud[-1] + margin]
    fade = np.linspace(0, 1, margin)
    audio[:margin] *= fade
    audio[-margin:] *= fade[::-1]
    size = len(audio) - len(audio) % 3  # 24000 to 32000 is 3 to 4
    spectrum = np.fft.rfft(audio[:size])
    return np.fft.irfft(spectrum, size * 4 // 3) * 4 / 3


def band(x, low, high):
    """Keep low..high Hz, with soft edges."""
    size = len(x) + RATE // 4
    f = np.fft.rfftfreq(size, 1 / RATE)
    gain = 1 / np.sqrt(1 + (low / np.maximum(f, 1e-3)) ** 6) / np.sqrt(1 + (f / high) ** 8)
    return np.fft.irfft(np.fft.rfft(x, size) * gain, size)[: len(x)]


def compress(x):
    """Even out loud and quiet syllables, as an announcement system does."""
    window = np.hanning(int(0.03 * RATE))
    level = np.sqrt(np.convolve(x * x, window / window.sum(), "same") + 1e-12)
    knee = 0.35 * level.max()
    gain = (np.maximum(level, 0.15 * level.max()) / knee) ** -0.5
    return x * gain


def echo(x, share, seconds):
    """A small room: fading noise that starts a moment after the sound."""
    noise = np.random.default_rng(7).standard_normal(int(seconds * RATE))
    noise *= np.exp(-6.9 * np.arange(len(noise)) / len(noise))
    noise = band(noise, 300, 3500)
    noise /= np.sqrt(np.sum(noise**2))
    delay = int(0.018 * RATE)
    size = len(x) + len(noise)
    wet = np.fft.irfft(np.fft.rfft(x, size) * np.fft.rfft(noise, size), size)[: len(x)]
    out = x.copy()
    out[delay:] += share * wet[: len(x) - delay]
    return out


def tone(pitch, seconds, room, length):
    t = np.arange(length) / RATE
    if seconds is None:
        parts = HALL if room == "terminal" else CABIN
        out = sum(share * np.exp(-t / fade) * np.sin(2 * np.pi * pitch * r * t) for r, share, fade in parts)
        return out * (0.5 - 0.5 * np.cos(np.pi * np.minimum(1, t / 0.010)))
    out = sum(share * np.sin(2 * np.pi * pitch * r * t) for r, share in COCKPIT)
    edge = np.clip(np.minimum(t / 0.012, (seconds - t) / 0.030), 0, 1)
    return out * (0.5 - 0.5 * np.cos(np.pi * edge))


def limit_peaks(x):
    """Turn loud moments down smoothly so no sample passes PEAK."""
    half = int(0.004 * RATE)
    need = np.minimum(1, PEAK / np.maximum(np.abs(x), 1e-9))
    padded = np.pad(need, 2 * half, constant_values=1.0)
    lowest = np.lib.stride_tricks.sliding_window_view(padded, 2 * half + 1).min(axis=1)
    window = np.hanning(2 * half + 3)[1:-1]
    return x * np.convolve(lowest, window / window.sum(), "valid")


def loudness(x):
    text = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-f", "f32le", "-ar", str(RATE), "-ac", "1", "-i", "-",
         "-af", "ebur128", "-f", "null", "-"],
        input=x.astype("<f4").tobytes(), capture_output=True, check=True,
    ).stderr.decode()
    return float(re.findall(r"I:\s+(-?[\d.]+) LUFS", text)[-1])


def render(spec, kokoro):
    room = ROOMS[spec["room"]]
    voice = speak(kokoro, spec["line"], spec["voice"], spec["speed"])
    if "repeat" in spec:
        again = spec["repeat"]
        call = speak(kokoro, again["line"], spec["voice"], again["speed"], 0.04, 0.012)
        print(f"  {again['line']} {len(call) / RATE:.2f} s each")
        call *= np.abs(voice).max() / np.abs(call).max()
        step = len(call) + int(again["gap"] * RATE)
        calls = np.zeros(step * (again["times"] - 1) + len(call) + max(0, int(again["gap"] * RATE)))
        for i in range(again["times"]):
            calls[i * step : i * step + len(call)] += call
        pause = np.zeros(int(again.get("after", again.get("before")) * RATE))
        voice = np.concatenate([calls, pause, voice] if "after" in again else [voice, pause, calls])
    voice = compress(band(voice, *room["band"]))
    voice = np.tanh(room["drive"] * voice / np.abs(voice).max()) / np.tanh(room["drive"])
    voice = band(voice, *room["band"])

    lead, start = int(LEAD_SEC * RATE), int((LEAD_SEC + spec["say_at"]) * RATE)
    length = start + len(voice) + int((0.15 + 0.5 * room["echo_sec"]) * RATE)
    chime = np.zeros(length)
    for at, pitch, seconds in spec["tones"]:
        first = lead + int(at * RATE)
        chime[first:] += tone(pitch, seconds, spec["room"], length - first)
    out = room["chime"] * chime / np.abs(chime).max()
    # The chime steps back while the voice speaks.
    ramp = int(0.25 * RATE)
    out[start:] *= 0.35
    out[start - ramp : start] *= np.linspace(1, 0.35, ramp)
    out[start : start + len(voice)] += voice
    out = echo(out, room["echo"], room["echo_sec"])
    fade = int(0.2 * RATE)
    out[-fade:] *= 0.5 + 0.5 * np.cos(np.linspace(0, np.pi, fade))

    gain = 1.0
    for _ in range(6):
        done = limit_peaks(gain * out)
        gain *= 10 ** ((LOUDNESS - loudness(done)) / 20)
    done = limit_peaks(gain * out)
    end = lead + int(0.05 * RATE)
    i = np.arange(end)
    swell = np.minimum(1, i / lead) * np.minimum(1, (end - i) / (end - lead))
    done[:end] += np.abs(done).max() * LEAD_LEVEL * swell * np.sin(2 * np.pi * spec["tones"][0][1] * i / RATE)
    return done


def main():
    folder = Path(__file__).resolve().parent.parent / "sounds" / "airplane"
    folder.mkdir(parents=True, exist_ok=True)
    names = sys.argv[1:] or list(SOUNDS)
    unknown = [n for n in names if n not in SOUNDS]
    if unknown:
        sys.exit(f"Unknown event: {', '.join(unknown)}. Known: {', '.join(SOUNDS)}")
    kokoro = load_voice()
    for name in names:
        audio = render(SOUNDS[name], kokoro)
        subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "f32le", "-ar", str(RATE), "-ac", "1",
             "-i", "-", "-c:a", "libvorbis", "-q:a", "6", "-map_metadata", "-1",
             "-fflags", "+bitexact", "-flags:a", "+bitexact", str(folder / f"{name}.ogg")],
            input=audio.astype("<f4").tobytes(), check=True,
        )
        print(f"{name}: {len(audio) / RATE:.2f} s")


if __name__ == "__main__":
    main()
