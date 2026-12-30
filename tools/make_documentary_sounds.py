#!/usr/bin/env python3
"""Make the sounds in sounds/documentary/: a small nature scene and a wildlife narrator.

The student at the desk is the animal being observed. Everything is original: birds,
frogs, owls, crickets and instruments are computed here, and the lines are spoken by
Kokoro, a text-to-speech model that runs offline. Nothing is recorded or downloaded.

Needs the same things as tools/make_airplane_sounds.py, whose helpers it uses.
Run from the plugin root, for example:
  ~/.local/share/readaloud/venv/bin/python tools/make_documentary_sounds.py [event ...]
"""

import subprocess
import sys
from pathlib import Path

import numpy as np

from make_airplane_sounds import (
    LEAD_LEVEL, LEAD_SEC, LOUDNESS, RATE, band, compress, echo, limit_peaks, load_voice, loudness, speak,
)

VOICE = "bm_lewis"  # a low, unhurried narrator, unlike either airplane voice
S_CEILING = 0.022  # loudest "s" allowed above 4.5 kHz, as a share of the voice's peak
SCENE_DB = -5.0  # the loudest moment of the scene, compared with ordinary speech
DUCK = 0.34  # the scene steps back to this while the narrator speaks


# The scene. Every sound starts softly, and the whole scene is filtered above 6.5 kHz.

def times(seconds):
    return np.arange(int(seconds * RATE)) / RATE


def edges(t, rise, fall):
    """0 to 1 and back, with rounded corners."""
    end = t[-1]
    x = np.clip(np.minimum(t / rise, (end - t) / fall), 0, 1)
    return 0.5 - 0.5 * np.cos(np.pi * x)


def glide(points, t):
    """A sine phase whose pitch goes through (share of the length, Hz) points."""
    at, hz = zip(*points)
    pitch = np.interp(t / t[-1], at, hz)
    return 2 * np.pi * np.cumsum(pitch) / RATE


def kalimba(pitch, seconds=0.9):
    t = times(seconds)
    out = np.sin(2 * np.pi * pitch * t) * np.exp(-t / 0.32)
    out += 0.12 * np.sin(2 * np.pi * pitch * 2 * t) * np.exp(-t / 0.15)
    out += 0.10 * np.sin(2 * np.pi * pitch * 5.4 * t) * np.exp(-t / 0.035)
    return out * edges(t, 0.010, 0.10)


def marimba(pitch, seconds=0.7):
    t = times(seconds)
    out = np.sin(2 * np.pi * pitch * t) * np.exp(-t / 0.20)
    out += 0.16 * np.sin(2 * np.pi * pitch * 3.93 * t) * np.exp(-t / 0.045)
    return out * edges(t, 0.012, 0.10)


def chirp(points, seconds):
    """One whistled bird note."""
    t = times(seconds)
    phase = glide(points, t)
    return (np.sin(phase) + 0.08 * np.sin(2 * phase)) * edges(t, 0.35 * seconds, 0.45 * seconds)


def songbird():
    """Two quick upward notes and a falling one."""
    out = np.zeros(int(0.55 * RATE))
    for at, points, seconds in (
        (0.00, [(0, 2100), (1, 2700)], 0.09),
        (0.13, [(0, 2300), (1, 3000)], 0.09),
        (0.27, [(0, 3000), (0.4, 2600), (1, 2000)], 0.24),
    ):
        put(out, at, chirp(points, seconds))
    return out


def woodpecker(taps):
    """Soft hollow knocks, getting quicker and quieter."""
    out = np.zeros(int(0.7 * RATE))
    t = times(0.09)
    knock = (np.sin(2 * np.pi * 620 * t) + 0.45 * np.sin(2 * np.pi * 1040 * t)) * np.exp(-t / 0.016)
    knock *= edges(t, 0.005, 0.02)
    at = 0.0
    for n in range(taps):
        put(out, at, knock, 0.93**n)
        at += 0.105 * 0.92**n
    return out


