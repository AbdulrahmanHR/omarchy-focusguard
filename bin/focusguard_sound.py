"""Plays the short reminder sounds, one folder per profile.

A profile is a folder with a sound per event (break.wav, limit.ogg, ...) and an
optional profile.json with "name" and "description". The plugin's own are in
sounds/ (made by the scripts in tools/); the user's are in CUSTOM_DIR.
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

SOUNDS_DIR = Path(__file__).resolve().parent.parent / "sounds"
CUSTOM_DIR = Path.home() / ".config" / "focusguard" / "sounds"
DEFAULT_PROFILE = "gentle"
DEFAULT_VOLUME = 60
EXTENSIONS = ("wav", "ogg", "flac")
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


def _sound_file(folder: Path, event: str) -> Optional[Path]:
    for ext in EXTENSIONS:
        path = folder / f"{event}.{ext}"
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def _folders() -> Dict[str, Path]:
    """Profile id -> folder, default first. Ids come from listing the folders, so
    an id from outside can only pick one of these, never build a path."""
    found: Dict[str, Path] = {}
    for base in (SOUNDS_DIR, CUSTOM_DIR):
        try:
            folders = sorted(base.iterdir(), key=lambda p: (base != SOUNDS_DIR or p.name != DEFAULT_PROFILE, p.name.lower()))
        except OSError:
            continue
        for folder in folders:
            name = folder.name
            # Built-in ids are taken; a name that is not valid text cannot be sent as JSON.
            if name in found or name.startswith(".") or not name.isprintable():
                continue
            if any(_sound_file(folder, event) for event in SOUNDS):
                found[name] = folder
    return found


def _describe(folder: Path) -> Dict[str, str]:
    """Name and description from profile.json; the folder name if there is no usable one."""
    data: Any = None
    try:
        path = folder / "profile.json"
        if path.is_file():
            with path.open("rb") as f:
                data = json.loads(f.read(65536))
    except (OSError, ValueError, RecursionError):
        pass
    if not isinstance(data, dict):
        data = {}

    def text(key: str, limit: int) -> str:
        value = data.get(key)
        # Dropping unpaired surrogates keeps the result valid as JSON output.
        return " ".join(value.encode("utf-8", "ignore").decode().split())[:limit] if isinstance(value, str) else ""

    return {"name": text("name", 60) or folder.name, "description": text("description", 200)}


def profiles() -> List[Dict[str, Any]]:
    """Every profile that has at least one sound: built-in ones first, then the user's."""
    return [
        {"id": name, **_describe(folder), "custom": folder.parent != SOUNDS_DIR}
        for name, folder in _folders().items()
    ]


def sound_path(event: Any, profile: Any = DEFAULT_PROFILE) -> Optional[Path]:
    """The file for an event. An unknown profile or a missing sound falls back to the default profile."""
    if not isinstance(event, str) or event not in SOUNDS:
        return None
    folder = _folders().get(profile) if isinstance(profile, str) else None
    return (folder and _sound_file(folder, event)) or _sound_file(SOUNDS_DIR / DEFAULT_PROFILE, event)


def _level(volume: Any) -> float:
    try:
        value = float(volume)
    except (TypeError, ValueError, OverflowError):
        value = math.nan
    if not math.isfinite(value):
        value = DEFAULT_VOLUME
    return max(0.0, min(1.0, value / 100.0))


def play(event: str, volume: Any = DEFAULT_VOLUME, profile: Any = DEFAULT_PROFILE) -> bool:
    """Start a sound at a percentage of the system volume. Returns False if it could not start."""
    path = sound_path(event, profile)
    if path is None:
        return False
    level = _level(volume)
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
