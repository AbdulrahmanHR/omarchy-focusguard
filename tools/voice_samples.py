#!/usr/bin/env python3
"""TEMPORARY: voice samples for the Military profile, to pick one by ear. Delete after.

Every sample says the same two lines in the same place at the same loudness, without
the drum and bugle signals. Everything is spoken by Kokoro's own voices, blended; no
recording is used.

A Kokoro voice is 256 numbers: the first half is mostly the sound of the voice, the
second half mostly how it performs (pitch, stress, pace). So a deep voice can borrow a
forceful delivery. Some samples then get their pitch pushed on the key word, and all get the
marks of vocal effort: a brighter tone, a hard cut at the end, and in some a little growl.

Needs what make_airplane_sounds.py needs, plus the rubberband command and libmp3lame.
  ~/.local/share/readaloud/venv/bin/python tools/voice_samples.py [output folder] [sample ...]
"""

import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import soundfile

from make_airplane_sounds import KOKORO_DIR, LEAD_SEC, RATE, VOICE_RATE, band, compress, echo
from make_military_sounds import ROOMS, SOUNDS, finish, order

# The parade ground of the Military set, but open down to 110 Hz: the set cuts at 200 Hz,
# which takes away most of the body of a deep voice.
LOW, HIGH = 110, 5500
BETWEEN_LINES = 0.55
HOP = 0.005

# Phrases are spoken one by one: (phonemes, speed, pause after, push or None).
# A push moves the pitch the model already speaks, in semitones: (before the key word, at
# its top, at its end). The key word is the last one with a clear vowel.
# size: below 1 makes the speaker bigger (longer throat). bright: dB added above 1.5 kHz.
SAMPLES = {
    # Deep American: a hard bark, pushed up on the key word and dropped at its end.
    "1-drill-instructor": {
        "sound": {"am_fenrir": 0.65, "am_onyx": 0.35}, "delivery": {"am_fenrir": 0.7, "am_santa": 0.3},
        "size": 0.95, "bright": 13, "growl": 0.14, "punch": 3.0,
        "lines": [
            [("ˈaɪz!", 1.15, 0.12, (0, 0, -1)), ("fɹˈʌːnt!", 1.05, 0, (0, 3, -3))],
            [("ˌɔn jʊɹ fˈiːt!", 1.08, 0.30, (-1, 4, 0)),
             ("stˈænd ˈʌp!", 1.10, 0.12, (-1, 1, -3)), ("ænd stɹˈɛtʃ!", 1.08, 0, (-1, 0, -2))],
        ],
    },
    # Only the model: a full shout in one breath, nothing bent afterwards.
    "2-full-shout": {
        "sound": {"am_adam": 0.5, "am_fenrir": 0.5}, "delivery": {"am_santa": 0.55, "am_fenrir": 0.45},
        "size": 0.97, "bright": 8, "growl": 0.0, "punch": 1.5,
        "lines": [
            [("ˈaɪz fɹˈʌnt!", 1.05, 0, None)],
            [("ˌɔn jʊɹ fˈiːt!", 1.05, 0.28, None), ("stˈænd ˈʌp ænd stɹˈɛtʃ!", 1.08, 0, None)],
        ],
    },
    # A British sergeant major: a long warning word, a gap, then a short high crack.
    "3-sergeant-major": {
        "sound": {"bm_george": 0.6, "bm_lewis": 0.4}, "delivery": {"bm_george": 0.5, "am_santa": 0.5},
        "size": 0.95, "bright": 9, "growl": 0.06, "punch": 2.5,
        "lines": [
            [("ˈaɪz!", 0.80, 0.20, (0, 0, 3)), ("fɹˈʌnt!", 1.20, 0, (0, 1.5, 0))],
            [("ˌɒn jɔː fˈiːt!", 1.00, 0.34, (-1, 1, 0)),
             ("stˈand ˈʌp!", 1.10, 0.14, (0, 0, -1)), ("and stɹˈɛtʃ!", 1.10, 0, (0, -2, -3))],
        ],
    },
    # The lowest and roughest: less height, more gravel, with a quiet second layer below.
    "4-gravel": {
        "sound": {"am_fenrir": 0.4, "am_onyx": 0.3, "bm_lewis": 0.3}, "delivery": {"am_fenrir": 0.6, "am_adam": 0.4},
        "size": 0.90, "bright": 12, "growl": 0.26, "punch": 2.5, "layer": 0.15,
        "lines": [
            [("ˈaɪz!", 1.10, 0.13, (0, 0, 0)), ("fɹˈʌnt!", 1.00, 0, (0, 1, -3))],
            [("ˌɔn jʊɹ fˈiːt!", 1.05, 0.30, (-1, 1, -2)),
             ("stˈænd ˈʌp!", 1.05, 0.12, (0, 1, -2)), ("ænd stɹˈɛtʃ!", 1.02, 0, (0, 0, -3))],
        ],
    },
}


