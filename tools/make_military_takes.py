#!/usr/bin/env python3
"""Make raw takes for the orders in sounds/military-voice/, with Qwen3-TTS VoiceDesign.

Only needed to get new lines. The chosen takes are in tools/military-voice/, and
make_military_sounds.py builds the sounds from those without this model.

The voice is invented: it comes from the description below, not from a recording of
anyone. The model makes up a new voice for each take, so all lines follow one take:
FIRST is made from its seed, and every other line is spoken as its continuation.

Needs an NVIDIA GPU with 4.3 GB free, Python with qwen-tts 0.1.1 and
torch 2.11.0, and the model (Apache-2.0, 4.5 GB):
  hf download Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign --revision 5ecdb67327fd37bb2e042aab12ff7391903235d3
Other hardware or versions can give other takes from the same seeds.

  python tools/make_military_takes.py speak <folder> [name ...]
writes <folder>/first.wav and <folder>/<name>-<seed>.wav. Then, without the model,
  python tools/make_military_takes.py cut <folder>
cuts the chosen ones (CUTS) into tools/military-voice/<event>.flac.
"""

import subprocess
import sys
from pathlib import Path

import numpy as np
import soundfile

from make_airplane_sounds import RATE

MODEL = "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign"
REVISION = "5ecdb67327fd37bb2e042aab12ff7391903235d3"
VOICE = (
    "A gruff American first sergeant in his mid-forties, broad chest, deep and low-pitched rough voice. "
    "He barks short orders from the chest, very loud, low in pitch even when he shouts. Rapid, clipped, "
    "each word cut off hard. Impatient and commanding. The last word of every order is the loudest and "
    "jumps up, then drops hard."
)
# Capitals: the word to hit.
FIRST = "Eyes FRONT! On your FEET! Stand up and STRETCH! Bingo FUEL! Return to BASE!"
FIRST_SEED, FIRST_BATCH, FIRST_PICK = 5, 4, 3  # the fourth of four takes made together
LINES = {
    "break": "Mission COMPLETE! Take a BREAK! That's an ORDER!",
    "resume": "Break's OVER! Fall IN! Nap time is CANCELLED!",
    "nudge": "Listen UP! Do something USEFUL! Yes, YOU!",
    "stand": "Your chair is DISMISSED!",
    "drift": "Eyes FRONT!",
    "limit": "Limit REACHED! Cease FIRE! Stand DOWN, soldier!",
}
BATCH = 4
SEEDS = tuple(range(101, 1000, 100))  # one per batch; the takes are named <seed>, <seed> + 1, ...

# The chosen takes: (file, first second, last second) of each phrase. Phrases are joined
# BETWEEN seconds apart; nothing else is done to the voice.
CUTS = {
    "break": [("break-304", 0.2647, 1.3118), ("break-304", 1.5648, 2.3957), ("break-304", 2.6122, 3.5576)],
    "resume": [("resume-304", 0.2661, 1.0069), ("resume-304", 1.3951, 2.0679), ("resume-304", 2.3521, 3.7193)],
    "nudge": [("nudge-204", 0.2324, 0.8164), ("nudge-204", 1.2349, 2.4532), ("nudge-204", 2.7895, 3.5723)],
    "stand": [("first", 0.98809375, 1.73340625), ("first", 2.02465625, 3.396875)],
    "drift": [("drift-403", 0.1873, 1.1880)],
    "warn": [("first", 3.69171875, 4.64859375), ("first", 4.94540625, 6.19375)],
    "limit": [("limit-201", 0.3523, 1.2166), ("limit-201", 1.4319, 2.4478), ("limit-201", 2.7427, 4.2667)],
}
BETWEEN = 0.08


def load():
    import torch
    from huggingface_hub import snapshot_download
    from qwen_tts import Qwen3TTSModel

    # Half precision, and one decode at a time: this fits a 6 GB card next to a desktop.
    where = "cuda:0" if torch.cuda.is_available() else "cpu"
    model = Qwen3TTSModel.from_pretrained(
        snapshot_download(MODEL, revision=REVISION), device_map=where, attn_implementation="sdpa",
        dtype=torch.float16 if where != "cpu" else torch.bfloat16)
    model.model.speech_tokenizer.model.encoder.to("cpu")
    torch.cuda.empty_cache()
    return model


