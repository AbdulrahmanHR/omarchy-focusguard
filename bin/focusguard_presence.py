"""Is somebody there? Active, watching, or away, for FocusGuard.

`watching` and `Presence` take plain data and make every decision. `gather` and
`Gamepads` read the desktop for them. Nothing here runs while the keyboard or
mouse is in use: the shell says when input stops, and from then on `next_look`
says when to look again.

Only whether streams exist is looked at. No sound or picture is ever read, and
titles are compared in memory and never kept.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import select
import shutil
import struct
import subprocess
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from focusguard_ml import shows_pages

ACTIVE, WATCHING, AWAY = "active", "watching", "away"

CONFIRM_SEC = 10.0  # a second look this much later before anyone is called away
WATCH_SEC = 30.0  # how often to look while somebody is watching
AWAY_SEC = 60.0  # and while away, in case a video or a gamepad starts...
LONG_AWAY_SEC = 600.0  # ...but after this long
LONG_AWAY_LOOK_SEC = 300.0  # only this often
LOCK_SEC = 0.5  # the lock takes the focus a moment before it is in place
READ_SEC = 2.0  # all the questions of one look together
MAX_ANSWER = 4 * 1024 * 1024  # bytes, to one question

SCREENSAVER = "org.omarchy.screensaver"
_GAME = re.compile(r"^(steam_app_.*|steam_proton|gamescope|.*\.exe|.*\.x86(_64)?|.*retroarch|.*moonlight.*|geforcenow)$", re.I)
_MUSIC = re.compile(
    r"spotify|music|soundcloud|deezer|tidal|bandcamp|rhythmbox|amberol|strawberry|clementine|audacious|elisa|cider", re.I
)
_PLAYER = re.compile(
    r"mpv|vlc|celluloid|totem|showtime|clapper|haruna|dragon|smplayer|kodi|stremio|freetube|jellyfin|plex|omaview", re.I
)
_AUDIO_FILE = re.compile(r"\.(mp3|flac|ogg|oga|opus|m4a|m4b|aac|wav|wma)\b", re.I)
_TERMINAL = re.compile(r"kitty|alacritty|foot|ghostty|wezterm|terminal|konsole|org\.omarchy\.", re.I)
# Sound tools that hold a microphone and an output open without being a call.
_NOT_A_CALL = {"pipewire", "wireplumber", "easyeffects", "obs", "audacity", "ardour", "carla", "qpwgraph", "cava"}
_OWN_SOUND = {"pw-play", "pw-cat", "paplay"}


# ---- who a stream, a player, or a wake lock belongs to ----

def _names(*values: Any) -> Set[str]:
    """Names one app may go by: "org.mozilla.firefox", "/usr/lib/firefox/firefox", and "Firefox" all share one."""
    out = set()
    for value in values:
        text = str(value or "").strip().lower()
        if text:
            tail = text.rsplit("/", 1)[-1]
            for name in (text, tail, tail.rsplit(".", 1)[-1], tail.split()[0] if tail else ""):
                out.add(re.sub(r"[^a-z0-9]+", "-", name).strip("-"))
    return out - {"", "com", "org", "bin"}


def _window_names(window: Dict[str, Any]) -> Set[str]:
    return _names(window.get("class"), window.get("initialClass"), window.get("exe"))


def _belongs(pid: Any, names: Set[str], window: Dict[str, Any], parents: Dict[int, int]) -> bool:
    """Whether a process, by its parents or (for sandboxed apps) its name, is this window's app."""
    seen = 0
    while isinstance(pid, int) and pid > 1 and seen < 32:
        if pid == window.get("pid"):
            return True
        pid, seen = parents.get(pid), seen + 1
    return bool(names & _window_names(window))


