"""What the system itself says an app is for.

Two sources, neither of them a guess from a title: the Categories line of the
app's own .desktop file, and, for games, the marks that Steam, Proton, Heroic,
Lutris, and Epic leave on the processes they start. Nothing here polls: files
are read when a new app first comes to the front, and again only if a folder of
.desktop files has changed since.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

# Freedesktop categories and the activity each one means, clearest first. Broad
# ones (Utility, Network, System, Graphics) say too little to use.
_CATEGORY_ACTIVITY = (
    ("Game", "playing"),
    ("Spirituality", "worship"),
    ("InstantMessaging", "messaging"), ("Chat", "messaging"), ("Email", "messaging"), ("IRCClient", "messaging"),
    ("IDE", "coding"), ("TerminalEmulator", "coding"), ("Debugger", "coding"), ("RevisionControl", "coding"),
    ("GUIDesigner", "coding"), ("WebDevelopment", "coding"),
    ("WordProcessor", "writing"), ("Presentation", "writing"), ("Spreadsheet", "writing"), ("Publishing", "writing"),
    ("VideoConference", "working"), ("ProjectManagement", "working"), ("Calendar", "working"),
    ("AudioVideoEditing", "working"), ("VectorGraphics", "working"), ("RasterGraphics", "working"), ("3DGraphics", "working"),
    ("Languages", "studying"), ("Education", "studying"), ("Science", "studying"), ("Math", "studying"),
    ("Finance", "errands"), ("Maps", "errands"),
    ("News", "browsing"), ("Feed", "browsing"),
    ("Player", "watching"), ("TV", "watching"),
    ("Development", "coding"), ("Office", "writing"),
)
# Class names only games have: Steam's, and what Unity, Godot, Unreal, and Source give their builds.
_GAME_CLASS_RE = re.compile(r"(?i)^steam_(app|proton)|\.x86(_64|_32)?$|-(linux|win64|wingdk)-shipping(\.exe)?$|_linux(32|64)?$|^gamescope$")
# A viewer opens such files without making any, whatever it lists.
_NOT_IN_A_VIEWER = frozenset({"Office", "Publishing", "VectorGraphics", "RasterGraphics", "3DGraphics"})
_GAME_ENV = (
    b"SteamAppId=", b"SteamGameId=", b"STEAM_COMPAT_APP_ID=", b"HEROIC_APP_NAME=", b"LUTRIS_GAME_UUID=",
)
_GAME_ARGS = (b"-epicapp=", b"-epicenv=", b"-epicsandboxid=")
_NOT_A_GAME_RE = re.compile(r"(?i)^steam$|steamwebhelper|browser|firefox|chrom|brave")


def activity_of_categories(categories: Iterable[str]) -> Optional[str]:
    """The activity a .desktop file's categories point to, or None."""
    have = {c.strip() for c in categories}
    if "Viewer" in have:
        have -= _NOT_IN_A_VIEWER
    if "WebBrowser" in have:
        return None
    return next((activity for name, activity in _CATEGORY_ACTIVITY if name in have), None)


def is_game_class(app: str) -> bool:
    return bool(_GAME_CLASS_RE.search((app or "").strip()))


def is_game_process(app: str, pid: Optional[int]) -> bool:
    """Whether a game launcher started this window's process."""
    if not pid or pid <= 1 or _NOT_A_GAME_RE.search(app or ""):
        return False
    try:
        env = Path(f"/proc/{int(pid)}/environ").read_bytes().split(b"\0")
        args = Path(f"/proc/{int(pid)}/cmdline").read_bytes().lower()
    except (OSError, ValueError):
        return False
    marked = any(item.startswith(_GAME_ENV) and item.partition(b"=")[2] not in (b"", b"0") for item in env)
    return marked or any(arg in args for arg in _GAME_ARGS)


def _desktop_dirs() -> List[Path]:
    home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    system = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    dirs = [home, *system.split(":"), str(Path(home) / "flatpak/exports/share"), "/var/lib/flatpak/exports/share"]
    return [Path(d) / "applications" for d in dict.fromkeys(dirs) if d]


def _plain(name: str) -> str:
    """A name without spaces, marks, case, or the ending of a game's build."""
    name = re.sub(r"(?i)\.(exe|x86(_64|_32)?|desktop)$", "", name.strip())
    return re.sub(r"[\W_]+", "", name).lower()


class DesktopApps:
    """Looks up apps in the installed .desktop files."""

    def __init__(self) -> None:
        self._stamp: Optional[Tuple[Tuple[str, int], ...]] = None
        self._by_id: Dict[str, str] = {}
        self._games: Dict[str, str] = {}

    def _read(self) -> None:
        stamp = []
        for folder in _desktop_dirs():
            try:
                stamp.append((str(folder), folder.stat().st_mtime_ns))
            except OSError:
                continue
        if tuple(stamp) == self._stamp:
            return
        self._stamp = tuple(stamp)
        self._by_id, self._games = {}, {}
        for folder, _ in stamp:
            for path in sorted(Path(folder).glob("*.desktop")):
                fields: Dict[str, str] = {}
                try:
                    with path.open(encoding="utf-8", errors="replace") as fh:
                        for line in fh:
                            if line.startswith("[") and not line.startswith("[Desktop Entry]"):
                                break
                            key, sep, value = line.partition("=")
                            if sep and key in ("Name", "Categories", "StartupWMClass"):
                                fields.setdefault(key, value.strip())
                except OSError:
                    continue
                activity = activity_of_categories(fields.get("Categories", "").split(";"))
                if activity is None:
                    continue
                # Folders come in order of precedence, so the first file wins.
                for name in (path.stem, fields.get("StartupWMClass", "")):
                    if name:
                        self._by_id.setdefault(name.lower(), activity)
                if activity == "playing" and len(_plain(fields.get("Name", ""))) >= 4:
                    # Steam's shortcuts carry the game's name but not its window class.
                    self._games.setdefault(_plain(fields["Name"]), activity)

    def activity(self, app: str) -> Optional[str]:
        name = (app or "").strip().lower()
        if not name:
            return None
        self._read()
        return self._by_id.get(name) or self._games.get(_plain(name))