def speak(model, text, seed, count, spoken=None):
    """Codes of `count` takes. With `spoken`, text begins with those words and the take goes on from there."""
    import torch

    talker, inner = model.model.talker, model.model.talker.generate

    def go_on(inputs_embeds, attention_mask, tts_pad_embed, **rest):
        tables = [talker.get_input_embeddings(), *talker.code_predictor.get_input_embeddings()]
        past = sum(table(spoken[:, i]) for i, table in enumerate(tables)).unsqueeze(0) + tts_pad_embed
        past = past.expand(len(inputs_embeds), -1, -1).to(inputs_embeds.dtype)
        return inner(
            inputs_embeds=torch.cat([inputs_embeds, past], dim=1),
            attention_mask=torch.cat([attention_mask, attention_mask.new_ones(past.shape[:2])], dim=1),
            tts_pad_embed=tts_pad_embed, **rest)

    kept, decode = [], model.model.speech_tokenizer.decode
    model.model.speech_tokenizer.decode = lambda items: (kept.extend(i["audio_codes"] for i in items), 0)
    if spoken is not None:
        talker.generate = go_on
    try:
        torch.manual_seed(seed)
        model.generate_voice_design(text=[text] * count, instruct=[VOICE] * count, language=["English"] * count,
                                    max_new_tokens=120)
    finally:
        model.model.speech_tokenizer.decode = decode
        talker.__dict__.pop("generate", None)
    return kept


def sound(model, codes):
    import torch

    torch.cuda.empty_cache()
    waves, rate = model.model.speech_tokenizer.decode([{"audio_codes": codes}])
    return waves[0], rate


def speak_all(folder, names):
    import torch

    folder.mkdir(parents=True, exist_ok=True)
    with torch.inference_mode():
        model = load()
        first = speak(model, FIRST, FIRST_SEED, FIRST_BATCH)[FIRST_PICK]
        wave, rate = sound(model, first)
        soundfile.write(folder / "first.wav", wave, rate)
        print(f"first: {len(wave) / rate:.2f} s", flush=True)
        for name in names:
            for seed in SEEDS:
                if (folder / f"{name}-{seed + BATCH - 1}.wav").exists():
                    continue
                for i, codes in enumerate(speak(model, f"{FIRST} {LINES[name]}", seed, BATCH, first)):
                    # Decoded with the first take in front, so the sound also joins on; then that part goes.
                    wave, rate = sound(model, torch.cat([first, codes]))
                    wave = wave[int(len(first) / (len(first) + len(codes)) * len(wave)) :]
                    soundfile.write(folder / f"{name}-{seed + i}.wav", wave, rate)
                print(f"{name}-{seed}: {len(wave) / rate:.2f} s", flush=True)


def phrase(path, start, end):
    """The part from start to end, at RATE, with edges too short to hear."""
    x, _ = soundfile.read(path)
    size = len(x) - len(x) % 3  # 24000 to 32000 is 3 to 4
    x = np.fft.irfft(np.fft.rfft(x[:size]), size * 4 // 3) * 4 / 3
    x = x[int(start * RATE) : int(end * RATE)]
    rise, fall = int(0.004 * RATE), int(0.012 * RATE)
    x[:rise] *= np.linspace(0, 1, rise)
    x[-fall:] *= np.linspace(1, 0, fall)
    return x


def cut(folder):
    target = Path(__file__).resolve().parent / "military-voice"
    target.mkdir(exist_ok=True)
    for event, parts in CUTS.items():
        line = []
        for name, start, end in parts:
            line += [phrase(folder / f"{name}.wav", start, end), np.zeros(int(BETWEEN * RATE))]
        line = np.concatenate(line[:-1])
        soundfile.write(target / f"{event}.flac", line * 0.9 / np.abs(line).max(), RATE, subtype="PCM_16")
        print(f"{event}: {len(line) / RATE:.2f} s")


def main():
    if len(sys.argv) < 3 or sys.argv[1] not in ("speak", "cut"):
        sys.exit(__doc__)
    folder = Path(sys.argv[2])
    if sys.argv[1] == "cut":
        cut(folder)
    else:
        speak_all(folder, sys.argv[3:] or list(LINES))


if __name__ == "__main__":
    main()