def _stream(stream: Dict[str, Any]) -> Tuple[Optional[int], Set[str], Dict[str, Any]]:
    props = stream.get("properties")
    props = props if isinstance(props, dict) else {}
    pid = str(props.get("application.process.id") or "")
    names = _names(props.get("application.process.binary"), props.get("application.name"), props.get("application.id"))
    return int(pid) if pid.isdigit() else None, names, props


def _running(streams: Any) -> List[Tuple[Optional[int], Set[str], Dict[str, Any], bool]]:
    """Streams that are playing or recording now: (pid, names, properties, muted)."""
    out = []
    for stream in streams or []:
        if isinstance(stream, dict) and not stream.get("corked"):
            pid, names, props = _stream(stream)
            if not names & _OWN_SOUND:
                out.append((pid, names, props, bool(stream.get("mute"))))
    return out


# ---- the evidence ----

def _is_game(window: Dict[str, Any]) -> bool:
    tags = {str(t).rstrip("*") for t in window.get("tags") or []}
    return "game" in tags or window.get("contentType") == "game" or bool(_GAME.match(str(window.get("class") or "")))


def on_screen(seen: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """The windows that can be seen now, and the focused one if it is among them."""
    shown = set()
    for monitor in seen.get("monitors") or []:
        for key in ("activeWorkspace", "specialWorkspace"):
            space = monitor.get(key) or {}
            if space.get("name"):
                shown.add(space.get("id"))
    def space_of(window: Dict[str, Any]) -> Any:
        return (window.get("workspace") or {}).get("id")

    every = [w for w in seen.get("windows") or [] if w.get("mapped", True) and not w.get("hidden")]
    covered = {space_of(w) for w in every if w.get("fullscreen")}
    windows = [
        w for w in every
        if w.get("pinned") or (space_of(w) in shown and (w.get("fullscreen") or space_of(w) not in covered))
    ]
    return windows, next((w for w in windows if w.get("focusHistoryID") == 0), None)


def is_locked(seen: Dict[str, Any]) -> Optional[bool]:
    """Whether the session is locked, or None if Hyprland does not say (the check Omarchy itself uses)."""
    blockers = [m.get("solitaryBlockedBy") or [] for m in seen.get("monitors") or []]
    if any("LOCK" in b for b in blockers):
        return True
    return False if any("WORKSPACE" not in b for b in blockers) else None


def _titled(player: Dict[str, Any], window: Dict[str, Any]) -> bool:
    """Whether a window's title names what this player plays."""
    title = str(player.get("title") or "").casefold()
    return len(title) > 2 and title in str(window.get("title") or "").casefold()


def _plays_elsewhere(window: Dict[str, Any], shown: List[Dict[str, Any]], seen: Dict[str, Any]) -> bool:
    """Whether this app's video is in a window of it on another workspace: a wake lock names only the app."""
    names = _window_names(window)
    others = [w for w in seen.get("windows") or [] if w not in shown and names & _window_names(w)]
    playing = [p for p in seen.get("players") or [] if p.get("status") == "Playing"]
    return any(any(_titled(p, w) for w in others) and not any(_titled(p, w) for w in shown) for p in playing)


def watching(seen: Dict[str, Any], playing_game: bool = False) -> Tuple[bool, str]:
    """Whether what is on screen shows somebody watching or in a call, and why (or why not)."""
    parents = seen.get("parents") or {}
    playback, capture = _running(seen.get("playback")), _running(seen.get("capture"))

    # A call has one app both listening and talking. A recorder or dictation only
    # listens, and a stream that records an output is not a microphone.
    talking = [
        (pid, names) for pid, names, props, _muted in capture
        if not names & _NOT_A_CALL and str(props.get("stream.capture.sink") or props.get("stream.monitor")).lower() != "true"
    ]
    if any((pid and pid == p) or names & n for pid, names in talking for p, n, _props, _muted in playback):
        return True, "call"

    windows, focused = on_screen(seen)
    app, title = (str(focused.get("class") or ""), str(focused.get("title") or "")) if focused else ("", "")
    if app == SCREENSAVER:
        return False, "screensaver"
    players = [p for p in seen.get("players") or [] if focused and _belongs(p.get("pid"), _names(p.get("name")), focused, parents)]
    if players or _PLAYER.search(app):
        playing_game = False  # a video about a game, going by its title

    # Browsers and players keep the screen awake exactly while a video plays
    # where it can be seen, so this tells a video from music and from a hidden
    # tab, with or without sound. Games do it all the time, so on a window that
    # is not known to show videos it says nothing without the reason that only
    # D-Bus gives; nor does one that belongs to no window on screen (stay-awake
    # tools).
    held = [
        _names(i.get("app")) for i in seen.get("inhibitors") or []
        if "video" in str(i.get("reason")).lower() or not re.search(r"audio|game", str(i.get("reason")), re.I)
    ]
    for window in windows:
        if _is_game(window) or (playing_game and window is focused):
            continue
        name = str(window.get("class") or "")
        by_hand = any(str(t).rstrip("*") == "noidle" for t in window.get("tags") or [])
        shows_video = _PLAYER.search(name) or shows_pages(name) or (window is focused and players)
        if window.get("inhibitingIdle") and shows_video and not by_hand:
            return True, "video"
        if any(h & _window_names(window) for h in held) and not _plays_elsewhere(window, windows, seen):
            return True, "video"

    nothing = "audio" if playback else "idle"
    if focused is None:
        return False, nothing
    if playing_game or _is_game(focused):
        return False, "game"
    playing = [p for p in players if p.get("status") == "Playing"]
    sounding = any(not muted and _belongs(pid, names, focused, parents) for pid, names, _props, muted in playback)

    if shows_pages(app):
        # One process plays for every tab, so sound alone may be another tab.
        if int(focused.get("fullscreen") or 0) & 2 and (playing or sounding):
            return True, "fullscreen"
        # Without a video, what plays is music or a podcast. Only when nobody can
        # say what keeps the screen awake does the page's own title have to do.
        here = seen.get("inhibitors") is None and any(_titled(p, focused) for p in playing)
        if here and not _MUSIC.search(f"{app} {title}"):
            return True, "playing"
    elif not _MUSIC.search(app) and not _TERMINAL.search(app):
        if any(not _AUDIO_FILE.search(str(p.get("url") or "")) for p in playing):
            return True, "playing"
        if sounding and not players and _PLAYER.search(app) and not _AUDIO_FILE.search(title):
            return True, "sound"
    return False, "paused" if players and not playing else nothing


class Presence:
    """Who is there, from when input stopped and what each look finds."""

    def __init__(self, now: float, read: Callable[..., Dict[str, Any]], pads: Any = None) -> None:
        self.state, self.reason = ACTIVE, "input"
        self.since = now  # when the state really began; an away is dated back
        self.idle = self.locked = False
        self.last_input = self.last_sign = now
        self._read, self._pads = read, pads
        self._look_at: Optional[float] = None
        self._misses, self._missed_at = 0, now
        self._pad_asked = False  # whether a gamepad had its chance to be heard

    def input_changed(self, now: float, idle: bool, last_input: Optional[float] = None) -> None:
        """The keyboard and mouse went quiet (last used at last_input), or are used again."""
        self.idle, self._misses, self._pad_asked = idle, 0, False
        self.last_input = min(now, last_input) if idle and last_input else now
        self.last_sign = self.last_input
        if idle and self.state == AWAY:
            self.since = min(self.since, self.last_input)  # the lock came by itself, after a while
        self._look_at = now if idle or self.locked else None
        if not idle:
            self._close_pads()
            if not self.locked:
                self._set(ACTIVE, "input", now)

    def pad_used(self, now: float) -> None:
        """A gamepad was touched. The next look listens again."""
        self._close_pads()
        self.last_input = self.last_sign = now
        self._misses = 0
        self._look_at = now + WATCH_SEC
        self._set(ACTIVE, "gamepad", now)

    def lock_may_have_changed(self, now: float) -> None:
        if self._look_at is None or self._look_at > now + LOCK_SEC:
            self._look_at = now + LOCK_SEC

    def look_soon(self, now: float) -> None:
        """Something happened that a planned look should not wait for (waking from sleep)."""
        if self._look_at is not None:
            self._look_at = now

    def force(self, now: float, away: bool) -> None:
        self.idle = self.locked = False
        self._look_at = None
        self._close_pads()
        self._set(AWAY if away else ACTIVE, "idle" if away else "input", now)

    def next_look(self, now: float) -> Optional[float]:
        if self._look_at is None:
            return None
        wait = self._look_at - now
        return wait if 0.0 < wait <= LONG_AWAY_LOOK_SEC else 0.0  # longer: the clock was set back

    def look(self, now: float, settings: Dict[str, Any], timeout: float = 180.0, playing_game: bool = False) -> None:
        """Decide again, if it is time to."""
        if self.next_look(now) != 0.0:
            return
        self._look_at = None
        self.last_input, self.last_sign = min(self.last_input, now), min(self.last_sign, now)
        limit = float(settings.get("maxWatchMinutes") or 0) * 60.0
        too_long = limit > 0.0 and now - self.last_input >= limit
        wanted = settings.get("detectWatching", True) and not too_long
        by_pad = self.idle and self.reason == "gamepad" and self.state == ACTIVE and now - self.last_input < timeout
        seen = self._read(evidence=bool(self.idle and wanted and not by_pad))

        locked = is_locked(seen)
        self.locked = self.locked if locked is None else locked
        if self.locked:
            self._close_pads()
            self._set(AWAY, "locked", self.last_sign if self.idle else now)
            if not self.idle:
                self._look_at = now + CONFIRM_SEC  # typing the password: see when it opens
            return
        if not self.idle:
            self._set(ACTIVE, "input", now)
            return
        has_pad = self._pads is not None and self._pads.open()
        if by_pad:
            self._look_at = now + WATCH_SEC
            return
        if too_long:
            if self.state != AWAY:
                self._set(AWAY, "max-watch", now if self.state == WATCHING and not self._misses else self.last_sign)
            self._look_at = now + LONG_AWAY_LOOK_SEC
            return
        there, reason = watching(seen, playing_game) if wanted else (False, "idle")
        if there:
            self._misses, self.last_sign = 0, now
            self._set(WATCHING, reason, now)
            self._look_at = now + WATCH_SEC
            if limit > 0.0:
                self._look_at = min(self._look_at, self.last_input + limit)
            return
        if self.state == AWAY:
            self._look_at = now + (AWAY_SEC if now - self.since < LONG_AWAY_SEC else LONG_AWAY_LOOK_SEC)
            return
        if has_pad and not self._pad_asked and (reason == "game" or playing_game):
            # Nobody listened to the gamepad so far: take it as used until now.
            self._pad_asked = True
            self.last_input = self.last_sign = now
            self._look_at = now + WATCH_SEC
            self._set(ACTIVE, "gamepad", now)
            return
        # A video buffers, or the next one loads: look again before deciding.
        if self._misses and now - self._missed_at < CONFIRM_SEC:
            self._look_at = self._missed_at + CONFIRM_SEC
            return
        self._misses, self._missed_at = self._misses + 1, now
        self._look_at = now + CONFIRM_SEC
        if self._misses > 1:
            self._set(AWAY, reason, self.last_sign)
            self._look_at = now + AWAY_SEC

    def _set(self, state: str, reason: str, since: float) -> None:
        if state != self.state:
            self.since = since
        self.state, self.reason = state, reason

    def _close_pads(self) -> None:
        if self._pads is not None:
            self._pads.close()


# ---- reading the desktop ----

_QUESTIONS = {
    "monitors": ["hyprctl", "-j", "monitors"],
    "windows": ["hyprctl", "-j", "clients"],
    "playback": ["pactl", "-f", "json", "list", "sink-inputs"],
    "capture": ["pactl", "-f", "json", "list", "source-outputs"],
    "bus": ["busctl", "--user", "--json=short", "list"],
    # Omarchy owns org.freedesktop.ScreenSaver, where browsers ask to keep the screen on.
    "idle": ["omarchy-shell", "idle", "status"],
}


def _read_all(pipe: Any, seconds: float) -> bytes:
    """What a command says until it ends, if that is soon and not more than MAX_ANSWER: players choose their own titles."""
    until, said = time.monotonic() + seconds, bytearray()
    while select.select([pipe], [], [], max(0.0, until - time.monotonic()))[0]:
        part = os.read(pipe.fileno(), 65536)
        if not part:
            return bytes(said)
        said += part
        if len(said) > MAX_ANSWER:
            raise ValueError("The answer is too long.")
    raise TimeoutError("No answer in time.")


def _ask(questions: Dict[str, List[str]], deadline: float) -> Dict[str, Any]:
    """Run commands side by side and parse their JSON. One that fails, hangs, or says too much is left out."""
    started = {}
    for key, cmd in questions.items():
        if shutil.which(cmd[0]):
            try:
                started[key] = subprocess.Popen(
                    cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True
                )
            except OSError:
                pass
    out = {}
    for key, proc in started.items():
        try:
            out[key] = json.loads(_read_all(proc.stdout, max(0.05, deadline - time.monotonic())))
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, 9)
                except OSError:
                    pass
                proc.wait()
            proc.stdout.close()
    return out


