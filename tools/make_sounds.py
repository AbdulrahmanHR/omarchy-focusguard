#!/usr/bin/env python3
"""Make the default sounds in sounds/gentle/: short melodies on a soft, bell-like tone.

Each reminder has its own shape, so it can be told apart without looking.
Needs only Python. Run from the plugin root: python3 tools/make_sounds.py
The airplane profile has its own script, tools/make_airplane_sounds.py.
"""

import array
import math
import wave
from pathlib import Path

RATE = 32000
NOTES = {n: 440.0 * 2 ** ((i - 9) / 12) for i, n in enumerate("C4 C#4 D4 D#4 E4 F4 F#4 G4 G#4 A4 A#4 B4".split())}
NOTES.update({n[:-1] + "5": f * 2 for n, f in list(NOTES.items())})
NOTES["C6"] = NOTES["C5"] * 2

# name: [(start second, note, loudness)]
SOUNDS = {
    # Session done: climbs and opens up.
    "break": [(0.0, "C5", 0.8), (0.16, "E5", 0.8), (0.32, "G5", 0.85), (0.50, "C6", 0.7)],
    # Break over: a call and its answer.
    "resume": [(0.0, "G4", 0.8), (0.20, "C5", 0.9), (0.55, "G4", 0.6), (0.75, "C5", 0.7)],
    # Do something useful: two slow, friendly steps up.
    "nudge": [(0.0, "A4", 0.8), (0.34, "C#5", 0.8)],
    # Get up: rocks like a stretch.
    "stand": [(0.0, "G5", 0.6), (0.22, "D5", 0.7), (0.44, "G5", 0.6), (0.66, "D5", 0.5)],
    # Drifted: one low step down, easy to miss on purpose.
    "drift": [(0.0, "E4", 0.8), (0.26, "C4", 0.8)],
    # A limit is close: the same note twice.
    "warn": [(0.0, "B4", 0.7), (0.18, "B4", 0.7)],
    # A limit is reached: settles downward.
    "limit": [(0.0, "A4", 0.8), (0.20, "F4", 0.8), (0.40, "D4", 0.9)],
}
# (pitch ratio, share, seconds to fade): the high parts fade first, as on a real bar.
PARTS = ((1.0, 1.0, 0.42), (2.0, 0.22, 0.24), (3.98, 0.07, 0.10))
PEAK = 0.5
# Some laptop amplifiers drop the first moment of sound after silence, so a
# barely audible swell of the first note comes before the melody.
LEAD_SEC = 0.3
LEAD_LEVEL = 0.02


def render(notes):
    lead = int(LEAD_SEC * RATE)
    length = lead + int((notes[-1][0] + 1.6) * RATE)
    out = [0.0] * length
    for start, note, loud in notes:
        first = lead + int(start * RATE)
        for ratio, share, fade in PARTS:
            step = 2 * math.pi * NOTES[note] * ratio / RATE
            for i in range(length - first):
                t = i / RATE
                attack = 0.5 - 0.5 * math.cos(math.pi * min(1.0, t / 0.012))  # no click
                out[first + i] += loud * share * attack * math.exp(-t / fade) * math.sin(step * i)
    top = max(abs(v) for v in out)
    step = 2 * math.pi * NOTES[notes[0][1]] / RATE
    for i in range(lead + int(0.05 * RATE)):
        swell = min(1.0, i / lead) * min(1.0, (lead + 0.05 * RATE - i) / (0.05 * RATE))
        out[i] += top * LEAD_LEVEL * swell * math.sin(step * i)
    tail = int(0.08 * RATE)
    for i in range(tail):
        out[-1 - i] *= i / tail
    return array.array("h", (int(v / top * PEAK * 32767) for v in out))


if __name__ == "__main__":
    folder = Path(__file__).resolve().parent.parent / "sounds" / "gentle"
    folder.mkdir(parents=True, exist_ok=True)
    for name, notes in SOUNDS.items():
        with wave.open(str(folder / f"{name}.wav"), "wb") as f:
            f.setnchannels(1)
            f.setsampwidth(2)
            f.setframerate(RATE)
            f.writeframes(render(notes).tobytes())
