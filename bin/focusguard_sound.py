"""Plays the short reminder sounds in sounds/ (made by tools/make_sounds.py)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict

SOUNDS_DIR = Path(__file__).resolve().parent.parent / "sounds"
# What each sound is for, in the order the Dashboard lists them.
SOUNDS: Dict[str, str] = {
    "break": "Focus done, take a break",
    "resume": "Break is over",
    "nudge": "Do something useful",
    "stand": "Get up",
    "drift": "You drifted",
    "warn": "A limit is close",
    "limit": "A limit is reached",
}


def play(name: str, volume: Any = 60) -> bool:
    """Start a sound at a percentage of the system volume. Returns False if it could not start."""
    path = SOUNDS_DIR / f"{name}.wav"
    if name not in SOUNDS or not path.is_file():
        return False
    level = max(0.0, min(1.0, float(volume) / 100.0))
    for cmd in (
        ["pw-play", "--volume", f"{level:.2f}", str(path)],
        ["paplay", f"--volume={int(level * 65536)}", str(path)],
    ):
        if shutil.which(cmd[0]):
            try:
                subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
            except OSError:
                continue
    return False
