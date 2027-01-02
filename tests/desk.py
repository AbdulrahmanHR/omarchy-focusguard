"""A pretend desktop to try limits on: a clock, windows, and someone using them.

It runs the real daemon the way its main loop does, but nothing reaches the
real desktop: closing, notifications, sounds, and every look at the system are
recorded or answered here. FOCUSGUARD_BIN points it at another copy of bin/.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple
from unittest import mock

BIN_DIR = Path(os.environ.get("FOCUSGUARD_BIN") or Path(__file__).resolve().parent.parent / "bin")
if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))

import focusguard_core  # noqa: E402
import focusguard_sound  # noqa: E402

# The apps installed here must not change what happens, and no player can be found.
os.environ["XDG_DATA_HOME"] = os.environ["XDG_DATA_DIRS"] = "/nonexistent"
focusguard_sound.shutil = mock.Mock(which=lambda _name: None)

_EMPTY_DESKTOP = {"monitors": [], "windows": [], "playback": [], "capture": [], "players": [], "parents": {}, "inhibitors": None}


def load_daemon() -> Any:
    spec = importlib.util.spec_from_file_location("focusguard_daemon_desk", BIN_DIR / "focusguard-daemon.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Event(NamedTuple):
    at: float  # seconds since the desk began
    kind: str  # "note", "close", or "coach"
    limit: str  # the name of the limit it is about
    text: str


class Desk:
    """Use as a context manager. Times are seconds since the start."""

    def __init__(self, *limits: Dict[str, Any], start: str = "18:00", **config: Any) -> None:
        hour, minute = map(int, start.split(":"))
        self.began = dt.datetime(2026, 1, 12, hour, minute).timestamp()  # a Monday, far from any change of clocks
        self.now = self.mono = self.began
        self.dir = Path(tempfile.mkdtemp(prefix="focusguard-desk-"))
        self.events: List[Event] = []
        self.windows: List[Dict[str, Any]] = []  # the last one is in front
        self._made = 0
        self.asks_first = False  # a window that is asked to close stays, and what comes of it is up to the test
        self.gone = False  # nobody is there, whether the daemon knows it yet or not
        self._left = 0.0  # when the last input was, once the desktop has said that there is none
        self.closed_address = ""  # of the last window that a limit closed
        self._closing: List[str] = []
        self._asking: List[Dict[str, Any]] = []  # windows with "asks", the title of the dialog they open instead of closing
        base = {"enabled": True, "matchType": "app", "mode": "timer", "dailyMinutes": 10, "usePlayBank": False,
                "schedule": None, "action": "close"}
        cfg = focusguard_core.load_default_config()
        cfg["coach"] = {**cfg["coach"], "nudgeEnabled": False, "standEnabled": False, "driftEnabled": False}
        cfg["enforcementMode"] = "enforce"  # A new installation only reminds.
        cfg.update(config)
        if limits:
            cfg["limits"] = [{**base, **limit} for limit in limits]
        self.config_path = self.dir / "config.json"
        self.write(cfg)

    def __enter__(self) -> "Desk":
        self.mod = load_daemon()
        stubs: Dict[str, Callable[..., Any]] = {
            "_emit": lambda _payload: None, "_close_window": self._close, "_send_notification": self._note,
            "_send_reminder": lambda kind, *_a: self.events.append(Event(self.at, "coach", "", kind)),
            "_play_sound": lambda *_a: False, "_cannot_show": lambda *_a: False, "_query_initial_title": lambda _a: "",
            "_query_pid": lambda address: next((w.get("pid") for w in self.windows if w["address"] == address), None), "is_game_process": lambda *_a: False, "gather": lambda *_a, **_k: dict(_EMPTY_DESKTOP),
            "_query_active_window": self._front,
        }
        self._patches = [mock.patch.object(self.mod, name, side_effect=stub) for name, stub in stubs.items()]
        self._patches.append(mock.patch.object(self.mod.subprocess, "Popen", side_effect=AssertionError("nothing may be started")))
        self._patches.append(mock.patch.object(self.mod.time, "time", lambda: self.now))
        self._patches.append(mock.patch.object(self.mod.Gamepads, "connected", staticmethod(lambda: [])))
        self._patches.append(mock.patch.object(self.mod.FocusGuardDaemon, "_connect_hyprland", lambda daemon: self._connect(daemon)))
        for patch in self._patches:
            patch.start()
        self._begin()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self._end()
        for patch in reversed(self._patches):
            patch.stop()
        focusguard_core.use_labels(None)
        shutil.rmtree(self.dir, ignore_errors=True)

    # ---- the daemon ----

    def _begin(self) -> None:
        self.daemon = self.mod.FocusGuardDaemon(config_path=self.config_path, db_path=self.dir / "activity.db")
        self.daemon._apply_switch(self.now)
        self.daemon._coach_tick(self.now, self.mono)
        self._wake = self.daemon._evaluate_limits(self.now)
        self._after()
        if self._left:  # the shell only says so if nobody is there
            self.do("input", idle=True, lastInput=self._left)

    def _connect(self, daemon: Any) -> None:
        """Once connected, the daemon asks which windows are open, and hears of every one that is opened later."""
        if hasattr(daemon, "_note_open_windows"):
            daemon._note_open_windows([f"0x{w['address']}" for w in self.windows])

    def _end(self) -> None:
        self.daemon.selector.close()
        self.daemon.store.close()

    def restart(self, gap: float = 2.0, killed: bool = False) -> None:
        """Stop the daemon and start it again after a while. Killed, it saves nothing on its way out."""
        if not killed:
            self.daemon._flush_span(self.now)
            self.daemon._coach_tick(self.now)
            self.daemon.coach.save(self.now)
        self._end()
        self.now += gap
        self.mono += gap
        self._begin()

    def tick(self) -> None:
        """One turn of the daemon's main loop."""
        d = self.daemon
        d._woke(self.now, self.mono)
        d._commit_pending_window(self.now)
        d._check_presence(self.now)
        d._coach_tick(self.now)
        if self.now - d.span_start_ts >= d._store_every():
            d._flush_span(self.now)
        self._wake = d._evaluate_limits(self.now)
        d._emit_status(self.now)
        self._after()

    def _after(self) -> None:
        """What the desktop does once the daemon has closed a window."""
        while self._closing:
            self._gone(self._closing.pop())
        while self._asking:
            window = self._asking.pop()
            if not any(w["name"] == window["name"] + "?" for w in self.windows):
                self.dialog(window, window["asks"], window["name"] + "?")

    def dialog(self, window: Dict[str, Any], title: str, name: str) -> "Desk":
        """Another window of the same process comes up in front."""
        self._open(window["app"], title, name)["pid"] = window["pid"]
        return self.use(window["app"], name=name)

    def _gone(self, address: str) -> None:
        self.windows = [w for w in self.windows if w["address"] != address]
        self.daemon._handle_hypr_line(f"closewindow>>{address}", self.now)
        self._tell_front()
        self.tick()  # the main loop looks at the limits after every event

    def _next(self) -> float:
        d, now = self.daemon, self.now
        waits = [self._wake, d._next_status_wakeup(now), d.span_start_ts + d._store_every() - now]
        if d._running:
            waits += [d.coach.next_wakeup(now), d.presence.next_look(now)]
        else:
            waits = [300.0]
        if d.pending_window is not None:
            waits.append(d._min_dwell_seconds() - (now - float(d.pending_window["seenAt"])))
        return max(0.05, min(w for w in waits if w is not None))

    # ---- what the daemon does ----

    @property
    def at(self) -> float:
        return round(self.now - self.began, 2)

    def _close(self, address: str, _pid: Optional[int]) -> bool:
        window = next((w for w in self.windows if w["address"] == address), None)
        if window is not None and (self.asks_first or window.get("asks")):
            self.events.append(Event(self.at, "asked", str(self.daemon.last_alert["ruleName"]), window["name"]))
            if window.get("asks"):
                self._asking.append(window)
            return True
        if window is not None:
            self.events.append(Event(self.at, "close", str(self.daemon.last_alert["ruleName"]), window["name"]))
            self._closing.append(address)
            self.closed_address = address
        return window is not None

    def _note(self, title: str, body: str, urgency: str = "normal") -> None:
        self.events.append(Event(self.at, "note", title.removeprefix("FocusGuard: "), body))

    def _front(self) -> Any:
        return (self.front["app"], self.front["title"], self.front["address"], None) if self.windows else ("", "", "", None)

    # ---- the user ----

    @property
    def front(self) -> Dict[str, str]:
        return self.windows[-1]

    def _tell_front(self) -> None:
        app, title, address, _ = self._front()
        self.daemon._handle_hypr_line(f"activewindow>>{app},{title}", self.now)
        self.daemon._handle_hypr_line(f"activewindowv2>>{address}", self.now)

    def use(self, app: str, title: str = "", seconds: float = 0.0, name: str = "") -> "Desk":
        """Go to this app's window, opening it if there is none, for this long. A second one needs a name."""
        name = name or app
        window = next((w for w in self.windows if w["name"] == name), None)
        if window is None:
            window = self._open(app, title, name)
        self.windows.remove(window)
        self.windows.append(window)
        self._tell_front()
        if title and title != window["title"]:
            window["title"] = title
            self.daemon._handle_hypr_line(f"windowtitlev2>>{window['address']},{title}", self.now)
            self._tell_front()
        self.tick()
        return self.wait(seconds)

    def turn(self, title: str, seconds: float = 0.0) -> "Desk":
        """The window in front changes its title, and Hyprland says so in this order."""
        self.front["title"] = title
        self.daemon._handle_hypr_line(f"windowtitlev2>>{self.front['address']},{title}", self.now)
        self._tell_front()
        self.tick()
        return self.wait(seconds)

    def _open(self, app: str, title: str = "", name: str = "") -> Dict[str, str]:
        self._made += 1
        window = {"name": name or app, "app": app, "title": title or app.capitalize(), "address": f"{self._made:x}a"}
        self.windows.insert(0, window)
        if hasattr(self, "daemon") and self.daemon._running:
            self.daemon._handle_hypr_line(f"openwindow>>{window['address']},1,{app},{window['title']}", self.now)
        return window

    def behind(self, app: str, title: str, name: str = "") -> "Desk":
        """A window that is not in front, new or not, has this title from now on."""
        window = next((w for w in self.windows if w["name"] == (name or app)), None) or self._open(app, title, name)
        assert window is not self.front or len(self.windows) == 1, "that one is in front"
        window["title"] = title
        self.daemon._handle_hypr_line(f"windowtitlev2>>{window['address']},{title}", self.now)
        self.tick()
        return self

    def wait(self, seconds: float) -> "Desk":
        """Let time go by, waking the daemon when it asked to be."""
        until = self.now + seconds
        while self.now < until - 0.001:
            step = min(self._next(), until - self.now)
            self.now += step
            self.mono += step
            self.tick()
        return self

    def close(self) -> "Desk":
        """Close the window in front."""
        self._gone(self.front["address"])
        return self

    def do(self, cmd: str, **args: Any) -> "Desk":
        """A command from the bar or the command line."""
        self.daemon._handle_command({"cmd": cmd, **args})
        self.tick()
        return self

    def leave(self, seconds: float, *restarts: Tuple[float, float, bool]) -> "Desk":
        """Nobody at the computer for this long. The desktop says so after three quiet minutes.

        The daemon may restart meanwhile: so many seconds after they left, for how long it is down, and whether it is killed.
        """
        left, self.gone = self.now, seconds > 180
        for at, gap, killed in (*restarts, (seconds, -1.0, False)):
            if self.gone and not self._left:
                self.wait(min(at, 180) - (self.now - left))
                if at >= 180:
                    self._left = left
                    self.do("input", idle=True, lastInput=left)
            self.wait(at - (self.now - left))
            if gap >= 0:
                if at + gap >= 180:
                    self._left = left
                self.restart(gap, killed)
        self.gone, self._left = False, 0.0
        return self.do("input", idle=False)

    def sleep(self, seconds: float) -> "Desk":
        """The computer sleeps: its other clock stands still."""
        self.now += seconds
        self.tick()
        return self

    def write(self, cfg: Dict[str, Any]) -> None:
        self.config_path.write_text(json.dumps(cfg), encoding="utf-8")

    def edit(self, change: Callable[[Dict[str, Any]], Any], reload: bool = True) -> "Desk":
        """Change the settings in the file, as the Dashboard or an editor does."""
        cfg = json.loads(self.config_path.read_text(encoding="utf-8"))
        change(cfg)
        self.write(cfg)
        return self.do("reload") if reload else self

    def teach(self, app: str, title: str, group: str) -> "Desk":
        """Label a window in the Dashboard, which is another process."""
        with focusguard_core.ActivityStore(self.dir / "activity.db") as store:
            self.mod.PersonalClassifier(store.conn).train_example(app, title, group, source="user")
        return self

    # ---- what happened ----

    def said(self, limit: Optional[str] = None, since: float = 0.0) -> List[Event]:
        return [e for e in self.events if e.kind == "note" and limit in (None, e.limit) and e.at >= since]

    def asked(self, name: str, since: float = 0.0) -> List[float]:
        """When this window was asked to close, and did or did not."""
        return [e.at for e in self.events if e.kind in ("asked", "close") and e.text == name and e.at >= since]

    def closed(self, limit: Optional[str] = None, since: float = 0.0) -> List[float]:
        return [e.at for e in self.events if e.kind == "close" and limit in (None, e.limit) and e.at >= since]

    def left(self, index: int = 0) -> float:
        """Seconds left on a limit without the chill bank."""
        rule = self.daemon.config["limits"][index]
        return float(rule["dailyMinutes"]) * 60.0 - self.daemon._rule_used_with_live(rule, self.now)