def flute(low, high, seconds):
    """A breathy bamboo pipe sliding upward: something stretching."""
    t = times(seconds)
    phase = glide([(0, low), (0.75, high), (1, high)], t)
    breath = band(np.random.default_rng(11).standard_normal(len(t)), 700, 2200)
    out = np.sin(phase) + 0.14 * np.sin(2 * phase) + 0.05 * np.sin(3 * phase) + 0.10 * breath
    return out * edges(t, 0.20, 0.30)


def croak(seconds, pitch):
    """A small frog: a low buzz cut into quick pulses."""
    t = times(seconds)
    phase = glide([(0, pitch), (1, pitch * 1.25)], t)
    out = sum(np.sin(n * phase) * np.exp(-(((n * pitch - 750) / 450) ** 2)) for n in range(1, 12))
    pulses = (0.5 - 0.5 * np.cos(2 * np.pi * 42 * t)) ** 2
    return out * pulses * edges(t, 0.030, 0.040)


def hoot(seconds, pitch):
    t = times(seconds)
    phase = glide([(0, pitch * 0.94), (0.25, pitch), (1, pitch * 0.93)], t)
    breath = band(np.random.default_rng(5).standard_normal(len(t)), pitch * 0.8, pitch * 1.3)
    out = np.sin(phase) + 0.10 * np.sin(2 * phase) + 0.05 * breath
    return out * edges(t, 0.070, 0.55 * seconds)


def drum(seconds=0.55):
    """A soft low frame drum. The overtones let small speakers play it too."""
    t = times(seconds)
    phase = glide([(0, 125), (0.2, 92), (1, 86)], t)
    out = np.sin(phase) * np.exp(-t / 0.17)
    out += 0.45 * np.sin(2.1 * phase) * np.exp(-t / 0.09) + 0.22 * np.sin(3.4 * phase) * np.exp(-t / 0.05)
    return out * edges(t, 0.014, 0.12)


def crickets(seconds):
    t = times(seconds)
    out = np.zeros(len(t))
    for pitch, every, offset, share in ((3150, 0.42, 0.0, 1.0), (2850, 0.55, 0.17, 0.6)):
        inside = (t - offset) % every
        pulses = np.where((inside < 0.14) & (t >= offset), np.sin(np.pi * (inside % 0.035) / 0.035) ** 2, 0)
        out += share * pulses * np.sin(2 * np.pi * pitch * t)
    return out * edges(t, 0.35, 0.45)


def put(into, at, sound, level=1.0):
    """Add a sound at a time in seconds, cut at the end of the buffer."""
    first = int(at * RATE)
    size = max(0, min(len(sound), len(into) - first))
    into[first : first + size] += level * sound[:size]


# Each scene gets the time the voice starts and ends and returns (start second, sound, level).
# Times are counted from the end of the lead-in.

def scene_break(start, end):
    """A happy climbing kalimba, then a bird sings."""
    notes = [(0.00, 523.3), (0.14, 659.3), (0.28, 784.0), (0.44, 1046.5)]
    return [*[(at, kalimba(p), 0.8) for at, p in notes], (end - 0.05, songbird(), 0.40)]


def scene_resume(start, end):
    """Morning bird, then marimba footsteps walking back."""
    steps = [(0.14, 392.0), (0.30, 440.0), (0.46, 392.0), (0.62, 523.3)]
    return [
        (0.0, songbird(), 0.30),
        *[(at, marimba(p), 0.9) for at, p in steps],
        (end + 0.02, marimba(392.0), 0.65), (end + 0.20, marimba(523.3), 0.65),
    ]


def scene_nudge(start, end):
    """A woodpecker asks for attention, politely."""
    return [(0.0, woodpecker(6), 0.85), (end + 0.04, woodpecker(3), 0.60)]


