#!/usr/bin/env python3
"""Make the two military sets.

  sounds/military/        drum, bugle and radio signals, no speech
  sounds/military-voice/  a shorter signal, then a shouted order, all over a field radio (with --voice)

The drums, the bugle-like motifs, and the radio noises are original and computed here;
no real bugle call is copied. The orders are the raw takes in tools/military-voice/,
one file per event, spoken by Qwen3-TTS in an invented voice: make_military_takes.py
has the description, the seeds and the model. Here they only get the sound of the radio.

Needs Python with numpy, and ffmpeg with libvorbis. No speech model.

Run from the plugin root, for example:
  python3 tools/make_military_sounds.py [event ...]
  python3 tools/make_military_sounds.py --voice [event ...]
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
    echo,
    limit_peaks,
    loudness,
)

# How each place sounds: echo share, seconds of echo.
ROOMS = {
    "parade": {"echo": 0.13, "echo_sec": 0.55},  # outdoors
    "radio": {"echo": 0.03, "echo_sec": 0.12},
}
RADIO_BAND = (350, 3600)  # Hz that the field radio lets through
HISS = 0.012  # faint noise while the radio is open

# Bugle-like partials: share of each harmonic.
BRASS = (1.0, 0.62, 0.42, 0.26, 0.15, 0.08, 0.04)

# signals: (what, start second, ...), counted from the start of the sound.
#   ("bugle", at, pitch in Hz, seconds, level)
#   ("snare", at, level)        one stroke
#   ("roll", at, seconds, level)  strokes growing up to that level
#   ("beep", at, pitch, seconds, level)
#   ("squelch", at, level)      the click of a radio opening or closing
#   ("drum", at, level)         one low, heavy stroke
# In the voice set the radio opens with a click and closes with one; between them come
# the signals and, from say_at, the take. Levels are against the voice.
VOICED = {
    # Three steps down: stand down.
    "break": {"signals": [("bugle", 0.12, 587.3, 0.09, 0.3), ("bugle", 0.23, 440.0, 0.09, 0.3),
                          ("bugle", 0.34, 293.7, 0.16, 0.3)], "say_at": 0.58},
    # A short roll into two rising notes: fall in.
    "resume": {"signals": [("roll", 0.10, 0.24, 0.3), ("bugle", 0.36, 329.6, 0.09, 0.3),
                           ("bugle", 0.47, 493.9, 0.15, 0.3)], "say_at": 0.69},
    # Short-long, going up: come on.
    "nudge": {"signals": [("bugle", 0.12, 392.0, 0.07, 0.3), ("bugle", 0.21, 587.3, 0.17, 0.3)], "say_at": 0.45},
    # Rat-a-tat and a jump up an octave: up you get.
    "stand": {"signals": [("snare", 0.10, 0.25), ("snare", 0.17, 0.25), ("snare", 0.24, 0.35),
                          ("bugle", 0.34, 587.3, 0.14, 0.3)], "say_at": 0.55},
    # Two taps, nothing else: it plays often.
    "drift": {"signals": [("snare", 0.09, 0.28), ("snare", 0.17, 0.38)], "say_at": 0.31},
    # One radio beep.
    "warn": {"signals": [("beep", 0.13, 880.0, 0.09, 0.25)], "say_at": 0.36},
    # Two heavy strokes, the second under a low note: halt.
    "limit": {"signals": [("drum", 0.10, 0.45), ("drum", 0.24, 0.5), ("bugle", 0.24, 220.0, 0.19, 0.35)],
              "say_at": 0.50},
}
TAKES = Path(__file__).resolve().parent / "military-voice"

# The set without speech. Each event has its own shape, so it is known without words:
# falling, rising, short-long, a jump, two taps, a radio, a heavy stop.
SIGNALS = {
    # Slow steps down to a long low note: stand down.
    "break": [("bugle", 0.0, 587.3, 0.24, 0.9), ("bugle", 0.28, 493.9, 0.24, 0.9),
              ("bugle", 0.56, 440.0, 0.24, 0.9), ("bugle", 0.84, 293.7, 0.80, 1.0)],
    # A growing drum roll into three rising notes: fall in.
    "resume": [("roll", 0.0, 0.75, 0.8), ("snare", 0.77, 1.0),
               ("bugle", 0.77, 329.6, 0.14, 0.8), ("bugle", 0.94, 440.0, 0.14, 0.9),
               ("bugle", 1.11, 493.9, 0.50, 1.0)],
    # Short-long, then short-long one step higher, no drum: come on, come on.
    "nudge": [("bugle", 0.0, 349.2, 0.09, 0.8), ("bugle", 0.11, 523.3, 0.22, 0.9),
              ("bugle", 0.42, 392.0, 0.09, 0.8), ("bugle", 0.53, 587.3, 0.32, 1.0)],
    # Rat-a-tat, then one jump up an octave: up you get.
    "stand": [("snare", 0.0, 0.7), ("snare", 0.09, 0.7), ("snare", 0.18, 1.0),
              ("bugle", 0.34, 293.7, 0.10, 0.8), ("bugle", 0.46, 587.3, 0.38, 1.0)],
    # Two quick taps, nothing else: it plays often.
    "drift": [("snare", 0.0, 0.7), ("snare", 0.095, 1.0)],
    # The radio opens, two beeps twice, and it closes.
    "warn": [("squelch", 0.0, 0.8), ("beep", 0.14, 880.0, 0.10, 0.6), ("beep", 0.29, 880.0, 0.10, 0.6),
             ("beep", 0.62, 880.0, 0.10, 0.6), ("beep", 0.77, 880.0, 0.10, 0.6), ("squelch", 0.96, 0.7)],
    # Two heavy strokes, then a third under a low note that is held: halt.
    "limit": [("drum", 0.0, 1.0), ("bugle", 0.0, 392.0, 0.18, 0.7),
              ("drum", 0.30, 1.0), ("bugle", 0.30, 349.2, 0.18, 0.7),
              ("drum", 0.60, 1.0), ("snare", 0.60, 0.7), ("bugle", 0.60, 220.0, 0.85, 0.9)],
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


def drum():
    """A field drum: low, with a harder first moment so small speakers show it too."""
    length = int(0.32 * RATE)
    t = np.arange(length) / RATE
    skin = np.sin(2 * np.pi * (95 * t + 1.6 * (1 - np.exp(-t / 0.025)))) * np.exp(-t / 0.085)
    knock = np.sin(2 * np.pi * 310 * t) * np.exp(-t / 0.022)
    return unit((skin + 0.6 * knock) * edges(length, 0.003, 0.05))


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
    elif what == "drum":
        yield at, rest[0] * drum()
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


def take(name):
    """The spoken line, as the model said it."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(TAKES / f"{name}.flac"), "-f", "f32le", "-ar", str(RATE),
                          "-ac", "1", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, "<f4").astype(np.float64)