# An afternoon of work and an evening of games, a film, and some reading, with
# the settings FocusGuard comes with. Minutes, app, title.
EVENING = (
    (120, "code", "essay.py"), (28, "steam", "Dungeon"), (6, "code", "essay.py"), (13, "steam", "Dungeon"),
    (4, "code", "essay.py"), (1.5, "steam", "Dungeon"), (3, "code", "essay.py"), (15, "steam", "Dungeon"),
    (10, "discord", "Friends"), (15, "steam", "Dungeon"), (45, "code", "essay.py"), (33, "mpv", "Film"), (10, "brave", "Pictures : reddit"),
    (20, "steam", "Dungeon"),
)


def evening(mode: str = "enforce", plan: Any = EVENING, **config: Any) -> List[Event]:
    """What is said and closed. Whoever loses a window goes back to the essay for the time planned."""
    with Desk(start="16:00", enforcementMode=mode, **config) as desk:
        for minutes, app, title in plan:
            until, closed = desk.at + minutes * 60, len(desk.closed())
            desk.use(app, title)
            while desk.at < until - 0.01:
                desk.wait(min(5.0, until - desk.at))
                if len(desk.closed()) > closed:
                    desk.use("code", "essay.py", until - desk.at)
        return desk.events


if __name__ == "__main__":
    for enforcement in ("enforce", "remind"):
        happened = evening(enforcement)
        print(f"{enforcement}: {sum(e.kind == 'note' for e in happened)} notifications, {sum(e.kind == 'close' for e in happened)} closed")
        for event in happened if "-v" in sys.argv else []:
            print(f"  {dt.timedelta(hours=16, seconds=int(event.at))}  {event.kind:5}  {event.text}")
