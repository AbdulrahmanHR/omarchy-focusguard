#!/usr/bin/env python3
"""Make the sounds in sounds/military/: a drum, bugle or radio signal, then a short order.

Everything is original: the snare, the bugle-like motifs, and the radio noises are
computed here, and the lines are spoken by Kokoro, a text-to-speech model that runs
offline. Nothing is recorded or downloaded, and no real bugle call is copied.

Needs what make_airplane_sounds.py needs; that file also holds the shared helpers.

Run from the plugin root, for example:
  ~/.local/share/readaloud/venv/bin/python tools/make_military_sounds.py [event ...]
"""

import subprocess
import sys
from pathlib import Path

import numpy as np

from make_airplane_sounds import (
    LEAD_LEVEL,
    LEAD_SEC,
    LOUDNESS,
    RATE,
    band,
    compress,
    echo,
    limit_peaks,
    load_voice,
    loudness,
    speak,
)

# How each place sounds: speech band in Hz, echo share, seconds of echo, drive, signal level.
ROOMS = {
    # The drill instructor, outdoors.
    "parade": {"band": (200, 5000), "echo": 0.13, "echo_sec": 0.55, "drive": 1.7, "signal": 0.38},
    # The field radio.
    "radio": {"band": (350, 3600), "echo": 0.03, "echo_sec": 0.12, "drive": 2.4, "signal": 0.38},
}
HISS = 0.012  # faint noise while the radio is open

# Bugle-like partials: share of each harmonic.
BRASS = (1.0, 0.62, 0.42, 0.26, 0.15, 0.08, 0.04)

# signals: (what, start second, ...), counted from the start of the sound.
#   ("bugle", at, pitch in Hz, seconds, level)
#   ("snare", at, level)        one stroke
#   ("roll", at, seconds, level)  strokes growing up to that level
#   ("beep", at, pitch, seconds, level)
#   ("squelch", at, level)      the click of a radio opening or closing
# say_at: when the voice starts. after: signals counted from the end of the voice.
# tail: seconds kept after the last of those.
SOUNDS = {
    # Three notes that step down and settle: stand down.
    "break": {
        "room": "parade",
        "signals": [("bugle", 0.0, 587.3, 0.15, 0.9), ("bugle", 0.17, 440.0, 0.15, 0.9),
                    ("bugle", 0.34, 493.9, 0.42, 1.0)],
        "say_at": 0.90, "voice": "am_adam", "speed": 1.08,
        "line": "Mission complete! Take a break. That's an order.",
    },
    # A drum roll into two rising notes: fall in.
    "resume": {
        "room": "parade",
        "signals": [("roll", 0.0, 0.50, 0.75), ("snare", 0.52, 0.9),
                    ("bugle", 0.52, 329.6, 0.14, 0.8), ("bugle", 0.68, 440.0, 0.32, 0.9)],
        "say_at": 1.12, "voice": "am_adam", "speed": 1.12,
        "line": "Break is over. Fall in! Those books won't read themselves.",
    },
    # Short-long, then short-long one step higher: come on, come on.
    "nudge": {
        "room": "parade",
        "signals": [("bugle", 0.0, 349.2, 0.09, 0.8), ("bugle", 0.11, 523.3, 0.20, 0.9),
                    ("bugle", 0.37, 392.0, 0.09, 0.8), ("bugle", 0.48, 587.3, 0.26, 0.9)],
        "say_at": 0.92, "voice": "am_adam", "speed": 1.12,
        "line": "Listen up! Do something useful. Scrolling is not training.",
    },
    # Rat-a-tat, then a jump up an octave: up you get.
    "stand": {
        "room": "parade",
        "signals": [("snare", 0.0, 0.6), ("snare", 0.09, 0.6), ("snare", 0.18, 0.85),
                    ("bugle", 0.32, 261.6, 0.12, 0.8), ("bugle", 0.46, 523.3, 0.30, 0.9)],
        "say_at": 0.94, "voice": "am_adam", "speed": 1.1,
        "line": "On your feet! Stand up and stretch. Your chair is dismissed.",
    },
    # Two quick drum taps, nothing else: it plays often.
    "drift": {
        "room": "parade",
        "signals": [("snare", 0.0, 0.8), ("snare", 0.085, 1.15)],
        "say_at": 0.24, "voice": "am_adam", "speed": 1.12, "tail": 0.16,
        "line": "Eyes front!",
    },
    # The radio opens, two beeps, and closes with one more.
    "warn": {
        "room": "radio",
        "signals": [("squelch", 0.0, 0.7), ("beep", 0.13, 880.0, 0.11, 0.6), ("beep", 0.30, 880.0, 0.11, 0.6)],
        "say_at": 0.55, "voice": "am_adam", "speed": 1.05,
        "line": "Your time is almost up. Bingo fuel! Return to base.",
        "after": [("beep", 0.06, 1046.5, 0.09, 0.4), ("squelch", 0.18, 0.5)],
    },
    # A drop to a lower note, then held there, each on a drum stroke: halt. Then the radio.
    "limit": {
        "room": "radio",
        "signals": [("snare", 0.0, 0.7), ("bugle", 0.0, 392.0, 0.14, 0.6),
                    ("snare", 0.19, 0.7), ("bugle", 0.19, 293.7, 0.14, 0.6),
                    ("snare", 0.38, 0.85), ("bugle", 0.38, 293.7, 0.44, 0.65),
                    ("squelch", 0.88, 0.5)],
        "say_at": 1.02, "voice": "am_adam", "speed": 1.0,
        "line": "Limit reached. Cease fire! Stand down, soldier.",
        "after": [("beep", 0.06, 1046.5, 0.09, 0.4), ("squelch", 0.18, 0.5)],
    },
}