def pitch_track(x):
    """Pitch in Hz every HOP seconds, 0 where there is no voice."""
    x = np.convolve(x, np.hanning(17) / np.hanning(17).sum(), "same")[::4]
    # A first look finds the speaker's range; the second stays inside it, so no octave jumps.
    first = track(x, 65, 420)
    middle = np.median(first[first > 0])
    return track(x, max(60, 0.4 * middle), min(420, 1.7 * middle))


def track(x, low, high):
    rate = RATE // 4
    size, step, longest = int(0.04 * rate), int(HOP * rate), int(rate / low)
    lags = np.arange(int(rate / high), longest + 1)
    # The sound around the edges is quiet, not absent.
    x = np.pad(x, (size // 2, size // 2 + longest + 1))
    match, power = [], []
    for i in range(0, len(x) - size - longest - 1, step):
        a, b = x[i : i + size], x[i : i + size + longest]
        total = np.concatenate([[0], np.cumsum(b * b)])
        match.append((np.correlate(b, a, "valid") / np.sqrt((a @ a) * (total[size:] - total[:-size]) + 1e-9))[lags])
        power.append(np.sqrt(a @ a / size))
    match, power = np.array(match), np.array(power)
    # The best path through the lags: steady pitch, and the shorter lag when in doubt.
    score = match - 0.10 * np.log2(lags / lags[0])
    jump = 0.9 * np.abs(np.log2(lags)[:, None] - np.log2(lags)[None])
    best, back = score[0], []
    for row in score[1:]:
        options = best[None] - jump
        back.append(options.argmax(1))
        best = options.max(1) + row
    path = [int(best.argmax())]
    for row in back[::-1]:
        path.append(int(row[path[-1]]))
    path = np.clip(np.array(path[::-1]), 1, len(lags) - 2)
    at = np.arange(len(path))
    left, middle, right = match[at, path - 1], match[at, path], match[at, path + 1]
    # Between two lags: the top of the curve through the three nearest points.
    offset = np.clip(0.5 * (left - right) / np.minimum(left - 2 * middle + right, -1e-6), -0.5, 0.5)
    voiced = (middle > 0.5) & (power > 0.05 * power.max())
    return np.where(voiced, rate / (lags[path] + offset), 0.0)


def runs(pitch, shortest=0.045, gap=0.035):
    """(first, stop) of each voiced stretch, in steps of HOP; tiny breaks do not count."""
    marks = np.flatnonzero(np.diff(np.concatenate([[0], pitch > 0, [0]])))
    joined = []
    for a, b in zip(marks[::2], marks[1::2]):
        if joined and (a - joined[-1][1]) * HOP <= gap:
            joined[-1][1] = b
        else:
            joined.append([a, b])
    return [(a, b) for a, b in joined if (b - a) * HOP >= shortest]


def key_word(x, pitch):
    """(start, end) in seconds of the last word with a clear vowel."""
    size = int(0.02 * RATE)
    level = np.sqrt(np.convolve(x * x, np.ones(size) / size, "same"))
    step = int(HOP * RATE)
    clear = [a for a, b in runs(pitch) if (b - a) * HOP >= 0.06 and level[a * step : b * step].max() > 0.6 * level.max()]
    start = clear[-1]
    first = int(start * HOP * RATE)
    below = np.flatnonzero(level[first:] < 0.16 * level[first:].max())
    below = below[below > 0.08 * RATE]
    return first / RATE, (first + below[0] if len(below) else len(x)) / RATE


def bend(x, pitch, push, by=0.0):
    """Push the pitch by a few semitones along the phrase; the vowels keep their colour."""
    start, end = key_word(x, pitch)
    before, top, last = push
    t = np.arange(len(x) // 160) * 160 / RATE
    span = end - start
    # Up fast, held for a moment, then down until the word is over.
    shift = by + np.interp(t, [start - 0.05, start + 0.02, start + 0.2 * span, start + 0.45 * span, end],
                           [before, 0.6 * top + 0.4 * before, top, top, last])
    with tempfile.TemporaryDirectory() as folder:
        source, target, table = (str(Path(folder) / n) for n in ("in.wav", "out.wav", "map"))
        soundfile.write(source, x, RATE, subtype="FLOAT")
        Path(table).write_text("".join(f"{i * 160} {s:.3f}\n" for i, s in enumerate(shift)))
        subprocess.run(["rubberband", "-q", "-3", "-F", "-t", "1", "--pitchmap", table, source, target],
                       check=True, stderr=subprocess.DEVNULL)
        out, _ = soundfile.read(target)
    return np.pad(out, (0, max(0, len(x) - len(out))))[: len(x)]


def rough(x, pitch, depth):
    """Growl: every second beat of the vocal folds is weaker, a little unevenly."""
    t = np.arange(len(x)) / (HOP * RATE)
    known = np.flatnonzero(pitch)
    hz = np.interp(t, known, pitch[known])
    wander = np.interp(t, np.arange(len(pitch) + 1), np.random.default_rng(3).standard_normal(len(pitch) + 1))
    phase = 2 * np.pi * np.cumsum(hz * (1 + 0.03 * wander)) / RATE
    on = np.convolve(np.interp(t, np.arange(len(pitch)), (pitch > 0).astype(float)), np.ones(640) / 640, "same")
    return x * (1 - depth * on * (0.5 + 0.5 * np.cos(phase / 2)) * (1 + 0.3 * wander))


def effort(x, bright):
    """A loud voice is not a quiet one turned up: the vowels open and the top gets strong."""
    size = len(x) + RATE // 4
    f = np.maximum(np.fft.rfftfreq(size, 1 / RATE), 1)
    gain = bright / (1 + (1500 / f) ** 3) + 0.4 * bright * np.exp(-((np.log2(f / 850) / 0.5) ** 2))
    return np.fft.irfft(np.fft.rfft(x, size) * 10 ** (gain / 20), size)[: len(x)]


def spoken(kokoro, spec, style, phonemes, speed, push):
    """One phrase from the model, sized and bent, before anything is done to its tone."""
    size = spec["size"]
    audio, _ = kokoro.create(phonemes, voice=style, speed=speed / size, is_phonemes=True)
    audio = np.asarray(audio, dtype=np.float64).ravel()
    # 24000 to RATE, slowed a touch by "size", which lowers throat and pitch together.
    length = int(len(audio) * RATE / VOICE_RATE / size)
    spectrum = np.fft.rfft(audio)
    keep = min(len(spectrum), length // 2 + 1)
    x = np.fft.irfft(spectrum[:keep], length) * length / len(audio)
    loud = np.flatnonzero(np.abs(x) > 0.008 * np.abs(x).max())
    x = x[max(0, loud[0] - 200) : loud[-1] + 200]
    pitch = pitch_track(x)
    deep = np.zeros(len(x))
    if spec.get("layer"):
        # The same phrase five semitones lower, kept under the voice.
        deep = spec["layer"] * bend(x, pitch, push, by=-5)
    if push:
        x = bend(x, pitch, push)
        pitch = pitch_track(x)
    return x, deep, pitch


def phrase(kokoro, spec, style, phonemes, speed, push):
    """One phrase: spoken, made loud, cut short."""
    x, deep, pitch = spoken(kokoro, spec, style, phonemes, speed, push)
    start, end = key_word(x, pitch)
    if spec["growl"]:
        x = rough(x, pitch, spec["growl"])
    x = compress(band(effort(x + deep, spec["bright"]), LOW, HIGH))
    drive = ROOMS["parade"]["drive"]
    x = band(np.tanh(drive * x / np.abs(x).max()) / np.tanh(drive), LOW, HIGH)
    # The key word is hit harder than what leads up to it.
    if start > 0.15:
        x *= 10 ** (np.interp(np.arange(len(x)) / RATE, [start - 0.10, start - 0.02], [-spec["punch"], 0]) / 20)
    # The breath after the last sound goes: clipped, not trailing off.
    x = x[: min(len(x), int((end + 0.16) * RATE))]
    x[:96] *= np.linspace(0, 1, 96)
    x[-960:] *= np.linspace(1, 0, 960) ** 2
    return x


def style_of(kokoro, spec):
    def blend(shares):
        return sum(share * kokoro.voices[name] for name, share in shares.items())

    style = np.array(blend(spec["sound"]))
    style[..., 128:] = blend(spec["delivery"])[..., 128:]
    return style.astype(np.float32)


def silence(seconds):
    return np.zeros(int(seconds * RATE))


def parade(parts):
    room = ROOMS["parade"]
    out = np.concatenate([silence(LEAD_SEC + 0.05), *parts, silence(0.42)])
    out = echo(out, room["echo"], room["echo_sec"])
    out[-6400:] *= 0.5 + 0.5 * np.cos(np.linspace(0, np.pi, 6400))
    return finish(out, 220.0)


def sample(kokoro, name):
    spec = SAMPLES[name]
    style = style_of(kokoro, spec)
    parts = []
    for line in spec["lines"]:
        for phonemes, speed, pause, push in line:
            parts += [phrase(kokoro, spec, style, phonemes, speed, push), silence(pause)]
        parts.append(silence(BETWEEN_LINES))
    return parade(parts[:-1])


def current(kokoro):
    """Today's voice, made as the Military set makes it."""
    first = order(SOUNDS["drift"], kokoro)
    second = order({**SOUNDS["stand"], "line": "On your feet! Stand up and stretch."}, kokoro)
    return parade([first, silence(BETWEEN_LINES), second])


def make(job):
    import onnxruntime
    from kokoro_onnx import Kokoro

    folder, name = job
    # As load_voice, with fewer threads: four of these run side by side.
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 2
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    session = onnxruntime.InferenceSession(
        str(KOKORO_DIR / "kokoro-v1.0.onnx"), options, providers=["CPUExecutionProvider"])
    kokoro = Kokoro.from_session(session, str(KOKORO_DIR / "voices-v1.0.bin"))
    audio = current(kokoro) if name == "0-current" else sample(kokoro, name)
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "f32le", "-ar", str(RATE), "-ac", "1",
         "-i", "-", "-c:a", "libmp3lame", "-b:a", "160k", "-map_metadata", "-1", str(folder / f"{name}.mp3")],
        input=audio.astype("<f4").tobytes(), check=True,
    )
    return f"{name}: {len(audio) / RATE:.2f} s"


def main():
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parents[2] / "voice-samples")
    folder.mkdir(parents=True, exist_ok=True)
    names = sys.argv[2:] or ["0-current", *SAMPLES]
    with ProcessPoolExecutor(4) as pool:
        for done in pool.map(make, [(folder, name) for name in names]):
            print(done, flush=True)


if __name__ == "__main__":
    main()