def scene_stand(start, end):
    """A long rising stretch, and a bird takes off."""
    return [
        (0.0, flute(392.0, 784.0, 0.95), 0.60),
        (end, chirp([(0, 1900), (1, 2800)], 0.12), 0.35), (end + 0.16, chirp([(0, 2200), (1, 3200)], 0.14), 0.25),
    ]


def scene_drift(start, end):
    """Rib-bit: the shortest one."""
    return [(0.0, croak(0.09, 190), 0.55), (0.11, croak(0.14, 230), 0.55)]


def scene_warn(start, end):
    """A distant owl in the night."""
    return [
        (0.0, hoot(0.34, 392.0), 0.75), (0.44, hoot(0.22, 370.0), 0.55), (0.66, hoot(0.50, 349.2), 0.75),
        (0.0, crickets(end + 0.45), 0.045),
    ]


def scene_limit(start, end):
    """Slow low drum, like a heartbeat, then only the crickets."""
    beats = [(0.00, 1.0), (0.22, 0.7), (0.62, 1.0), (0.84, 0.7)]
    return [
        *[(at, drum(), share) for at, share in beats],
        (end + 0.04, drum(), 0.85),
        (start + 0.6, crickets(end - start), 0.05),
    ]


# say_at: when the voice starts after the lead-in. tail: seconds left after the voice.
# swell: pitch of the faint lead-in. scene_db and duck replace SCENE_DB and DUCK.
SOUNDS = {
    "break": {"scene": scene_break, "say_at": 0.78, "speed": 1.0, "tail": 0.72, "swell": 523.3,
              "line": "Time for a break. Our student has earned a snack."},
    "resume": {"scene": scene_resume, "say_at": 0.66, "speed": 1.1, "tail": 0.48, "swell": 392.0,
               "line": "Break is over. Slowly, the student returns to the desk."},
    "nudge": {"scene": scene_nudge, "scene_db": -7.0, "say_at": 0.72, "speed": 1.0, "tail": 0.55, "swell": 620.0,
              "line": "Time for something useful. Even the ants are busy."},
    "stand": {"scene": scene_stand, "say_at": 0.80, "speed": 1.0, "tail": 0.62, "swell": 392.0,
              "line": "Time to stand up. And here comes the big stretch."},
    "drift": {"scene": scene_drift, "scene_db": -8.0, "duck": 1.0, "say_at": 0.20, "speed": 1.05, "tail": 0.04, "swell": 190.0,
              "line": "Distracted?"},
    "warn": {"scene": scene_warn, "say_at": 1.10, "speed": 1.06, "tail": 0.45, "swell": 392.0,
             "line": "Your limit is close. The student senses danger."},
    "limit": {"scene": scene_limit, "say_at": 1.22, "speed": 0.95, "tail": 0.80, "swell": 110.0,
              "line": "Limit reached. Nature has spoken."},
}