def _value(raw: Any) -> Any:
    return raw.get("data") if isinstance(raw, dict) else None


def _player(name: str, pid: Any, reply: Any) -> Dict[str, Any]:
    data = _value(reply)
    props = data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else {}
    meta = _value(props.get("Metadata"))
    meta = meta if isinstance(meta, dict) else {}
    return {
        "name": re.sub(r"\.instance.*", "", name.split(".", 3)[-1]),
        "pid": pid if isinstance(pid, int) else None,
        "status": str(_value(props.get("PlaybackStatus")) or ""),
        "title": str(_value(meta.get("xesam:title")) or "").strip(),
        "url": str(_value(meta.get("xesam:url")) or ""),
    }


def _parents(pids: Iterable[Any]) -> Dict[int, int]:
    """Process -> parent, for these processes and everything above them."""
    out: Dict[int, int] = {}
    for pid in pids:
        while isinstance(pid, int) and pid > 1 and pid not in out:
            try:
                with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as fh:
                    out[pid] = int(fh.read().rsplit(")", 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                break
            pid = out[pid]
    return out


def gather(evidence: bool = True) -> Dict[str, Any]:
    """What the desktop shows now. Without evidence, only the monitors (for the lock)."""
    deadline = time.monotonic() + READ_SEC
    got = _ask(_QUESTIONS if evidence else {"monitors": _QUESTIONS["monitors"]}, deadline)
    seen: Dict[str, Any] = {
        key: [x for x in got.get(key) or [] if isinstance(x, dict)] if isinstance(got.get(key), list) else []
        for key in ("monitors", "windows", "playback", "capture")
    }
    if not evidence:
        return seen
    for window in seen["windows"]:
        try:
            window["exe"] = os.path.basename(os.readlink(f"/proc/{int(window['pid'])}/exe"))
        except (OSError, KeyError, TypeError, ValueError):
            pass
    idle = got.get("idle")
    held = idle.get("appInhibitors") if isinstance(idle, dict) else None
    seen["inhibitors"] = [i for i in held if isinstance(i, dict)] if isinstance(held, list) else None  # not known

    bus = {
        str(e["name"]): e.get("pid") for e in (got.get("bus") if isinstance(got.get("bus"), list) else [])
        if isinstance(e, dict) and str(e.get("name")).startswith("org.mpris.MediaPlayer2.")
        and e.get("pid")  # Without one it is only installed, and asking would start it.
    }
    ask = ["/org/mpris/MediaPlayer2", "org.freedesktop.DBus.Properties", "GetAll", "s", "org.mpris.MediaPlayer2.Player"]
    replies = _ask({n: ["busctl", "--user", "--json=short", "--timeout=1", "--auto-start=no", "call", n, *ask] for n in list(bus)[:16]}, deadline)
    seen["players"] = [_player(name, bus[name], reply) for name, reply in replies.items()]
    seen["parents"] = _parents(
        [p["pid"] for p in seen["players"]] + [_stream(s)[0] for s in seen["playback"] + seen["capture"]]
    )
    return seen


class Gamepads:
    """Hears whether a gamepad is touched, which the compositor's idle timer does not see.

    Open only between a look and the first real input, so a game in progress
    wakes the tracker once per look and not once per stick movement.
    """

    _EVENT = struct.Struct("llHHi")
    _KEY, _ABS = 1, 3
    _MOVED = 0.2  # part of an axis' range; worn sticks tremble less than this
    _NOISE = 500  # wakes without real input before waiting for the next look

    def __init__(self, register: Callable[[int], Any], unregister: Callable[[int], Any],
                 find: Optional[Callable[[], List[str]]] = None) -> None:
        self._register, self._unregister = register, unregister
        self._find = find or self.connected
        self._axes: Dict[int, Dict[int, Tuple[int, int]]] = {}  # fd -> axis -> (value when opened, range)
        self._wakes = 0

    @staticmethod
    def connected() -> List[str]:
        out = []
        try:
            names = [n for n in os.listdir("/dev/input") if n.startswith("event")]
        except OSError:
            return out
        for name in names:
            path = f"/dev/input/{name}"
            try:
                dev = os.stat(path).st_rdev
                with open(f"/run/udev/data/c{os.major(dev)}:{os.minor(dev)}", encoding="utf-8", errors="replace") as fh:
                    if "ID_INPUT_JOYSTICK=1" in fh.read():
                        out.append(path)
            except OSError:
                continue
        return out

    def open(self) -> bool:
        """Listen from now on; false without a gamepad."""
        self.close()
        for path in self._find():
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            except OSError:
                continue
            self._axes[fd] = {}
            self._register(fd)
        return bool(self._axes)

    def close(self) -> None:
        for fd in list(self._axes):
            self._drop(fd)
        self._wakes = 0

    def _drop(self, fd: int) -> None:
        self._axes.pop(fd, None)
        self._unregister(fd)
        os.close(fd)

    @staticmethod
    def _axis(fd: int, code: int) -> Optional[Tuple[int, int]]:
        try:  # EVIOCGABS
            value, low, high = struct.unpack("6i", fcntl.ioctl(fd, 0x80184540 + code, bytes(24)))[:3]
            return value, high - low
        except OSError:
            return None

    def touched(self, fd: int) -> bool:
        """Read what a gamepad sent; true if somebody pressed or moved something."""
        if fd not in self._axes:
            return False
        try:
            data = os.read(fd, self._EVENT.size * 64)
        except BlockingIOError:
            return False
        except OSError:
            data = b""
        if not data:
            self._drop(fd)  # unplugged
            return False
        axes = self._axes[fd]
        for at in range(0, len(data) - self._EVENT.size + 1, self._EVENT.size):
            _sec, _usec, kind, code, value = self._EVENT.unpack_from(data, at)
            if kind == self._KEY:
                return True
            if kind == self._ABS and code < 0x28:  # beyond are touchpad positions
                if code not in axes:
                    span = self._axis(fd, code)
                    axes[code] = (value, span[1] if span else 0)
                start, size = axes[code]
                if size > 0 and abs(value - start) > size * self._MOVED:
                    return True
        self._wakes += 1
        if self._wakes >= self._NOISE:
            self.close()
        return False