def render_voiced(name):
    """One sound of the set with speech."""
    spec, room = VOICED[name], ROOMS["radio"]
    voice = band(unit(take(name)), *RADIO_BAND)
    lead = int(LEAD_SEC * RATE)
    start = lead + int(spec["say_at"] * RATE)
    stop = start + len(voice)
    out = np.zeros(stop + int(0.45 * RATE))
    lay(out, [("squelch", 0.0, 0.35), *spec["signals"]], lead)
    if name != "warn":
        # Drums and bugle come over the same radio; clicks and beeps are made inside it.
        out = band(out, *RADIO_BAND)
    out[start:stop] += unit(voice)
    lay(out, [("squelch", 0.05, 0.3)], stop)
    # The faint noise of the open radio.
    end = stop + int(0.13 * RATE)
    hiss = unit(band(np.random.default_rng(5).standard_normal(end - lead), 500, 3000))
    out[lead:end] += HISS * hiss * edges(end - lead, 0.05, 0.05)
    return finish(echo(out, room["echo"], room["echo_sec"]), 880.0)


def render_signal(name):
    """One sound of the set without speech."""
    signals = SIGNALS[name]
    room = ROOMS["radio" if name == "warn" else "parade"]
    lead = int(LEAD_SEC * RATE)
    stop = lead + int(max(at + len(samples) / RATE for signal in signals for at, samples in pieces(signal)) * RATE)
    out = np.zeros(stop + int(0.30 * RATE))
    lay(out, signals, lead)
    if name == "warn":
        hiss = unit(band(np.random.default_rng(5).standard_normal(stop - lead), 500, 3000))
        out[lead:stop] += HISS * hiss * edges(stop - lead, 0.05, 0.05)
    out = echo(out, room["echo"], room["echo_sec"])
    fade = int(0.25 * RATE)
    out[-fade:] *= 0.5 + 0.5 * np.cos(np.linspace(0, np.pi, fade))
    return finish(out, next((s[2] for s in signals if s[0] in ("bugle", "beep")), 220.0))


def main():
    names = sys.argv[1:]
    spoken = "--voice" in names
    names = [n for n in names if n != "--voice"] or list(SIGNALS)
    folder = Path(__file__).resolve().parent.parent / "sounds" / ("military-voice" if spoken else "military")
    folder.mkdir(parents=True, exist_ok=True)
    unknown = [n for n in names if n not in SIGNALS]
    if unknown:
        sys.exit(f"Unknown event: {', '.join(unknown)}. Known: {', '.join(SIGNALS)}")
    for name in names:
        audio = render_voiced(name) if spoken else render_signal(name)
        subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "f32le", "-ar", str(RATE), "-ac", "1",
             "-i", "-", "-c:a", "libvorbis", "-q:a", "6", "-map_metadata", "-1",
             "-fflags", "+bitexact", "-flags:a", "+bitexact", str(folder / f"{name}.ogg")],
            input=audio.astype("<f4").tobytes(), check=True,
        )
        print(f"{name}: {len(audio) / RATE:.2f} s")


if __name__ == "__main__":
    main()