def level(x):
    """Loudness of each 50 ms of a sound."""
    size = RATE // 20
    return np.array([np.sqrt(np.mean(x[i : i + size] ** 2)) for i in range(0, len(x) - size + 1, size // 2)])


def de_ess(voice):
    """Turn the "s" sounds down, and only them: the top band is held under a ceiling."""
    size = len(voice) + RATE // 4
    f = np.fft.rfftfreq(size, 1 / RATE)
    share = 1 / (1 + (4500 / np.maximum(f, 1)) ** 10)
    top = np.fft.irfft(np.fft.rfft(voice, size) * share, size)[: len(voice)]
    window = np.hanning(int(0.008 * RATE))
    now = np.sqrt(np.convolve(top * top, window / window.sum(), "same") + 1e-12)
    ceiling = S_CEILING * np.abs(voice).max()
    gain = np.minimum(1, ceiling / now)
    return voice - top * (1 - np.convolve(gain, window / window.sum(), "same"))


def narrator(kokoro, line, speed):
    """Close and natural: full range, a little warmth, soft s sounds, gently evened out."""
    voice = speak(kokoro, line, VOICE, speed, floor=0.015, margin_sec=0.015)
    size = len(voice) + RATE // 4
    f = np.fft.rfftfreq(size, 1 / RATE)
    warmth = 1 + 0.30 / (1 + (f / 230) ** 2)
    voice = np.fft.irfft(np.fft.rfft(voice, size) * warmth, size)[: len(voice)]
    voice = compress(band(voice, 70, 8000))
    return de_ess(np.tanh(1.1 * voice / np.abs(voice).max()) / np.tanh(1.1))  # last: the steps above lift "s"


def stems(name, kokoro):
    """The narrator and the scene of one event, on the same timeline, before mastering."""
    spec = SOUNDS[name]
    voice = narrator(kokoro, spec["line"], spec["speed"])
    lead, start = int(LEAD_SEC * RATE), int((LEAD_SEC + spec["say_at"]) * RATE)
    end = spec["say_at"] + len(voice) / RATE
    length = start + len(voice) + int(spec["tail"] * RATE)

    scene = np.zeros(length)
    for at, sound, share in spec["scene"](spec["say_at"], end):
        put(scene, LEAD_SEC + at, sound, share)
    scene = band(scene, 60, 6500)
    speech = level(voice)
    speech = np.sqrt(np.mean(speech[speech > 0.1 * speech.max()] ** 2))
    scene *= speech * 10 ** (spec.get("scene_db", SCENE_DB) / 20) / level(scene).max()
    ramp = int(0.22 * RATE)
    under = spec.get("duck", DUCK)
    duck = np.ones(length)
    duck[start - ramp : start] = np.linspace(1, under, ramp)
    duck[start : start + len(voice)] = under
    back = min(ramp, length - start - len(voice))
    duck[start + len(voice) : start + len(voice) + back] = np.linspace(under, 1, back)
    duck[:lead] = 1
    scene = echo(scene * duck, 0.22, 0.8)  # open air

    said = np.zeros(length)
    said[start : start + len(voice)] = voice
    return echo(said, 0.035, 0.2), scene  # the narrator stays close to the microphone


def render(name, kokoro):
    said, scene = stems(name, kokoro)
    out = said + scene
    fade = int((0.08 if name == "drift" else 0.25) * RATE)
    out[-fade:] *= 0.5 + 0.5 * np.cos(np.linspace(0, np.pi, fade))

    gain = 1.0
    for _ in range(6):
        done = limit_peaks(gain * out)
        gain *= 10 ** ((LOUDNESS - loudness(done)) / 20)
    done = limit_peaks(gain * out)
    lead = int(LEAD_SEC * RATE)
    end = lead + int(0.05 * RATE)
    i = np.arange(end)
    swell = np.minimum(1, i / lead) * np.minimum(1, (end - i) / (end - lead))
    done[:end] += np.abs(done).max() * LEAD_LEVEL * swell * np.sin(2 * np.pi * SOUNDS[name]["swell"] * i / RATE)
    return done


def main():
    folder = Path(__file__).resolve().parent.parent / "sounds" / "documentary"
    folder.mkdir(parents=True, exist_ok=True)
    names = sys.argv[1:] or list(SOUNDS)
    unknown = [n for n in names if n not in SOUNDS]
    if unknown:
        sys.exit(f"Unknown event: {', '.join(unknown)}. Known: {', '.join(SOUNDS)}")
    kokoro = load_voice()
    for name in names:
        audio = render(name, kokoro)
        subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "f32le", "-ar", str(RATE), "-ac", "1",
             "-i", "-", "-c:a", "libvorbis", "-q:a", "6", "-map_metadata", "-1",
             "-fflags", "+bitexact", "-flags:a", "+bitexact", str(folder / f"{name}.ogg")],
            input=audio.astype("<f4").tobytes(), check=True,
        )
        print(f"{name}: {len(audio) / RATE:.2f} s")


if __name__ == "__main__":
    main()