def edges(length, rise, fall):
    """An envelope from 0 to 1 and back, with soft corners."""
    t = np.arange(length) / RATE
    x = np.clip(np.minimum(t / rise, (length / RATE - t) / fall), 0, 1)
    return 0.5 - 0.5 * np.cos(np.pi * x)


def unit(x):
    return x / np.abs(x).max()


def bugle(pitch, seconds):
    length = int((seconds + 0.05) * RATE)
    t = np.arange(length) / RATE
    # The pitch is reached from just below, then wavers a little on long notes.
    bend = 1 - 0.012 * np.exp(-t / 0.018) + 0.003 * np.sin(2 * np.pi * 5.5 * t) * np.clip((t - 0.15) / 0.15, 0, 1)
    phase = 2 * np.pi * pitch * np.cumsum(bend) / RATE
    # Higher harmonics speak later, which is what makes it brass and not an organ.
    out = sum(share * (1 - np.exp(-t / (0.006 * n))) * np.sin(n * phase) for n, share in enumerate(BRASS, 1))
    return unit(out * edges(length, 0.018, 0.07))


def snare(seed):
    length = int(0.16 * RATE)
    t = np.arange(length) / RATE
    wires = unit(band(np.random.default_rng(seed).standard_normal(length), 900, 4500))
    skin = np.sin(2 * np.pi * 185 * t)
    out = wires * np.exp(-t / 0.040) + 0.8 * skin * np.exp(-t / 0.030)
    return unit(out * edges(length, 0.003, 0.03))


def squelch():
    length = int(0.085 * RATE)
    noise = band(np.random.default_rng(11).standard_normal(length), 700, 2600)
    return 0.55 * unit(noise) * edges(length, 0.008, 0.025)


def beep(pitch, seconds):
    length = int(seconds * RATE)
    t = np.arange(length) / RATE
    return np.sin(2 * np.pi * pitch * t) * edges(length, 0.012, 0.025)


def pieces(signal):
    """(start second, samples) for each thing a signal plays."""
    what, at, *rest = signal
    if what == "bugle":
        pitch, seconds, level = rest
        yield at, level * bugle(pitch, seconds)
    elif what == "snare":
        yield at, rest[0] * snare(int(at * 1000))
    elif what == "roll":
        seconds, level = rest
        step = 0.047
        count = int(seconds / step)
        for i in range(count):
            yield at + i * step, level * (0.2 + 0.6 * i / count) * snare(100 + i)
    elif what == "beep":
        pitch, seconds, level = rest
        yield at, level * beep(pitch, seconds)
    else:
        yield at, rest[0] * squelch()


def lay(track, signals, offset):
    for signal in signals:
        for at, samples in pieces(signal):
            first = offset + int(at * RATE)
            piece = samples[: len(track) - first]
            track[first : first + len(piece)] += piece


def order(spec, kokoro):
    """The spoken line, made to sound like its place."""
    room = ROOMS[spec["room"]]
    voice = speak(kokoro, spec["line"], spec["voice"], spec["speed"])
    voice = compress(band(voice, *room["band"]))
    voice = np.tanh(room["drive"] * voice / np.abs(voice).max()) / np.tanh(room["drive"])
    return band(voice, *room["band"])


def mix(spec, voice):
    """The signals and the voice on their own tracks, before the room and the loudness."""
    room = ROOMS[spec["room"]]
    lead = int(LEAD_SEC * RATE)
    start = lead + int(spec["say_at"] * RATE)
    stop = start + len(voice)
    after = spec.get("after", [])
    last = max([at + 0.1 for _, at, *_ in after], default=0)
    tail = spec.get("tail", 0.15 + 0.5 * room["echo_sec"])
    length = stop + int((last + tail) * RATE)

    signals = np.zeros(length)
    lay(signals, spec["signals"], lead)
    # What still rings steps back while the voice speaks.
    ramp = int(0.15 * RATE)
    duck = np.ones(length)
    duck[start - ramp : start] = np.linspace(1, 0.3, ramp)
    duck[start:stop] = 0.3
    signals *= room["signal"] * duck
    closing = np.zeros(length)
    lay(closing, after, stop)
    signals += room["signal"] * closing

    if spec["room"] == "radio":
        first = lead + int([s for s in spec["signals"] if s[0] == "squelch"][-1][1] * RATE)
        end = stop + int(last * RATE)
        hiss = unit(band(np.random.default_rng(5).standard_normal(end - first), 500, 3000))
        signals[first:end] += HISS * hiss * edges(end - first, 0.05, 0.05)

    spoken = np.zeros(length)
    spoken[start:stop] = voice
    return signals, spoken


def finish(out, lead_hz):
    """Bring to the shared loudness and add the faint swell that wakes the amplifier."""
    gain = 1.0
    for _ in range(20):
        done = limit_peaks(gain * out)
        gain *= 10 ** ((LOUDNESS - loudness(done)) / 20)
    done = limit_peaks(gain * out)
    end = int((LEAD_SEC + 0.05) * RATE)
    i = np.arange(end)
    swell = np.minimum(1, i / (LEAD_SEC * RATE)) * np.minimum(1, (end - i) / (0.05 * RATE))
    done[:end] += np.abs(done).max() * LEAD_LEVEL * swell * np.sin(2 * np.pi * lead_hz * i / RATE)
    return done


def render(spec, kokoro):
    room = ROOMS[spec["room"]]
    signals, spoken = mix(spec, order(spec, kokoro))
    out = echo(signals + spoken, room["echo"], room["echo_sec"])
    fade = int(min(0.2, spec.get("tail", 0.2)) * RATE)
    out[-fade:] *= 0.5 + 0.5 * np.cos(np.linspace(0, np.pi, fade))
    return finish(out, next((s[2] for s in spec["signals"] if s[0] == "bugle"), 220.0))


def main():
    folder = Path(__file__).resolve().parent.parent / "sounds" / "military"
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
