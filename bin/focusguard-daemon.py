#!/usr/bin/env python3
"""Event-driven, zero-polling Hyprland daemon for FocusGuard (io.github.abdulrahmanhr.focusguard).

Communicates with Service.qml over newline-delimited JSON on stdin/stdout and
listens to Hyprland's IPC socket2 using selectors.DefaultSelector().
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import json
import os
import re
import selectors
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from focusguard_core import (  # noqa: E402
    CONFIG_PATH,
    EXPORTS_DIR,
    AI_CATEGORY_SUFFIX,
    PRIVATE_WINDOW_TITLE,
    VALID_ENFORCEMENT_MODES,
    VALID_GROUPS,
    VALID_RULE_MODES,
    ActivityStore,
    bar_icon,
    Classifier,
    LimitEvaluator,
    PlayBank,
    clean_warnings,
    config_lock,
    ensure_config,
    good_limits,
    is_in_schedule,
    local_day_bounds,
    ACTIVITY_SURE,
    labels,
    normalize_activity,
    normalize_group,
    objects_in,
    own_list,
    range_bounds,
    read_label,
    opens_private_window,
    MAX_TITLE,
    redact_title_if_private,
    rule_matches,
    save_config,
    shown_activity,
)
from focusguard_labels import Labels  # noqa: E402
from focusguard_apps import DesktopApps, is_game_process  # noqa: E402
from focusguard_coach import SLEEP_SEC, Coach, clean_settings  # noqa: E402
import focusguard_sound  # noqa: E402
from focusguard_ml import PersonalClassifier, shows_pages  # noqa: E402
from focusguard_presence import AWAY, CONFIRM_SEC, Gamepads, Presence, gather  # noqa: E402


# How often the totals are re-sent while focus or chill time is running.
STATUS_REFRESH_SECONDS = 60.0
# In place of an app in sessions_over, for a focus session. No app name begins with a space.
FOCUS_SESSION = " focus session"
# How long a window stays open when its limit is reached without a warning before.
CLOSE_GRACE_SECONDS = 300.0
# The same when a limit starts closing again not long after the user last heard of it, once in STANDS_SECONDS.
AGAIN_SECONDS = 60.0
# And for a window that a second change, not long after another, brings into a limit.
MOVED_SECONDS = 45.0
# If time was given back since a limit last warned, it warns once more this long before it closes a window.
LAST_CALL_SECONDS = 60.0
# A warning that leaves less than this comes too late, so the window stays open longer.
REACT_SECONDS = 45.0
# How long before the same warning may be sent again.
REPEAT_SECONDS = 900.0
# What the user was told holds for this long, whatever is renamed, labelled, or switched off and on again.
STANDS_SECONDS = 1800.0
# How long a reminder of a used-up limit is remembered over a restart: a day, even one with an extra hour.
REMINDED_SECONDS = 90000.0
# This much time earned or given back is worth a new warning.
REARM_SECONDS = 120.0
UNSETTLED_DWELLS = 3  # times minDwellSeconds, after which a window or page counts although its title does not settle
MAX_PAGES_PASSED = 30  # Pages to remember while the title in front does not settle.
LIMIT_JUMP_SECONDS = 5.0  # less than this moved into or out of a limit is only rounding
NOT_TOLD = -1.0  # in place of when the user heard about a limit: something changed since
DIALOG_SECONDS = 10.0  # a new window this soon after another of its process was asked to close is about that
AWAY_STORE_SECONDS = 300.0
# The database's user_version once history has been decided again: 4 in 1.6.0,
# 5 for the ten activities.
HISTORY_VERSION = 5


def _emit(payload: Dict[str, Any]) -> None:
    try:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    except BrokenPipeError:
        sys.exit(0)


def _hypr_socket2_path() -> Optional[Path]:
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    if not runtime_dir or not sig:
        return None
    return Path(runtime_dir) / "hypr" / sig / ".socket2.sock"


def _query_active_window() -> Tuple[str, str, str, Optional[int]]:
    """Query hyprctl activewindow -j once to get (app, title, address, pid)."""
    if not shutil.which("hyprctl"):
        return "", "", "", None
    try:
        proc = subprocess.run(
            ["hyprctl", "activewindow", "-j"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return "", "", "", None
        data = json.loads(proc.stdout)
        if not isinstance(data, dict):
            return "", "", "", None
        app = str(data.get("class") or data.get("initialClass") or "")
        title = str(data.get("title") or data.get("initialTitle") or "")
        addr = str(data.get("address") or "")
        pid_raw = data.get("pid")
        pid = int(pid_raw) if isinstance(pid_raw, int) and pid_raw > 0 else None
        return app, title, addr, pid
    except (OSError, ValueError, subprocess.SubprocessError):
        return "", "", "", None


def _bare_address(address: Optional[str]) -> str:
    """hyprctl prints window addresses with a 0x prefix; socket2 events do not."""
    return str(address or "").strip().lower().removeprefix("0x")


def _query_client(address: str) -> Optional[Dict[str, Any]]:
    """Return what Hyprland knows about one window, or None if it cannot be found."""
    if not address or not shutil.which("hyprctl"):
        return None
    try:
        proc = subprocess.run(
            ["hyprctl", "clients", "-j"], capture_output=True, text=True, timeout=2.0, check=False
        )
        for client in json.loads(proc.stdout or "[]"):
            if _bare_address(client.get("address")) == _bare_address(address):
                return client
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        pass
    return None


def _query_open_windows() -> Optional[List[str]]:
    """The addresses of all windows, or None if nobody could say."""
    if not shutil.which("hyprctl"):
        return None
    try:
        proc = subprocess.run(["hyprctl", "clients", "-j"], capture_output=True, text=True, timeout=2.0, check=False)
        return [str(client["address"]) for client in json.loads(proc.stdout)] if proc.returncode == 0 else None
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None


def _query_initial_title(address: str) -> Optional[str]:
    """Return the title a window opened with, or None if it cannot be found."""
    client = _query_client(address)
    return None if client is None else str(client.get("initialTitle") or "")


def _query_pid(address: str) -> Optional[int]:
    pid = (_query_client(address) or {}).get("pid")
    return pid if isinstance(pid, int) and pid > 0 else None


# A mountain, for the peak in FocusGuard's icon. A card can only show an image file in the colours of the file,
# so a glyph, which follows the theme, has to stand in for the icon itself.
CARD_GLYPH = "\uef08"

# What each reminder says, and the buttons under it: (label, session action).
# Clicking the card itself runs the first button, so that one changes nothing.
REMINDERS: Dict[str, Tuple[str, str, Tuple[Tuple[str, str], ...]]] = {
    "nudge": ("{m} minutes without focus", "How about one useful thing? A small step counts.",
              (("OK", "seen"), ("Start a session", "start"))),
    "stand": ("Time to get up", "You have been at the PC for {m} minutes. Stretch and look away for a bit.", ()),
    "drift": ("This looks like chilling", "Your focus session is paused until you go back to it.",
              (("OK", "seen"), ("End session", "stop"))),
    "break": ("Focus done. Take a {m} minute break", "Get up and move. The timer is running.",
              (("OK", "seen"), ("5 more minutes", "extend"), ("Skip break", "skip"))),
    "resume": ("Break is over", "Ready for another {m} minutes of focus?",
               (("OK", "seen"), ("Start", "start"), ("Done for now", "dismiss"))),
}


_FULLSCREEN = (
    ["hyprctl", "activewindow", "-j"],
    lambda out: bool(int(json.loads(out or "{}").get("fullscreen") or 0) & 2),
)
_DND = (["omarchy-shell", "notifications", "isDnd"], lambda out: out.strip() == "on")


def _cannot_show(checks: Tuple[Any, ...] = (_FULLSCREEN, _DND)) -> bool:
    """Whether the shell would file a notification away unseen: fullscreen or Do Not Disturb."""
    for cmd, unseen in checks:
        if not shutil.which(cmd[0]):
            continue
        try:
            done = subprocess.run(cmd, capture_output=True, text=True, timeout=2.0, check=False)
            if done.returncode == 0 and unseen(done.stdout):
                return True
        except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
            continue
    return False


def _play_sound(name: str, settings: Any) -> bool:
    """Play a reminder's sound, unless sounds are off or Do Not Disturb is on. Returns whether it played.

    Fullscreen does not silence it: the card is hidden then, so the sound is
    the only way to learn that a session or a limit has run out.
    """
    settings = clean_settings(settings)
    if not settings["soundEnabled"] or _cannot_show((_DND,)):
        return False
    return focusguard_sound.play(name, focusguard_sound.volume_now(settings), settings["soundProfile"])


def _send_reminder(kind: str, minutes: int, session: Optional[int] = None) -> None:
    """Show a coach reminder with buttons that act on the session."""
    title, body, actions = REMINDERS[kind]
    title, body = title.format(m=minutes), body.format(m=minutes)
    notify = shutil.which("omarchy-notification-send")
    if not notify:
        _send_notification(title, body)
        return
    cmd = [notify, "-g", CARD_GLYPH, "-u", "normal"]
    if kind in ("break", "resume"):
        cmd.append("--sticky")
    cmd += [title, body]
    for label, action in actions:
        if session is not None and action in ("stop", "skip", "extend"):
            action = f"{action}:{session}"  # an old card must not touch a newer session
        cmd += ["--action", label, "omarchy-shell", "focusguard", "session", action]
    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def _send_notification(title: str, body: str, urgency: str = "normal") -> None:
    """Send desktop notification using argv list (never shell=True)."""
    omarchy_notify = shutil.which("omarchy-notification-send")
    if omarchy_notify:
        cmd = [omarchy_notify, "-g", CARD_GLYPH, "--urgency", urgency, title, body]
    else:
        notify_send = shutil.which("notify-send")
        if not notify_send:
            return
        cmd = [notify_send, "-u", urgency, "-a", "FocusGuard", title, body]
    try:
        subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass


def _close_window(address: str, pid: Optional[int]) -> bool:
    """Close active Hyprland window by address (fallback pid), never shell=True."""
    if not shutil.which("hyprctl"):
        return False
    target = None
    if address:
        norm = address if address.startswith("0x") else f"0x{address}"
        target = f"address:{norm}"
    elif pid is not None and pid > 0:
        target = f"pid:{pid}"
    if not target:
        return False
    try:
        subprocess.Popen(
            ["hyprctl", "dispatch", "closewindow", target],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except OSError:
        return False


class FocusGuardDaemon:
    def __init__(self, config_path: Optional[Path] = None, db_path: Optional[Path] = None) -> None:
        self.config_path = Path(config_path) if config_path else CONFIG_PATH
        self.config = ensure_config(self.config_path)
        self.config_broken = not self._config_readable()  # and these are not the user's settings
        self.store = ActivityStore(db_path)
        ml_cfg = self.config.get("ml") or {}
        self.ml_model = PersonalClassifier(self.store.conn)
        self.classifier = Classifier(
            self.config.get("categories", []),
            self.config.get("studyKeywords", []),
        )

        self.running = True
        self.is_afk = False
        self.last_presence = ("active", "input")  # as last sent: state and reason
        self.active_app = ""
        self.active_title = ""
        self.active_address = ""
        self.active_pid: Optional[int] = None
        self.active_category = "Uncategorized"
        self.active_group = "neutral"
        self.active_override: Optional[str] = None
        self.active_activity: Optional[str] = None
        self.overrides_by_key: Dict[str, str] = {}
        self.app_overrides: Dict[str, Tuple[str, float]] = {}
        self.last_status_ts = 0.0
        self._desktop_apps = DesktopApps()
        self._known_apps: Dict[str, Optional[str]] = {}  # what looking up each app found while this runs
        # How the active window was decided; see Classifier.decide.
        self.active_reason: Dict[str, Any] = {}
        self._running = self._switched_on()  # the main switch
        # Windows labelled while an app session runs; those labels beat it.
        self.session_choices: set = set()
        # Window -> the (app, title) that was labelled when it was marked, for Auto.
        self.window_labels: Dict[str, List[Tuple[str, str]]] = {}
        self._last_wake: Optional[Tuple[float, float]] = None
        self.coach = Coach(self.store.conn, self.config.get("coach"), time.time(), lambda: _cannot_show())
        self._was_focusing = self.coach.phase == "focus"
        # Window address -> whether it is a private browser window. Chromium
        # browsers only say so in the first title, so it is remembered.
        self.private_windows: Dict[str, bool] = {}
        self._opened_private = False
        self._heard: set = set()  # reminder kinds whose latest sound was played
        self.pending_window: Optional[Dict[str, Any]] = None
        self.last_title, self.title_at = ("", ""), 0.0  # the title in front, counted yet or not, and since when
        self.settled = True  # whether the title that counts stayed for minDwellSeconds
        self.on_it: Optional[Tuple[Tuple[str, str], float]] = None  # a limit that is due, its window, and since when it is about all titles there
        self._latest_address = ""
        self._awaits_address = 0.0  # since when it is still to come which window the last "activewindow" was about

        self.span_start_ts = time.time()
        self.snoozed_until: Dict[str, float] = {}
        # What the user knows about each closing limit; see _closes_in(). All of it is saved with the
        # timers, and the limits go by the names _limit_keys() gives them.
        # Limit -> when the user was last told about it today, and from when it may close windows.
        self.close_from: Dict[str, Tuple[float, float]] = {}
        # Limit -> when it last said that it closes a window, or closed one; at which look, and at which one
        # the first time was of those that came not long after each other; and what it covered then and since.
        self.heard: Dict[str, Tuple[float, int, int, List[Dict[str, str]]]] = {}
        # Window -> limit -> until when it stays open, as the user was told, and the look at which that was
        # settled. Below zero: they have yet to be told, and it then stays open for that many seconds.
        self.promised: Dict[str, Dict[str, Tuple[float, int]]] = {}
        # Limit -> seconds it was given back since the user was told, by work, a setting, a label, or midnight.
        self.given_back: Dict[str, float] = {}
        # Limit -> when one of its windows was last in front, and what was left then.
        self.last_in_front: Dict[str, Tuple[float, float]] = {}
        # Limit -> when it was last looked at; for the day's minutes and for the chill bank, what was left
        # and whether it was running out; and whether it matched the window in front.
        self.limit_left: Dict[str, Tuple[float, Dict[str, Tuple[float, bool]], bool]] = {}
        # What was there first, a limit or a window? Looks at the limits are counted, to put the two in order.
        self.looks = 1
        # Limit -> what it covers, whether it is in force, and the looks at which either began.
        # Under "", the looks at which the user last labelled a window, and last changed the matching rules.
        self.began: Dict[str, Tuple[str, bool, int, int]] = {}
        # Window -> the looks at which it was opened, and was last in front. Below zero: it was found open.
        self.known_at: Dict[str, Tuple[int, int]] = {}
        # Window -> its title then, and the limits that covered it. Not saved, so that no title is.
        self.covered: Dict[str, Tuple[str, List[str]]] = {}
        # Limit -> when it was last in force again and gave its one minute.
        self.again_at: Dict[str, float] = {}
        # Limit -> when, and at which look, it last left five minutes to a window that a label or a session brought into it.
        self.brought_by: Dict[str, Tuple[float, int]] = {}
        # App whose session ended -> what it counted as, until a limit has made up for the surprise.
        self.sessions_over: Dict[str, str] = {}
        # Window that was asked to close and is still open, or a dialog that came of it -> up to when what comes
        # up is its doing, not counting the time that takes; at which look it was asked; and its process.
        self.asked_to_close: Dict[str, Tuple[float, int, int]] = {}
        self.dialogs: Dict[str, Tuple[float, int]] = {}  # process -> when a dialog last came up, and how many did without half an hour between them
        self.labelled = self.rules_changed = False  # since the last look, by a command or in the config
        self.chosen = ""  # the window the user has just labelled
        self.limit_keys: Dict[int, str] = {}  # what each limit in the config is remembered under
        self._restored: set = set()  # limits not looked at since the restart
        self.limits_moved = False
        self.history_version = self.store.conn.execute("PRAGMA data_version").fetchone()[0]
        self.last_notify_at: Dict[str, float] = {}
        self.more_time: Dict[str, float] = {}  # limit -> how far it was used when a setting gave it more time
        self.last_close_at: Dict[str, float] = {}
        self.least_left: Dict[str, float] = {}
        self.last_alert: Dict[str, Any] = {
            "level": "none",
            "ruleId": "",
            "ruleName": "",
            "remainingSec": 0,
        }

        self.selector = selectors.DefaultSelector()
        self.gamepads = Gamepads(
            lambda fd: self.selector.register(fd, selectors.EVENT_READ, data="gamepad"), self.selector.unregister
        )
        self.presence = Presence(time.time(), lambda evidence: gather(evidence), self.gamepads)
        # Time stored before this was judged by an earlier run and stays as it is.
        self._watched_from = time.time()
        self._watched_until = 0.0  # by that earlier run
        self._somebody_by = 0.0  # until when nothing is closed, as nobody has said yet whether anyone is there
        self.hypr_sock: Optional[socket.socket] = None
        self.hypr_buf = b""
        self.stdin_buf = b""
        self.reconnect_delay = 1.0
        self.next_reconnect_ts = 0.0
        self._restore_timers(time.time())

    def _window_key(self) -> str:
        if self.active_address:
            return f"addr:{self.active_address}"
        return f"win:{self.active_app}\x00{self.active_title}"

    @staticmethod
    def _app_override_category(group: str) -> str:
        if group == "work":
            return "Focus > Study Session"
        if group == "play":
            return "Chill > Manual Session"
        return "Neutral > Manual Session"

    def _prune_app_overrides(self, now_ts: Optional[float] = None) -> list[str]:
        now = now_ts if now_ts is not None else time.time()
        expired = [
            app_key
            for app_key, (_grp, exp_ts) in self.app_overrides.items()
            if exp_ts > 0.0 and exp_ts <= now
        ]
        for app_key in expired:
            self.sessions_over[app_key] = self.app_overrides.pop(app_key)[0]
        return expired

    def _sync_expired_app_overrides(self, now_ts: Optional[float] = None) -> bool:
        now = now_ts if now_ts is not None else time.time()
        active_key = self.active_app.strip().lower()
        active_exp = self.app_overrides.get(active_key)
        active_expired = (
            active_exp is not None and active_exp[1] > 0.0 and active_exp[1] <= now
        )
        if active_expired:
            self._flush_span(now)
        expired = self._prune_app_overrides(now)
        if active_expired:
            self._refresh_classification(now)
            return True
        return bool(expired)

    def _active_app_override(
        self, app: Optional[str] = None, now_ts: Optional[float] = None
    ) -> Optional[Tuple[str, float]]:
        now = now_ts if now_ts is not None else time.time()
        self._prune_app_overrides(now)
        app_key = (self.active_app if app is None else app).strip().lower()
        if not app_key:
            return None
        return self.app_overrides.get(app_key)

    def _next_app_override_wakeup(self, now_ts: float) -> Optional[float]:
        earliest: Optional[float] = None
        for _grp, exp_ts in self.app_overrides.values():
            if exp_ts > now_ts:
                rem = exp_ts - now_ts
                if earliest is None or rem < earliest:
                    earliest = rem
        return earliest

    def _decide_active(self) -> Dict[str, Any]:
        return self.classifier.decide(
            self.active_app,
            self.active_title,
            override_group=self.overrides_by_key.get(self._window_key()),
            ml_model=self.ml_model,
            ml_config=self.config.get("ml"),
        )

    def _refresh_classification(self, now_ts: Optional[float] = None) -> None:
        now = now_ts if now_ts is not None else time.time()
        focusing = self.coach.phase == "focus"
        if self._was_focusing and not focusing:
            self.sessions_over[FOCUS_SESSION] = "work"
        self._was_focusing = focusing
        self.ml_model.refresh()  # The Dashboard and CLI teach too.
        self._look_up_app()
        self.active_override = normalize_group(self.overrides_by_key.get(self._window_key()))
        app_ovr = self._active_app_override(self.active_app, now)
        decision = self._decide_active()
        chosen_since = self.ml_model.window_key(self.active_app, self.active_title) in self.session_choices
        if self.active_override is None and app_ovr is not None and not (decision["source"] == "taught" and chosen_since):
            self.active_group = normalize_group(app_ovr[0]) or "neutral"
            self.active_category = self._app_override_category(self.active_group)
            guess, sure = self._activity_in(self.active_group)
            self.active_activity = normalize_activity(app_ovr[0]) or guess
            guessed = self.active_activity is not None and normalize_activity(app_ovr[0]) is None
            self.active_reason = {
                "source": "session", "activityUnsure": guessed and sure < ACTIVITY_SURE, "activityGuessed": guessed and sure < 1.0,
            }
            return
        if self.coach.phase == "focus" and decision["unsure"]:
            # In a focus session the user gets the benefit of the doubt.
            self.active_category, self.active_group = "Focus > Focus Session", "work"
            self.active_reason = {**decision, "source": "session", "unsure": False}
            self.active_activity, sure = self._activity_in("work")
            self.active_reason["activityUnsure"] = sure < ACTIVITY_SURE
            self.active_reason["activityGuessed"] = sure < 1.0
            return
        self.active_category, self.active_group = decision["category"], decision["group"]
        self.active_activity = decision["activity"]
        self.active_reason = decision

    def _look_up_app(self) -> None:
        """Ask the system, once per app, what the app in front is for."""
        app = self.active_app.strip().lower()
        if not app:
            return
        if app not in self._known_apps:
            found = self._desktop_apps.activity(app)
            if found is None and not shows_pages(app) and self.ml_model.app_activity(app) is None:
                # Nobody knows this app, so see whether a game launcher started it.
                if not self.active_pid and not self.active_address:
                    return  # Its address comes with the next event.
                if is_game_process(app, self.active_pid or _query_pid(self.active_address)):
                    found = "playing"
            self._known_apps[app] = found
        # Again each time, because clearing history also clears what was stored.
        self.ml_model.learn_app(app, self._known_apps[app])

    def _update_history(self) -> None:
        """Go over history once after an update that changed how windows are decided."""
        conn = self.store.conn
        if conn.execute("PRAGMA user_version").fetchone()[0] >= HISTORY_VERSION:
            if self.store.has_legacy_activities():
                self.store.fill_activities(self.classifier, self.ml_model, self.config.get("ml"))
            return
        # Every step only touches what still needs it, so being stopped halfway,
        # or meeting another process, costs nothing but doing it again.
        for (app,) in conn.execute("SELECT DISTINCT app FROM spans").fetchall():
            self.ml_model.learn_app(app, self._desktop_apps.activity(app))
        self.ml_model.update_legacy_labels()
        if self._ml_enabled():
            # Not today: that would change what is left of today's limits and chill
            # time all at once, and a limit may close windows.
            today, _ = local_day_bounds()
            self.store.rescore_uncertain(self.classifier, self.ml_model, self.config.get("ml"), 0.0, until_ts=today)
        self.store.fill_activities(self.classifier, self.ml_model, self.config.get("ml"))
        self.store.note_update(time.time())
        conn.execute(f"PRAGMA user_version = {HISTORY_VERSION}")
        conn.commit()

    def _activity_in(self, group: str) -> Tuple[Optional[str], float]:
        return self.ml_model.activity(self.active_app, self.active_title, group)

    def _coach_tick(self, now: float, mono: Optional[float] = None) -> bool:
        """Tell the coach what is going on; return True if the session changed."""
        if not self._running:
            return False
        phase = self.coach.phase
        for reminder in self.coach.observe(now, self.active_group, self.is_afk, mono):
            _send_reminder(reminder["kind"], reminder["minutes"], reminder["session"])
            # A card shown again after fullscreen was already heard the first time.
            if not (reminder.get("again") and reminder["kind"] in self._heard):
                self._heard.discard(reminder["kind"])
                if _play_sound(reminder["kind"], self.config.get("coach")):
                    self._heard.add(reminder["kind"])
        if self.coach.phase == phase:
            return False
        self._phase_changed(now)
        return True

    def _woke(self, now: float, mono: float) -> bool:
        """Account for the time since the last wake, leaving out any the computer slept."""
        slept = 0.0
        if self._last_wake is not None:
            slept = (now - self._last_wake[0]) - (mono - self._last_wake[1])
        self._last_wake = (now, mono)
        if slept < -LIMIT_JUMP_SECONDS:
            self._clock_set_back(-slept)
        if slept >= SLEEP_SEC:
            self._flush_span(max(self.span_start_ts, now - slept))
            self.span_start_ts = now
            if self.pending_window is not None:
                self.pending_window["seenAt"] = self.pending_window["firstSeenAt"] = now
            self.presence.look_soon(now)
            self.limit_left.update({k: (then + slept, *was) for k, (then, *was) in self.limit_left.items()})
            if not self.is_afk:  # else it is all put off on coming back
                self._put_off_closing(now - slept, now)
        return self._coach_tick(now, mono)

    def _check_presence(self, now: float) -> bool:
        """Look for the user if it is time to, and act on what was found; true if that changed."""
        if not self._running:
            return False
        before = (self.is_afk, self.last_presence)
        self.presence.look(
            now, self.config.get("presence") or {}, float(self.config["afkTimeoutSeconds"]),
            self.active_activity == "playing" and not shows_pages(self.active_app),
        )
        away = self.presence.state == AWAY
        since = min(now, max(self.presence.since, self._watched_from))
        if away and (not self.is_afk or since < self.coach.away_from):
            if self.pending_window is not None and not self.pending_window["app"]:
                self.pending_window = None  # Locking took the focus; the window is still the same.
            self._coach_tick(now)
            self._flush_span(now)
            self._store_away(since, now)
            self.coach.away_since(now, since)
            self._put_off_closing(max(self.presence.since, self._watched_until), since)  # if they left before this run began
            self.coach.away_from = since
            self._nobody_heard(since)
            self.coach.save(now)
        elif self.is_afk and not away:
            self._flush_span(now)
            self._put_off_closing(self.coach.away_from, now)
            self.coach.away_from = 0.0
            self.coach.save(now)
        self.is_afk = away
        self.last_presence = (self.presence.state, self.presence.reason)
        return (self.is_afk, self.last_presence) != before

    def _nobody_heard(self, since: float) -> None:
        """What limits said after this was said to an empty chair, so it has to be said again."""
        for key in [k for k, (told, _) in self.close_from.items() if told > since]:
            told, _ = self.close_from.pop(key)
            for waits in self.promised.values():
                if waits.get(key, (0.0, 0))[0] > since:
                    waits[key] = (min(told - waits[key][0], -MOVED_SECONDS), waits[key][1])

    def _put_off_closing(self, since: float, until: float) -> None:
        """Nobody could save anything in this time, so what was left of the time to do so is still left."""
        until = max(since, until)
        self.close_from.update({k: (told, at + until - since) for k, (told, at) in self.close_from.items() if at > since})
        for waits in self.promised.values():
            waits.update({k: (at + until - since, look) for k, (at, look) in waits.items() if at > since})

    def _go_on_waiting(self, now: float) -> None:
        """After a restart: what was left of a wait when they left is still left.

        If nobody was there, or a wait has run out since, or is about to, the shell may yet say that nobody is.
        Nothing is closed until then. It says nothing if somebody is, so that is for a minute at most.
        """
        self._watched_until, away_from, self.coach.away_from = self.coach.saved_at, self.coach.away_from, 0.0
        if away_from:
            self._put_off_closing(away_from, now)
            self._watched_until = now
        waits = [until for _, until in self.close_from.values()] + [until for waits in self.promised.values() for until, _ in waits.values()]
        if away_from or any(self._watched_until < until < now + 2 * CONFIRM_SEC for until in waits):
            self._somebody_by = now + AGAIN_SECONDS
            self.coach.save(now)  # so that another restart does not put it off again

    def _clock_set_back(self, by: float) -> None:
        """What was a minute ago still is, and what is promised for in a minute comes in a minute."""
        self.close_from.update({k: (told if told == NOT_TOLD else told - by, at - by) for k, (told, at) in self.close_from.items()})
        for waits in self.promised.values():
            waits.update({k: (at - by if at > 0.0 else at, look) for k, (at, look) in waits.items()})
        for times in (self.again_at, self.last_notify_at, self.last_close_at):
            times.update({k: at - by for k, at in times.items()})
        for noted in (self.heard, self.brought_by, self.last_in_front, self.limit_left, self.asked_to_close, self.dialogs):
            noted.update({k: (at - by, *what) for k, (at, *what) in noted.items()})
        self.title_at -= by
        self.on_it = self.on_it and (self.on_it[0], self.on_it[1] - by)
        if self.pending_window is not None:
            self.pending_window["seenAt"] -= by
            self.pending_window["firstSeenAt"] -= by
            pages = self.pending_window["pages"]
            pages.update({page: (at - by, title) for page, (at, title) in pages.items()})

    def _store_away(self, since: float, until: float) -> None:
        """Turn what was stored for this time into time away, so that every total follows."""
        db = self.store.conn
        until += 5.0  # a snapshot may have stored a moment more than this pass began with
        db.execute(
            "INSERT INTO spans (start_ts, end_ts, app, title, category, group_name, is_afk, override_group, activity) "
            "SELECT ?, end_ts, app, title, category, group_name, 1, override_group, activity FROM spans "
            "WHERE is_afk = 0 AND start_ts < ? AND end_ts > ? AND end_ts <= ? ORDER BY id",
            (since, since, since, until),
        )
        db.execute("UPDATE spans SET end_ts = ? WHERE is_afk = 0 AND start_ts < ? AND end_ts > ? AND end_ts <= ?",
                   (since, since, since, until))
        db.execute("UPDATE spans SET is_afk = 1 WHERE is_afk = 0 AND start_ts >= ? AND end_ts <= ?", (since, until))
        db.commit()

    def _switched_on(self) -> bool:
        return self.config.get("enabled", True) is not False

    def _apply_switch(self, now: float) -> None:
        """Start or stop everything after the main switch changed."""
        self.pending_window = None
        self.last_alert = {"level": "none", "ruleId": "", "ruleName": "", "remainingSec": 0}
        self._running = self._switched_on()
        self._watched_from = now
        # No time is counted while it is off.
        self._stop_the_clock(now)
        if self._running:
            self._look_at_front_window()
            self.span_start_ts = now
            self._connect_hyprland()
            return
        self.began.update({key: (covers, False, *looks) for key, (covers, _, *looks) in self.began.items()})
        self.coach.switch_off(now)
        self.gamepads.close()
        self.is_afk, self.last_presence, self.coach.away_from = False, ("active", "input"), 0.0
        self._disconnect_hyprland()
        self.next_reconnect_ts = 0.0
        self._no_window()

    def _no_window(self) -> None:
        """Nothing is in front, so there is nothing to count or to close."""
        self.active_app = self.active_title = self.active_address = ""
        self.active_pid = None
        self.active_category, self.active_group = "Uncategorized", "neutral"
        self.active_override = None
        self.active_activity = None
        self.active_reason = {}

    def _look_at_front_window(self) -> None:
        app, title, address, self.active_pid = _query_active_window()
        self.active_address = self._latest_address = _bare_address(address)
        self.active_app, self.active_title = app, self._redact(app, title, self.active_address)
        self.settled = True
        self._refresh_classification()
        if app or title:
            self._found_open([self._window()])

    def _found_open(self, windows: List[str]) -> None:
        """These windows are open, and nobody saw when they were opened."""
        new = [window for window in windows if window not in self.known_at]
        if new:
            self.known_at.update(dict.fromkeys(new, (-self.looks, -self.looks)))

    def _note_open_windows(self, addresses: Optional[List[str]]) -> None:
        """On connecting to the desktop: which windows there are. Later ones are announced."""
        if addresses is None:
            return
        windows = [_bare_address(address) for address in addresses]
        for known in (self.known_at, self.covered, self.promised, self.asked_to_close, self.last_close_at):
            for window in [w for w in known if w not in windows and w != self._window()]:
                del known[window]
        self._found_open(windows)

    def _view(self) -> Tuple[str, str, str, str, Optional[str]]:
        """What the window in front is and counts as, as rule_matches() asks for it."""
        return self.active_app, self.active_title, self.active_category, self.active_group, self.active_activity

    def _window(self) -> str:
        return self.active_address or self.active_app or "active"

    def _store_every(self) -> float:
        return AWAY_STORE_SECONDS if self.is_afk else STATUS_REFRESH_SECONDS

    def _stop_the_clock(self, now: float) -> None:
        """No limit was running out up to now, whatever was in front."""
        for key, (_, parts, matched) in self.limit_left.items():
            self.limit_left[key] = (now, {name: (left, False) for name, (left, _) in parts.items()}, matched)

    def _keep_timers(self) -> None:
        """Hand the coach the other running timers, which it saves with its own."""
        self.coach.extra = {
            "snoozed": self.snoozed_until, "overrides": self.app_overrides, "notified": self.last_notify_at,
            "closeFrom": self.close_from, "heardOf": self.heard, "promised": self.promised, "givenBack": self.given_back,
            "lastInFront": self.last_in_front, "limitLeft": self.limit_left, "leastLeft": self.least_left, "moreTime": self.more_time,
            "began": self.began, "knownAt": self.known_at, "againAt": self.again_at, "dialogCount": self.dialogs, "broughtBy": self.brought_by, "sessionsOver": self.sessions_over,
            "labels": self.config.get("activities"),
        }

    def _restore_timers(self, now: float) -> None:
        extra = self.coach.extra if isinstance(self.coach.extra, dict) else {}
        try:
            # After a long pause everything starts afresh, except that a limit that said it is used up has said so.
            for notified, kept in ((extra.get("notified", {}), 3600.0), ((self.coach.old_extra or {}).get("notified", {}), 0.0)):
                self.last_notify_at.update({
                    str(k): float(v) for k, v in notified.items()
                    if now - float(v) < (REMINDED_SECONDS if str(k).endswith(("|exceeded", "|blocked")) else kept)
                })
            self.snoozed_until.update({str(k): float(v) for k, v in extra.get("snoozed", {}).items() if float(v) > now})
            self.least_left.update({str(k): float(v) for k, v in extra.get("leastLeft", {}).items()})
            self.more_time.update({str(k): float(v) for k, v in (extra or self.coach.old_extra or {}).get("moreTime", {}).items()})
            if "heardOf" in extra:  # Until 1.8.1 a limit could count as told without a word: tell the user again.
                self.close_from.update({str(k): (float(told), float(at)) for k, (told, at) in extra.get("closeFrom", {}).items()})
            for kept, name, kind in (
                (self.given_back, "givenBack", float), (self.again_at, "againAt", float),
                (self.sessions_over, "sessionsOver", str),
            ):
                kept.update({str(k): kind(v) for k, v in extra.get(name, {}).items()})
            for kept, name, kinds in (
                (self.heard, "heardOf", (float, int, int, list)), (self.began, "began", (str, bool, int, int)),
                (self.last_in_front, "lastInFront", (float, float)), (self.known_at, "knownAt", (int, int)), (self.brought_by, "broughtBy", (float, int)),
                (self.dialogs, "dialogCount", (float, int)),
            ):
                kept.update({str(k): tuple(kind(v) for kind, v in zip(kinds, values)) for k, values in extra.get(name, {}).items()})
            self.promised.update({
                str(w): {str(k): (float(until), int(look)) for k, (until, look) in waits.items()} for w, waits in extra.get("promised", {}).items()
            })
            self.limit_left.update({
                str(k): (float(then), {str(n): (float(left), False) for n, (left, _) in parts.items()}, bool(matched))
                for k, (then, parts, matched) in extra.get("limitLeft", {}).items()
            })
            self._restored = set(self.limit_left)
            self.looks = max([1, *(abs(last) for _, last in self.known_at.values()), *(max(began[2:]) for began in self.began.values())])
            self.app_overrides.update({str(k): (str(g), float(t)) for k, (g, t) in extra.get("overrides", {}).items()})
            self._prune_app_overrides(now)  # Some ended while this was not running.
        except (AttributeError, TypeError, ValueError):
            pass
        self._warn_again_after_labels(extra.get("labels"), now)  # They may have changed while this was not running.
        self._keep_timers()
        self._go_on_waiting(now)

    def _warn_again_after_labels(self, before: Any, now: Optional[float] = None) -> bool:
        """If any label counts as another than it did, no earlier warning lets a limit close a window.

        Kept with the timers, so it holds until the user has heard of it, over a restart too.
        """
        after = self.config.get("activities")
        if before == after:
            return False
        old, new = Labels(before), Labels(after)
        # A label that is new since then used to count as nothing but itself.
        if all((old.resolve(a) if a in old.group else a) == new.resolve(a) for a in new.group) and all(
            new.group.get(a) == group for a, group in old.group.items()
        ):
            return False  # Only added or renamed, which brings nothing into a limit.
        limit_keys = self._limit_keys()
        for rule in self._limits():
            key = limit_keys[id(rule)]
            if rule.get("mode") != "block" and (rule.get("matchType") == "group" or key in self.close_from):
                self._tell_again(key, now if now is not None else time.time())
        return True

    def _limit_keys(self, limits: Any = None) -> Dict[int, str]:
        """Under which name to remember each limit in the config: its id, or what it covers if it was written without one.

        Never its name, or renaming it would lose what the user was promised.
        Of limits that share an id, those after the first are told apart by what they cover.
        """
        rules = self._limits() if limits is None else [rule for rule in limits if isinstance(rule, dict)]
        covers = [f"{rule.get('mode')}:{rule.get('matchType')}:{rule.get('pattern')}" for rule in rules]
        names = [str(rule.get("id") or what) for rule, what in zip(rules, covers)]
        keys: Dict[int, str] = {}
        for rule, name, what in zip(rules, names, covers):
            key = name if name not in keys.values() else f"{name}#{what}#{json.dumps(rule.get('schedule'), default=str)}"
            copies = 1
            while key in keys.values():
                copies += 1
                key = f"{key}#{copies}"
            keys[id(rule)] = key
        return keys

    def _follow_limits(self, before: Any) -> None:
        """A limit that was written without an id, and now covers something else or got an id, is still that limit."""
        old = list(self._limit_keys(good_limits({**self.config, "limits": before})).values())
        new = list(self._limit_keys().values())
        if len(old) != len(new):
            return
        for was, now_is in zip(old, new):
            if was in new or now_is in old:
                continue
            for kept in (self.close_from, self.given_back, self.more_time, self.heard, self.began, self.last_in_front, self.limit_left, self.again_at,
                         self.brought_by, self.least_left, *self.promised.values()):
                if was in kept:
                    kept[now_is] = kept.pop(was)
            for note in [n for n in self.last_notify_at if n.rpartition("|")[0] == was]:
                self.last_notify_at[f"{now_is}|{note.rpartition('|')[2]}"] = self.last_notify_at.pop(note)

    def _forget_notes(self, limit_key: str, *kinds: str) -> None:
        """Forget that these notices about a limit were sent: "warn-", "exceeded-closing", or all of them."""
        for note in list(self.last_notify_at):
            key, _, kind = note.rpartition("|")
            if key == limit_key and kind.startswith(kinds or ("",)):
                del self.last_notify_at[note]

    def _note_more_time(self, before: Dict[str, Any], now: float) -> None:
        """Remember how far a limit was used when a setting gave it more time, for a limit that reminds once a day.

        Once that time is used up as well, it says so again. See _more_time_used().
        """
        def left(rule: Dict[str, Any], config: Dict[str, Any], used: float) -> float:
            day = float(rule.get("dailyMinutes") or 0) * 60.0
            bank = PlayBank.compute(today["workSec"], today["playSec"], config)
            parts = [bank["remaining_sec"]] if rule.get("usePlayBank") and bank["enabled"] else []
            return max(0.0, min(parts + ([day - used] if day > 0 or not parts else [])))

        today, _ = self._today_summary_with_live(now)
        old, new = good_limits(before), self._limits()
        old_keys, keys = self._limit_keys(old), self._limit_keys()
        by_key = {old_keys[id(rule)]: rule for rule in old}
        for at, rule in enumerate(new):
            key = keys[id(rule)]
            was = by_key.get(key) or (old[at] if len(old) == len(new) else None)  # without an id, as in _follow_limits()
            if was is not None and "block" not in (rule.get("mode"), was.get("mode")) and f"{key}|exceeded" in self.last_notify_at:
                used = self._rule_used_with_live(rule, now)
                if left(rule, self.config, used) > left(was, before, used):
                    self.more_time[key] = used
        self._save_timers(now)

    def _more_time_used(self, rule: Dict[str, Any], now: float) -> bool:
        """Whether a used-up limit was given more time since it last said so, and that was used too. Asked once."""
        used_then = self.more_time.pop(self.limit_keys[id(rule)], None)
        return used_then is not None and self._rule_used_with_live(rule, now) - used_then > LIMIT_JUMP_SECONDS

    def _save_timers(self, now: float) -> None:
        """Save now, not in a few seconds: what was just said must not be said twice if the daemon is killed."""
        try:
            self.coach.save(now)
        except sqlite3.OperationalError:
            self.store.conn.rollback()  # Another process is writing. The next regular save has it.

    def _keep_warnings_told(self, now: float) -> None:
        """After the warning times changed: a limit that warned a moment ago does not warn again for a time already passed."""
        steps = sorted(m * 60.0 for m in clean_warnings(self.config.get("warningsMinutes")))
        for note, sent in list(self.last_notify_at.items()):
            rule_key, warned, _ = note.rpartition("|warn-")
            passed = [step for step in steps if step >= self.least_left.get(rule_key, float("inf"))]
            if warned and passed and now - sent < CLOSE_GRACE_SECONDS:
                told = f"{rule_key}|warn-{passed[0]:g}"
                self.last_notify_at[told] = max(sent, self.last_notify_at.get(told, 0.0))

    def _phase_changed(self, now: float) -> None:
        self._flush_span(now)
        self._refresh_classification(now)
        # Hand the coach the group as it now stands, without counting time twice.
        self.coach.observe(now, self.active_group, self.is_afk)

    def _ml_enabled(self) -> bool:
        ml_cfg = self.config.get("ml")
        return bool(ml_cfg.get("enabled", True)) if isinstance(ml_cfg, dict) else True

    def _rescore_today(self, now: float) -> None:
        """Decide again about today's windows nobody labelled."""
        self._rescore(self.store.rescore_from(now))

    def _rescore(self, since: float, window: Optional[Tuple[str, str]] = None) -> None:
        if self._ml_enabled():
            self.store.rescore_uncertain(self.classifier, self.ml_model, self.config.get("ml"), since, window)

    def _teach(self, app: str, title: str, group: str, now: float) -> None:
        """Learn a label, and let it settle similar windows from today."""
        dt_now = _dt.datetime.fromtimestamp(now)
        self.ml_model.train_example(app, title, group, hour=dt_now.hour, dow=dt_now.isoweekday(), source="user")
        self._rescore_today(now)

    def _flush_span(self, now_ts: Optional[float] = None) -> None:
        now = now_ts if now_ts is not None else time.time()
        if self._running and now > self.span_start_ts:
            self.store.record_span(
                start_ts=self.span_start_ts,
                end_ts=now,
                app=self.active_app,
                title=self.active_title,
                category=self.active_category,
                group_name=self.active_group,
                is_afk=self.is_afk,
                override_group=self.active_override,
                activity=self.active_activity,
            )
        self.span_start_ts = now

    def _today_summary_with_live(self, now_ts: float) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        day_start, _ = local_day_bounds(now_ts)
        summary = self.store.query_summary(day_start, now_ts)
        # Add live in-flight span duration
        live_dur = max(0.0, now_ts - max(self.span_start_ts, day_start))
        if live_dur > 0:
            if self.is_afk:
                summary["afkSec"] += int(round(live_dur))
            else:
                key = f"{self.active_group}Sec"
                if key in summary:
                    summary[key] += int(round(live_dur))
                shown = shown_activity(self.active_activity, self.active_group)
                if shown in summary["activities"]:
                    summary["activities"][shown] += int(round(live_dur))
                summary["activeSec"] += int(round(live_dur))

        pb = PlayBank.compute(summary["workSec"], summary["playSec"], self.config)
        today_payload = {
            "workSec": summary["workSec"],
            "playSec": summary["playSec"],
            "neutralSec": summary["neutralSec"],
            "afkSec": summary["afkSec"],
            "playBankRemainingSec": int(round(pb["remaining_sec"])),
            "playBankEarnedSec": int(round(pb["earned_sec"])),
            "playBankEnabled": bool(pb["enabled"]),
            "activities": summary["activities"],
        }
        return today_payload, pb

    def _rule_used_with_live(self, rule: Dict[str, Any], now_ts: float) -> float:
        used = self.store.usage_for_rule_today(rule, now_ts)
        if not self.is_afk and rule_matches(
            rule, self.active_app, self.active_title, self.active_category, self.active_group,
            self.active_activity,
        ):
            day_start, _ = local_day_bounds(now_ts)
            used += max(0.0, now_ts - max(self.span_start_ts, day_start))
        return used

    def _may_close(self, rule: Dict[str, Any]) -> bool:
        """Whether this limit may close the window in front, or only remind.

        A window is never closed on the model's word alone: not when only the
        model's own category made the limit match, nor when the limit is on an
        activity that is the model's guess.
        """
        match_type = rule.get("matchType", "category")
        if match_type not in ("category", "group"):
            return True
        reason = self.active_reason
        if reason.get("remindOnly") or (reason.get("source") == "ml" and self.active_category.endswith(AI_CATEGORY_SUFFIX)):
            return False
        if match_type == "group" and reason.get("activityGuessed"):
            # Does it still match when only the group is known?
            return rule_matches(rule, self.active_app, self.active_title, self.active_category, self.active_group, None)
        return True

    def _watch_limits(self, now: float, pb: Dict[str, Any], used: Callable[[Dict[str, Any]], float]) -> None:
        """Follow every closing limit, whatever is in front: what it has left, and whether what the user heard still holds.

        It does not once time was given back, which is added up in
        given_back; once a label or a setting took time from the limit all at
        once; and for a window that was open before the limit covered it. The
        user has to hear of the limit again then, before it closes a window.
        Nothing else buys more time, whatever is renamed, labelled, or
        switched. The daemon moves time itself too, as when it dates an
        absence back; that only takes away what was given back.
        """
        # Changes when the Dashboard or the command line wrote to the history.
        version = self.store.conn.execute("PRAGMA data_version").fetchone()[0]
        relabelled = version != self.history_version
        moved = self.limits_moved or relabelled
        self.limits_moved, self.history_version = False, version
        self.looks += 1
        if relabelled or self.labelled or self.rules_changed:
            rules_since = self.began.get("", ("", False, 0, 0))[3]
            self.began[""] = ("", False, self.looks, self.looks if self.rules_changed else rules_since)
            self.labelled = self.rules_changed = False
        self.limit_keys = self._limit_keys()
        ended = self._ended_sessions()
        window = self._window() if self.active_app or self.active_title else ""
        dialog = self._is_dialog(window, now)
        covering, known = [], set()
        for rule in self._limits():
            key = self.limit_keys[id(rule)]
            try:
                in_force = self._is_in_force(rule, now)
                self._note_began(rule, key, in_force, now)
                matches = rule_matches(rule, *self._view())
                covers = bool(window) and matches and self._may_close(rule)
                closes = rule.get("mode") in ("timer", "block") and rule.get("action") == "close"
                if covers:
                    covering.append(key)
                if rule.get("mode") == "block":
                    if covers and in_force:
                        self._see_window(rule, key, window, ended, dialog, now)
                    continue
                if not in_force and not self._heard_lately(key, now):
                    continue
                daily = float(rule.get("dailyMinutes", 0) or 0) * 60.0
                uses_bank = bool(rule.get("usePlayBank", False)) and bool(pb["enabled"])
                parts: Dict[str, Tuple[float, bool]] = {}
                if daily > 0 or not uses_bank:
                    parts["day"] = (daily - used(rule), matches and not self.is_afk)
            except (AttributeError, TypeError, ValueError):
                continue  # Written by hand with a mistake in it.
            if uses_bank:
                parts["bank"] = (pb["earned_sec"] - pb["used_sec"], self.active_group == "play" and not self.is_afk)
            left = min(part[0] for part in parts.values())
            known.add(key)

            before = self.limit_left.get(key)
            came_back = matches and not (before is not None and before[2])
            self.limit_left[key] = (now, parts, matches)
            if before is not None and before[1].keys() == parts.keys():
                then, were, matched = before
                restored = key in self._restored
                expected = min(had - self._ran(then, now, ran, parts[name][1]) for name, (had, ran) in were.items())
                if matched and not matches:
                    self.last_in_front[key] = (now, min(had - self._ran(then, now, ran, False) for had, ran in were.values()))
                gained = max(0.0, left) - max(0.0, expected)  # A limit that is still used up was given nothing.
                if left < expected:  # What is taken again was only given if it was still there to take.
                    gained = 0.0 if restored else -min(expected - left, max(0.0, min(had for had, _ in were.values())))
                self.given_back[key] = max(0.0, self.given_back.get(key, 0.0) + gained)
                # What was used in the last seconds before a restart may not have been noted.
                jump = STATUS_REFRESH_SECONDS if restored else LIMIT_JUMP_SECONDS
                if (moved or restored) and max(0.0, expected) - max(0.0, left) > jump:
                    self._begin_again(key, now)  # A label or a setting took all this time at once.
            since, had = self.last_in_front.get(key, (now, left))
            if left > 0 and (key in self._restored or matches and now - since > REPEAT_SECONDS) or came_back and had - max(0.0, left) > LAST_CALL_SECONDS:
                # After a restart that may have lost a minute, a while, or other windows that used it up,
                # what the user heard was about other minutes than these.
                self.close_from.pop(key, None)
            if matches and not self.is_afk:
                self.last_in_front[key] = (now, left)
            self._restored.discard(key)
            if covers and closes and left < CLOSE_GRACE_SECONDS:
                self._see_window(rule, key, window, ended, dialog, now)
        for kept in (self.limit_left, self.given_back):
            for key in [k for k in kept if k not in known]:
                del kept[key]
        self.chosen = ""
        for key in [k for k in self.began if k and k not in self.limit_keys.values()]:
            del self.began[key]  # Taken out: if it is put back, it begins again.
        if window:
            opened, _ = self.known_at.get(window, (self.looks, 0))
            for known_ones, latest in ((self.known_at, (opened, self.looks)), (self.covered, (self.active_title, covering))):
                known_ones.pop(window, None)
                known_ones[window] = latest
                while len(known_ones) > 200:
                    del known_ones[next(iter(known_ones))]

    def _see_window(self, rule: Dict[str, Any], limit_key: str, window: str, ended: Dict[str, Any], dialog: bool, now: float) -> None:
        """If the window in front was open before this limit covered it, settle how long it stays open once the user is told."""
        until, settled = self.promised.get(window, {}).get(limit_key, (0.0, 0))
        block, wait = rule.get("mode") == "block", 0.0
        if dialog:
            wait = CLOSE_GRACE_SECONDS
        elif self._was_brought_in(rule, limit_key, window, ended):
            if block and window == self.chosen and not self.is_afk:
                return  # They said themselves, just now, that this is what it is.
            self._forget_notes(limit_key, "warn-", "exceeded-closing", "blocked-closing")
            if until > now + REACT_SECONDS:
                return  # That wait goes on.
            then, look = self.brought_by.get(limit_key, (0.0, 0))
            again = until > now - STANDS_SECONDS or now - then < STANDS_SECONDS and self.known_at.get(window, (0, 0))[0] > look
            wait = MOVED_SECONDS if again else CLOSE_GRACE_SECONDS
            if not again:
                self.brought_by[limit_key] = (now, self.looks)
        elif block:
            wait = self._since_before(rule, limit_key, window, until, settled, now)
        if wait:
            self.promised.setdefault(window, {})[limit_key] = (-wait, self.looks)

    def _was_brought_in(self, rule: Dict[str, Any], limit_key: str, window: str, ended: Dict[str, Any]) -> bool:
        """Whether a label, or the end of a session, brought the window in front into this limit since it was last there."""
        over = [app for app, view in ended.items() if not rule_matches(rule, self.active_app, self.active_title, *view)]
        for app in over:
            self.sessions_over.pop(app, None)
        if over:
            return True
        title, covering = self.covered.get(window, (None, []))
        if limit_key in covering or window not in self.known_at:
            return False
        known_at = abs(self.known_at[window][1])
        # Or it is just as it was, and counts as something else now.
        return self._labels_since(rule) > known_at or title == self.active_title and self.began[limit_key][2] <= known_at

    def _since_before(self, rule: Dict[str, Any], limit_key: str, window: str, until: float, settled: int, now: float) -> float:
        """Seconds to leave a window that may have been open before this block began, or 0.

        Not one that was in front, or was opened, since then: whatever it
        shows now was opened in spite of the block. If nobody knows, it gets
        the benefit of the doubt, once.
        """
        opened, known_at = self.known_at.get(window, (self.looks,) * 2 if self.hypr_sock is None else (0, 0))
        _, _, covers_since, in_force_since = self.began[limit_key]
        if known_at > 0 and known_at >= max(covers_since, in_force_since) or settled >= max(covers_since, in_force_since):
            return 0.0
        first = self._first_heard(limit_key, now)
        if not first or settled < first and 0 < abs(opened) < first:
            return CLOSE_GRACE_SECONDS
        # The user has heard, not long ago, that windows like this one are closed.
        if until > now:
            self.promised[window][limit_key] = (until, self.looks)  # That wait goes on.
            return 0.0
        return AGAIN_SECONDS if known_at < self._closes_since(limit_key) and self._may_give_a_minute(limit_key, now) else 0.0

    def _first_heard(self, limit_key: str, now: float) -> int:
        """At which look the user first heard of this limit, if not long ago and about windows like the one in front."""
        _, _, first, covers = self.heard.get(limit_key, (0.0, 0, 0, [{}]))
        return first if self._heard_lately(limit_key, now) and rule_matches(covers[0], *self._view()) else 0

    def _may_give_a_minute(self, limit_key: str, now: float) -> bool:
        return now - self.again_at.get(limit_key, 0.0) >= STANDS_SECONDS

    def _begin_again(self, limit_key: str, now: float) -> None:
        """This limit closes windows from now on. If the user was told and that wait is still on, it just goes on."""
        covers, in_force, covers_since, _ = self.began[limit_key]
        self.began[limit_key] = (covers, in_force, covers_since, self.looks)
        if limit_key in self.heard and self.close_from.get(limit_key, (0.0, 0.0))[1] > now:
            at, _, first, covered = self.heard[limit_key]
            self.heard[limit_key] = (at, self.looks, first, covered)

    def _is_dialog(self, window: str, now: float) -> bool:
        """Whether this window came up because another one of its process was asked to close and has not: "Save changes?", or "Save as" after that.

        Three get their five minutes. After that there are none until no dialog came up for half an hour, or it would be a way to stay.
        """
        asked = [
            (look, pid) for other, (at, look, pid) in self.asked_to_close.items()
            if other != window and now - at <= DIALOG_SECONDS + self._min_dwell_seconds()
        ]
        if not asked or not window or window in self.covered or self.is_afk:
            return False
        opened, process = self.known_at.get(window, (self.looks, 0))[0], self.active_pid or _query_pid(window)
        if not any(pid == process and not 0 < opened < look for look, pid in asked):
            return False
        at, count = self.dialogs.get(str(process), (0.0, 0))
        count = count + 1 if now - at < STANDS_SECONDS else 1
        self.dialogs[str(process)] = (now, count)
        if count > 3:
            return False
        self.asked_to_close[window] = (now + CLOSE_GRACE_SECONDS, self.looks, process)
        return True

    def _limits(self) -> List[Dict[str, Any]]:
        return good_limits(self.config)

    def _is_in_force(self, rule: Dict[str, Any], now: float) -> bool:
        """Whether this limit closes windows now, once it is used up."""
        return (
            self.config.get("enforcementMode", "enforce") == "enforce" and bool(rule.get("enabled", False))
            and rule.get("mode") in ("timer", "block") and rule.get("action") == "close"
            and is_in_schedule(rule.get("schedule"), _dt.datetime.fromtimestamp(now))
        )

    def _note_began(self, rule: Dict[str, Any], limit_key: str, in_force: bool, now: float) -> None:
        """Follow since when each limit covers what it covers, and is in force: by the clock, a switch, or an edit."""
        covers = f"{'block' if rule.get('mode') == 'block' else ''}:{rule.get('matchType')}:{rule.get('pattern')}"
        covered, was_in_force, covers_since, in_force_since = self.began.get(limit_key, ("", False, 0, 0))
        self.began[limit_key] = (covers, in_force, covers_since if covers == covered else self.looks, in_force_since)
        heard, now_covers = self.heard.get(limit_key), self._what_it_covers(rule)
        if heard and now_covers not in heard[3]:
            heard[3].append(now_covers)
        if in_force and (not was_in_force or covers.startswith("block:") != covered.startswith("block:")):
            self._begin_again(limit_key, now)

    def _closes_since(self, limit_key: str) -> int:
        """The look since which this limit closes windows like the one in front."""
        _, _, covers_since, in_force_since = self.began.get(limit_key, ("", False, 0, 0))
        always = all(rule_matches(covers, *self._view()) for covers in self.heard.get(limit_key, (0.0, 0, 0, []))[3])
        return in_force_since if always else max(covers_since, in_force_since)

    def _heard_lately(self, limit_key: str, now: float) -> bool:
        """Whether this limit said not long ago that it closes a window, or closed one."""
        return now - self.heard.get(limit_key, (0.0,))[0] < STANDS_SECONDS

    def _ended_sessions(self) -> Dict[str, Tuple[str, str, Optional[str]]]:
        """What the window in front may have counted as until a session ended: category, group, activity."""
        ended = {}
        app = self.active_app.strip().lower()
        if app in self.sessions_over:
            group = normalize_group(self.sessions_over[app]) or "neutral"
            ended[app] = (self._app_override_category(group), group, normalize_activity(self.sessions_over[app]))
        if FOCUS_SESSION in self.sessions_over and self.active_reason.get("unsure"):
            ended[FOCUS_SESSION] = ("Focus > Focus Session", "work", None)
        return ended

    def _labels_since(self, rule: Dict[str, Any]) -> int:
        """The last look at which the window in front may have come to count as what this limit covers."""
        if rule.get("matchType", "category") not in ("category", "group"):
            return 0
        _, _, labelled, rules_changed = self.began.get("", ("", False, 0, 0))
        app, title, category, group, _ = self._view()
        if self.active_reason.get("source") == "rule" and rule_matches(rule, app, title, category, group, None):
            return rules_changed  # The matching rules say what it is, whatever was labelled elsewhere.
        return max(labelled, rules_changed)

    def _ran(self, then: float, now: float, ran: bool, runs: bool) -> float:
        """Seconds a limit was running out since the last look. The window in front may have changed in between."""
        changed = min(self.span_start_ts, now)
        if ran and runs:
            return max(0.0, now - then)
        return changed - then if ran else now - changed if runs else 0.0

    def _watch_limits_now(self, now: float) -> None:
        """Note the time left before a command moves any of it."""
        if self._running:
            _, pb = self._today_summary_with_live(now)
            self._watch_limits(now, pb, lambda r: self._rule_used_with_live(r, now))

    def _tell_again(self, limit_key: str, now: float) -> None:
        """What the user heard about this limit is out of date, so it has to be said again. A wait that is still on goes on."""
        self._forget_notes(limit_key, "warn-", "exceeded-closing")
        if self.promised.get(self._window(), {}).get(limit_key, (0.0, 0))[0] <= now + REACT_SECONDS:
            self.close_from[limit_key] = (NOT_TOLD, 0.0)

    def _is_told(self, rule: Dict[str, Any], now: float) -> bool:
        """Whether the user knows that this limit is about to close the window in front.

        They were told today, about a limit that covered windows like it, and
        nothing was given back since. If the limit began again or a label was
        given since, that counts for as long as they remember it.
        """
        limit_key = self.limit_keys[id(rule)]
        told = self.close_from.get(limit_key, (0.0, 0.0))[0]
        if not local_day_bounds(now)[0] <= told <= now + LIMIT_JUMP_SECONDS or self.given_back.get(limit_key, 0.0) > LIMIT_JUMP_SECONDS:
            return False
        _, look, _, covers = self.heard.get(limit_key, (0.0, self.looks, 0, [self._what_it_covers(rule)]))
        changed = max(self._closes_since(limit_key), self.began.get("", ("", False, 0, 0))[2])
        return rule_matches(covers[0], *self._view()) and (look >= changed or self._heard_lately(limit_key, now))

    @staticmethod
    def _what_it_covers(rule: Dict[str, Any]) -> Dict[str, str]:
        return {"matchType": str(rule.get("matchType") or "category"), "pattern": str(rule.get("pattern") or "")}

    def _may_close_from(self, limit_key: str, now: float, wait: float) -> float:
        """The user is being told about this limit now. Returns from when it may close windows: after this wait.

        Only call this together with sending the notice. What an earlier one
        promised still holds.
        """
        told, close_from = self.close_from.get(limit_key, (0.0, 0.0))
        close_from = max(close_from if told <= now else 0.0, now + min(CLOSE_GRACE_SECONDS, wait))
        self.close_from[limit_key], self.given_back[limit_key] = (now, close_from), 0.0
        self._note_heard(limit_key, now)
        self.coach.save(now)  # so that a restart neither forgets nor repeats it
        return close_from

    def _note_heard(self, limit_key: str, now: float) -> None:
        first = self.heard[limit_key][2] if self._heard_lately(limit_key, now) else self.looks
        for rule in self._limits():
            if self.limit_keys.get(id(rule)) == limit_key:
                self.heard[limit_key] = (now, self.looks, first, [self._what_it_covers(rule)])

    def _closes_in(self, rule: Dict[str, Any], now: float) -> Optional[float]:
        """Seconds until this used-up limit may close the window in front, or None if the user has to be told first.

        Every close goes through here. No limit closes a window unless the
        user was told about that limit, for windows like this one and for time
        not given back since, and was left the time the notice promised. A
        block closes a window as it is opened, and tells the user first about
        one that was open before.
        """
        limit_key = self.limit_keys[id(rule)]
        until = self.promised.get(self._window(), {}).get(limit_key, (0.0, 0))[0]
        if until < 0.0:
            return None
        if rule.get("mode") != "block":
            if not self._is_told(rule, now):
                return None
            until = max(until, self.close_from[limit_key][1])
            if until <= now and self._is_back(limit_key) and self._may_give_a_minute(limit_key, now):
                return None
        return min(CLOSE_GRACE_SECONDS, max(0.0, until - now))

    def _is_back(self, limit_key: str) -> bool:
        """Whether this limit began to close windows again since the user last heard of it."""
        return self._closes_since(limit_key) > self.heard.get(limit_key, (0.0, self.looks))[1]

    def _time_to_save(self, rule: Dict[str, Any], now: float) -> float:
        """How long the window in front stays open after a notice that this limit closes it.

        Five minutes. What is used meanwhile counts, so it has to be earned
        back before there is time to be told about again. If the user heard of
        the limit not long ago, and it was only switched, edited, or put back
        since, it is one minute, and that once in half an hour.
        """
        limit_key = self.limit_keys[id(rule)]
        until = self.promised.get(self._window(), {}).get(limit_key, (0.0, 0))[0]
        if until < 0.0:
            return -until
        return AGAIN_SECONDS if rule.get("mode") != "block" and self._is_told(rule, now) else CLOSE_GRACE_SECONDS

    def _start_wait(self, rule: Dict[str, Any], now: float) -> float:
        """Seconds before a used-up limit closes the window in front, told with the notice now being sent."""
        limit_key, window, wait = self.limit_keys[id(rule)], self._window(), self._time_to_save(rule, now)
        if wait == AGAIN_SECONDS:
            self.again_at[limit_key] = now
        waits = self.promised.setdefault(window, {})
        wait = max([wait, *(until - now for until, _ in waits.values())])
        waits[limit_key] = (now + wait, self.looks)
        while len(self.promised) > 200:
            del self.promised[next(iter(self.promised))]
        close_from = self._may_close_from(limit_key, now, wait)
        return wait if rule.get("mode") == "block" else close_from - now

    def _first_to_close(self, matches: List[Dict[str, Any]], warnings: List[float], now: float) -> Any:
        """Of the limits about to close the window in front, the one that does it first, and in how many seconds.

        It alone speaks: "closes in 5 min" about another one would be wrong,
        and would put off what the user was promised. None if no limit closes it.
        """
        first: Any = None
        for limit in matches:
            rule = limit["matched_rule"]
            if not limit["closes"] or not (limit["draining"] or limit["should_close"]) or self.snoozed_until.get(str(rule.get("id") or ""), 0.0) > now:
                continue
            soon = self._closes_in(rule, now) if limit["should_close"] else float(limit["remaining_sec"])
            if soon is None or not limit["should_close"] and self._needs_time(rule, soon, now):
                soon = max(soon or 0.0, self._time_to_save(rule, now))
            elif not limit["should_close"] and not warnings and not self._is_told(rule, now):
                soon += CLOSE_GRACE_SECONDS  # It says so when it is used up.
            if first is None or soon < first[1]:
                first = (limit, soon)
        return first

    def _needs_time(self, rule: Dict[str, Any], left: float, now: float) -> bool:
        """Whether a warning with this much time left has to come with more time to save."""
        key = self.limit_keys[id(rule)]
        if self.promised.get(self._window(), {}).get(key, (0.0, 0))[0] < 0.0:
            return True
        return not self._is_told(rule, now) and (left < REACT_SECONDS or self.close_from.get(key, (0.0, 0.0))[0] == NOT_TOLD)

    def _notify(
        self, decision: Dict[str, Any], warnings: List[float], now: float, closes_in: float = 0.0, first_told: bool = False
    ) -> Optional[float]:
        """Say what there is to say about this limit, not more often than the settings ask for.

        Returns the seconds until its last call, if that is still to come.
        """
        rule, status, left = decision["matched_rule"], decision["status"], float(decision["remaining_sec"] or 0.0)
        limit_key, will_close = self.limit_keys[id(rule)], decision["closes"]
        steps = sorted(m * 60.0 for m in warnings)
        if status in ("ok", "warn") and not decision["draining"]:
            return None  # It is not running out.
        told = self._is_told(rule, now)
        if status == "warn" and will_close and told and left <= 2 * LIMIT_JUMP_SECONDS:
            return None  # They know, and it is too late for another warning.
        to_last_call = left - LAST_CALL_SECONDS if steps and will_close and status in ("ok", "warn") and not told else None
        if not decision["should_notify"] or 0.0 < closes_in < 2.0 and not first_told:  # that close to its time, it is on time
            return to_last_call if to_last_call and to_last_call > 0 else None
        if status == "warn":
            # One warning for each time in the settings, not one a minute. Earning
            # a little back does not start them over.
            passed = [step for step in steps if step >= left]
            reached = passed[0] if passed else steps[-1]
            buckets = [f"warn-{step:g}" for step in steps if step <= reached]
            cooldown = max(REPEAT_SECONDS, reached)
            urgency = "normal"
        else:
            buckets = [f"{status}-closing" if closes_in > 0 else status]
            cooldown = CLOSE_GRACE_SECONDS if closes_in > 0 else 60.0
            if not decision["should_close"]:
                cooldown = self.config["limitRepeatMinutes"] * 60.0
            urgency = "critical"

        last_sent = max(self.last_notify_at.get(f"{limit_key}|{bucket}", 0.0) for bucket in buckets)
        # Without a time to repeat after, a reminder comes once a day.
        due = now - last_sent >= cooldown if cooldown else last_sent < local_day_bounds(now)[0]
        if not cooldown and status == "exceeded" and self._more_time_used(rule, now):
            due = True
        last_call = to_last_call is not None and to_last_call <= 0.0
        if not (due or first_told or last_call):
            return to_last_call
        self.last_notify_at[f"{limit_key}|{buckets[-1]}"] = now
        for step in steps if status == "warn" else []:
            if step < left <= step + 10.0:  # The next one would come right after it.
                self.last_notify_at[f"{limit_key}|warn-{step:g}"] = now
        if status == "warn" and will_close:
            if self._needs_time(rule, left, now):
                closes_in = max(left, self._start_wait(rule, now))
                self.last_notify_at[f"{limit_key}|exceeded-closing"] = now
            else:
                self._may_close_from(limit_key, now, left)
        rule_name = str(rule.get("name") or rule.get("id") or "Limit")
        text = decision["reason"] or f"{rule_name} limit triggered"
        if closes_in > 0:
            soon = f"{closes_in:.0f} seconds" if closes_in < 55.0 else f"{max(1, round(closes_in / 60))} min"
            state = {"blocked": "blocked now", "warn": "nearly used up"}.get(status, "used up")
            text = f"{rule_name} is {state}. This window closes in {soon}, so save your work."
        _send_notification(f"FocusGuard: {rule_name}", text, urgency=urgency)
        _play_sound("warn" if status == "warn" else "limit", self.config.get("coach"))
        self._save_timers(now)
        return None

    def _evaluate_limits(self, now_ts: Optional[float] = None) -> Optional[float]:
        """Evaluate active window against limits, enforce if needed, return next_wakeup_sec."""
        now = now_ts if now_ts is not None else time.time()
        if not self._running:
            return None
        self._sync_expired_app_overrides(now)
        app_ovr_wakeup = self._next_app_override_wakeup(now)

        if self.hypr_sock is not None and not self.active_address and now - self._awaits_address < 2.0:
            return 2.0  # Which window this is comes with the next line from the desktop.
        if self.is_afk or (not self.active_app and not self.active_title):
            self._watch_limits_now(now)
            self.last_alert = {"level": "none", "ruleId": "", "ruleName": "", "remainingSec": 0}
            return app_ovr_wakeup

        _, pb = self._today_summary_with_live(now)
        now_dt = _dt.datetime.fromtimestamp(now)
        warnings = clean_warnings(self.config.get("warningsMinutes"))
        known_used: Dict[int, float] = {}

        def used(rule: Dict[str, Any]) -> float:
            if id(rule) not in known_used:
                known_used[id(rule)] = self._rule_used_with_live(rule, now)
            return known_used[id(rule)]

        self._watch_limits(now, pb, used)
        decision = LimitEvaluator.evaluate(
            rules=good_limits(self.config),
            app=self.active_app,
            title=self.active_title,
            category=self.active_category,
            group_name=self.active_group,
            activity=self.active_activity,
            now_dt=now_dt,
            rule_used_sec=used,
            play_bank_remaining_sec=pb["remaining_sec"],
            enforcement_mode=str(self.config.get("enforcementMode", "enforce")),
            snoozed_until_map=self.snoozed_until,
            warnings_minutes=warnings,
            play_bank_enabled=bool(pb["enabled"]),
            may_close=self._may_close,
        )

        next_wakeup, matches = decision["next_wakeup_sec"], decision["matches"]
        window, closes_in, first_told = self._window(), 0.0, False
        first = self._first_to_close(matches, warnings, now) if decision["should_close"] or decision["closes"] and decision["status"] == "warn" else None
        if first is not None:
            decision, closes_in = first
        if not decision["should_close"]:
            self.on_it = None
        elif not self._is_on_it(decision["matched_rule"], now) and (closes_in <= 0.0 or self._closes_in(decision["matched_rule"], now) is None):
            # Neither closed nor announced: in a moment it is clear what the window shows.
            limit = decision["matched_rule"]
            self.last_alert = {"level": "warn", "ruleId": str(limit.get("id") or ""), "ruleName": str(limit.get("name") or ""), "remainingSec": 0}
            return min(wait for wait in (max(0.5, self._min_dwell_seconds()), next_wakeup or None, app_ovr_wakeup) if wait is not None)
        if decision["should_close"]:
            if self._closes_in(decision["matched_rule"], now) is None:
                closes_in, first_told = self._start_wait(decision["matched_rule"], now), True
            else:  # "This window closes in 5 min" holds for every limit.
                promised = max([until for until, _ in self.promised.get(window, {}).values()], default=0.0)
                closes_in = max(closes_in, min(CLOSE_GRACE_SECONDS, promised - now))
            if closes_in < 0.5:
                closes_in = 0.0  # Only rounding.
            else:
                next_wakeup = min(closes_in, next_wakeup or closes_in)
        else:
            closes_in = 0.0

        if decision["should_close"] and closes_in <= 0.0 and now < self._somebody_by:
            return min(wait for wait in (self._somebody_by - now, next_wakeup, app_ovr_wakeup) if wait is not None)

        matched = decision["matched_rule"]
        rule_id = str(matched.get("id") or "") if matched else ""
        rule_name = str(matched.get("name") or "") if matched else ""
        status = decision["status"]

        for limit in matches:
            rule, left = limit["matched_rule"], float(limit["remaining_sec"] or 0.0)
            if limit["status"] == "blocked" or self.snoozed_until.get(str(rule.get("id") or ""), 0.0) > now:
                continue
            key = self.limit_keys[id(rule)]
            if left > self.least_left.get(key, left) + REARM_SECONDS:
                self._forget_notes(key, "warn-")
                self.least_left[key] = left
            self.least_left[key] = min(left, self.least_left.get(key, left))

        if matched:
            last_call = self._notify(decision, warnings, now, closes_in, first_told)
            if last_call is not None:
                next_wakeup = min(last_call, next_wakeup or last_call)
            if decision["closes"] and not decision["should_close"]:
                # A limit that only reminds, and is used up, is not silent meanwhile.
                for limit in [m for m in matches if m["status"] in ("exceeded", "blocked") and not m["closes"]][:1]:
                    self._notify(limit, warnings, now)

        if status == "warn" or closes_in > 0:
            level = "warn"
        elif status in ("exceeded", "blocked"):
            level = "blocked"
        else:
            level = "none"
        until_closed = float(closes_in or decision["remaining_sec"] or 0.0)
        if status == "warn" and decision["closes"]:  # a warning that came late left more time than the limit has
            until_closed = max(until_closed, self.promised.get(window, {}).get(self.limit_keys[id(matched)], (0.0, 0))[0] - now)
        self.last_alert = {
            "level": level,
            "ruleId": rule_id,
            "ruleName": rule_name,
            "remainingSec": int(round(until_closed)),
        }

        if decision["should_close"] and closes_in <= 0:
            last_closed = self.last_close_at.get(window, 0.0)
            if now - last_closed >= AGAIN_SECONDS - 1.0:  # If it stays, it is asked again, and does not come up every few seconds.
                if not self.active_address:
                    # Only if what is in front is what the limit is about. A process may have other windows.
                    app, title, address, pid = _query_active_window()
                    if (app, self._redact(app, title, address)) == (self.active_app, self.active_title):
                        self.active_address, self.active_pid = _bare_address(address), pid
                pid = self.active_pid or _query_pid(self.active_address)
                if self.active_address and _close_window(self.active_address, self.active_pid):
                    key = self.limit_keys[id(matched)]
                    if pid:
                        self.asked_to_close[window] = (now, self.looks, pid)
                    self.last_close_at[window] = now
                    self._note_heard(key, now)
                    if key in self.close_from:
                        self.close_from[key] = (self.close_from[key][0], 0.0)  # That wait is over.
                    self.promised.get(window, {}).pop(key, None)  # The others' stay, in case it does not close.
                    # Opened again on time earned since, it warns before it closes again.
                    self._forget_notes(key, "warn-")
                    self.coach.save(now)

        if app_ovr_wakeup is not None:
            next_wakeup = app_ovr_wakeup if next_wakeup is None else min(next_wakeup, app_ovr_wakeup)
        return next_wakeup

    def _next_status_wakeup(self, now_ts: float) -> Optional[float]:
        """Seconds until the bar's minutes go stale, or None while they cannot change."""
        if not self._running:
            return None
        if self.coach.phase == "break":
            pass  # the break runs on while the user is away
        elif self.is_afk or (self.active_group not in ("work", "play") and self.coach.phase == "idle"):
            return None
        wait = self.last_status_ts + STATUS_REFRESH_SECONDS - now_ts
        return min(STATUS_REFRESH_SECONDS, max(0.0, wait))

    def _emit_status(self, now_ts: Optional[float] = None) -> None:
        now = now_ts if now_ts is not None else time.time()
        self.last_status_ts = now
        if not self._running:
            self.span_start_ts = now
        today_payload, _ = self._today_summary_with_live(now)
        known = labels()
        app_ovr = self._active_app_override(self.active_app, now)
        if app_ovr is not None:
            ovr_group, exp_ts = app_ovr
            rem_sec = max(0, int(round(exp_ts - now))) if exp_ts > 0.0 else 0
            app_override_payload = {"group": normalize_group(ovr_group), "remainingSec": rem_sec}
        else:
            app_override_payload = {"group": None, "remainingSec": 0}
        _emit(
            {
                "event": "status",
                "active": {
                    "app": self.active_app,
                    "title": self.active_title,
                    "category": self.active_category,
                    "group": self.active_group,
                    "override": self.active_group
                    if self.active_reason.get("source") == "taught"
                    else self.active_override,
                    "appOverride": app_override_payload,
                    "activity": shown_activity(self.active_activity, self.active_group),
                    "activityUnsure": bool(self.active_reason.get("activityUnsure")),
                    "chosen": self.active_reason.get("source") in ("taught", "override"),
                    "source": str(self.active_reason.get("source") or "default"),
                    "confidence": float(self.active_reason.get("confidence") or 0.0),
                    "guess": self.active_reason.get("mlGroup"),
                    "because": list(self.active_reason.get("because") or []),
                    "unsure": bool(self.active_reason.get("unsure")),
                },
                "today": today_payload,
                # No label means the popup's own word for a built-in one.
                "activities": [{"id": a, "group": known.group[a], "label": known.custom.get(a)} for a in known.visible],
                "enforcementMode": str(self.config.get("enforcementMode", "enforce")),
                "afk": self.is_afk,
                "presence": self.last_presence[0],
                "presenceReason": self.last_presence[1],
                "alert": self.last_alert,
                "coach": self.coach.status(now),
                "enabled": self._running,
                "barIcon": bar_icon(self.config),
                "afkTimeoutSeconds": int(self.config["afkTimeoutSeconds"]),
                "configPath": str(self.config_path),
            }
        )

    def _emit_snapshot(self, range_name: str = "today") -> None:
        now = time.time()
        self._flush_span(now)
        if range_name == "7d":
            range_name = "week"
        if range_name not in ("today", "week"):
            range_name = "today"
        start_ts, end_ts = range_bounds(range_name, now)
        summary = self.store.query_summary(start_ts, end_ts)
        today_payload, pb = self._today_summary_with_live(now)
        summary_out = {
            "workSec": summary["workSec"],
            "playSec": summary["playSec"],
            "neutralSec": summary["neutralSec"],
            "afkSec": summary["afkSec"],
            "playBankRemainingSec": today_payload["playBankRemainingSec"],
            "playBankEarnedSec": today_payload["playBankEarnedSec"],
            "playBankEnabled": today_payload["playBankEnabled"],
        }

        limits_out = []
        for rule in good_limits(self.config):
            rid = str(rule.get("id") or "")
            used = self.store.usage_for_rule_today(rule, now)
            mode = str(rule.get("mode") or "remind")
            daily_min = int(float(rule.get("dailyMinutes", 0) or 0)) if mode != "block" else 0
            use_pb = bool(rule.get("usePlayBank", False))
            if mode == "block":
                rem: Optional[int] = None
            else:
                daily_sec = daily_min * 60.0
                if use_pb and pb["enabled"]:
                    rem_f = min(max(0.0, daily_sec - used), pb["remaining_sec"]) if daily_sec > 0 else pb["remaining_sec"]
                else:
                    rem_f = max(0.0, daily_sec - used)
                rem = int(round(rem_f))
            limits_out.append(
                {
                    "id": rid,
                    "name": str(rule.get("name") or rid),
                    "enabled": bool(rule.get("enabled", False)),
                    "matchType": str(rule.get("matchType") or "category"),
                    "pattern": str(rule.get("pattern") or ""),
                    "mode": mode,
                    "dailyMinutes": daily_min,
                    "usePlayBank": use_pb,
                    "action": str(rule.get("action") or "notify"),
                    "usedSec": int(round(used)),
                    "remainingSec": rem,
                    "snoozed": self.snoozed_until.get(rid, 0.0) > now,
                }
            )

        _emit(
            {
                "event": "snapshot",
                "range": range_name,
                "summary": summary_out,
                "categories": self.store.query_categories(start_ts, end_ts),
                "topApps": self.store.query_top_apps(start_ts, end_ts, limit=12),
                "topTitles": self.store.query_top_titles(start_ts, end_ts, limit=12),
                "hourly": self.store.query_hourly(start_ts, end_ts),
                "limits": limits_out,
                "configPath": str(self.config_path),
            }
        )

    def _connect_hyprland(self) -> None:
        self._disconnect_hyprland()
        sock_path = _hypr_socket2_path()
        if sock_path is None or not sock_path.exists():
            self.next_reconnect_ts = time.time() + self.reconnect_delay
            self.reconnect_delay = min(30.0, self.reconnect_delay * 2.0)
            return
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.connect(str(sock_path))
            sock.setblocking(False)
            self.hypr_sock = sock
            self.hypr_buf = b""
            self.selector.register(sock, selectors.EVENT_READ, data="hypr")
            self.reconnect_delay = 1.0
            self.next_reconnect_ts = 0.0
            self._note_open_windows(_query_open_windows())
        except OSError:
            self.next_reconnect_ts = time.time() + self.reconnect_delay
            self.reconnect_delay = min(30.0, self.reconnect_delay * 2.0)

    def _disconnect_hyprland(self) -> None:
        if self.hypr_sock is not None:
            try:
                self.selector.unregister(self.hypr_sock)
            except (KeyError, ValueError):
                pass
            try:
                self.hypr_sock.close()
            except OSError:
                pass
            self.hypr_sock = None

    def _min_dwell_seconds(self) -> float:
        try:
            return max(0.0, float(self.config.get("minDwellSeconds", 3.0)))
        except (TypeError, ValueError):
            return 3.0

    def _note_window(self, app: str, title: str, address: Optional[str]) -> bool:
        """Remember whether this window opened as a private one, and return it."""
        addr = _bare_address(address)
        if opens_private_window(app, title):
            if addr:
                self.private_windows[addr] = True
            return True
        if not addr:
            return False
        if addr not in self.private_windows:
            initial = _query_initial_title(addr)
            if initial is None:
                return False  # Not known yet; ask again on the next event.
            # Judged by the title alone: right after a switch the app can still
            # be the previous window's.
            self.private_windows[addr] = opens_private_window("browser", initial)
        return self.private_windows[addr]

    def _redact(self, app: str, title: str, address: Optional[str]) -> str:
        if self._note_window(app, title, address):
            title_to_check = PRIVATE_WINDOW_TITLE
        else:
            title_to_check = title
        redacted, was_redacted = redact_title_if_private(app, title_to_check, self.config)
        return redacted if was_redacted else title[:MAX_TITLE]

    def _redact_current(self) -> None:
        """Apply a changed privacy setting to the windows already being tracked."""
        self.active_title = self._redact(self.active_app, self.active_title, self.active_address)
        # A pending window gets its own address, and this check, from activewindowv2.
        if self.pending_window is not None and self.pending_window.get("addressKnown"):
            self.pending_window["title"] = self._redact(
                str(self.pending_window["app"]),
                str(self.pending_window["title"]),
                self.pending_window.get("address"),
            )

    def _schedule_window_switch(
        self,
        app: str,
        title: str,
        addr: Optional[str],
        pid: Optional[int],
        now: float,
    ) -> bool:
        title, _ = redact_title_if_private(app, title, self.config)
        if (app, title) != self.last_title:
            self.last_title, self.title_at = (app, title), now
        if app == self.active_app and title == self.active_title:
            self.pending_window = None
            return False

        min_dwell = self._min_dwell_seconds()
        if min_dwell <= 0.0:
            self.pending_window, self.settled = None, True
            self._flush_span(now)
            self.active_app = app
            self.active_title = title
            self.active_address = addr if addr is not None else ""
            self.active_pid = pid
            self._refresh_classification(now)
            return True

        previous = self.pending_window
        same_window = previous is not None and addr is not None and previous.get("address") == addr
        self.pending_window = {
            "firstSeenAt": now,
            "pages": {},  # Each page since then: when it first came, and its title.
            "app": app,
            "title": title,
            "address": addr if addr is not None else self._latest_address,
            "pid": pid,
            "seenAt": now,
            "addressKnown": bool(same_window and previous.get("addressKnown")),
            "before": None,
        }
        if addr is not None:
            self._join_stay(previous)
        else:  # Hyprland says "activewindow" for a new title in the same window too. Which one it is comes next.
            self.pending_window["before"] = previous and {**previous, "before": None}
        return False

    def _join_stay(self, before: Optional[Dict[str, Any]]) -> None:
        """Count the time in the window that is to become active from when the user came to it, whatever its title did since."""
        pending = self.pending_window
        assert pending is not None
        pending["before"] = None
        addr, page = pending["address"], self.ml_model.window_key(str(pending["app"]), str(pending["title"]))
        if addr and addr == self.active_address and page == self.ml_model.window_key(self.active_app, self.active_title):
            return  # Only a counter or a spinner changed: nobody has left that page.
        if before is not None and addr is not None and before.get("address") == addr:
            pending["firstSeenAt"], pending["pages"] = before["firstSeenAt"], before["pages"]
        pending["pages"].setdefault(page, (pending["seenAt"], pending["title"]))
        if len(pending["pages"]) > MAX_PAGES_PASSED:
            del pending["pages"][next(iter(pending["pages"]))]

    def _commit_pending_window(self, now_ts: Optional[float] = None) -> bool:
        if self.pending_window is None:
            return False
        now = now_ts if now_ts is not None else time.time()
        min_dwell = self._min_dwell_seconds()
        seen_at = float(self.pending_window["seenAt"])
        if now - seen_at < min_dwell:
            # A title that never settles (a spinner, or a chat that flashes) must not keep
            # a window or a page the user has clearly left counting.
            first_seen = float(self.pending_window.get("firstSeenAt", seen_at))
            if now - first_seen < min_dwell * UNSETTLED_DWELLS or not self._is_page_in_use(now - min_dwell, now):
                return False
            seen_at = first_seen
            self.settled = False
        else:
            self.settled = True

        pending = self.pending_window
        self.pending_window = None
        seen_at = max(seen_at, self.span_start_ts)  # that time may be stored already
        self._flush_span(seen_at)
        self.active_app = str(pending["app"])
        self.active_title = str(pending["title"])
        if pending.get("address") is not None:
            self.active_address = str(pending["address"])
        self.active_pid = pending.get("pid")
        self.span_start_ts = seen_at
        self._refresh_classification(now)
        return True

    @contextlib.contextmanager
    def _as_if(self, title: str, now: float, pending: Optional[Dict[str, Any]] = None) -> Iterator[None]:
        """In here the window that counts, or the pending one, counts with this title."""
        self._sync_expired_app_overrides(now)  # Deciding forgets those that ran out, and what is put back below must not be one.
        names = ("active_title", "active_category", "active_group", "active_activity", "active_override", "active_reason",
                 "active_app", "active_address", "active_pid")
        before = {name: getattr(self, name) for name in names}
        try:
            self.active_title = title
            if pending is not None:
                self.active_app, self.active_address, self.active_pid = str(pending["app"]), str(pending["address"] or ""), pending["pid"]
            self._refresh_classification(now)
            yield
        finally:
            for name, value in before.items():
                setattr(self, name, value)

    def _counts_as(self, title: str, now: float, pending: Dict[str, Any]) -> Tuple[str, str, Optional[str]]:
        """Category, group, and activity the pending window would have with this title."""
        with self._as_if(title, now, pending):
            return self.active_category, self.active_group, self.active_activity

    def _is_page_in_use(self, since: float, now: float) -> bool:
        """Whether a title that does not settle is where the user is now, and not a tab they only pass.

        It is if the same page was there before that time too, or if all since then count as the same.
        This is only about counting: see _is_on_it() for closing.
        """
        pending = self.pending_window
        assert pending is not None
        app, title, pages = str(pending["app"]), str(pending["title"]), pending["pages"]
        first = pages.get(self.ml_model.window_key(app, title))
        if first is not None and first[0] <= since:
            return True
        counts = self._counts_as(title, now, pending)
        for at, seen in reversed(pages.values()):
            if self._counts_as(seen, now, pending) != counts:
                return False
            if at <= since:
                break
        return True

    def _is_on_it(self, rule: Dict[str, Any], now: float) -> bool:
        """Whether this limit is about what the window shows at this moment, and has been for long enough to close it.

        The title in front may not count yet. One that counts without having settled may be a tab
        on the way to another, so then the limit has to be about all titles for a while.
        """
        dwell, pending, on_it = self._min_dwell_seconds(), self.pending_window, True
        if pending is not None:
            if self.active_address and (pending["app"], pending["address"]) == (self.active_app, self.active_address):
                app, title = self.active_app, str(pending["title"])
                # Else only a counter or a spinner changed.
                if self.ml_model.window_key(app, title) != self.ml_model.window_key(app, self.active_title):
                    with self._as_if(title, now):
                        on_it = self._may_close(rule) and rule_matches(
                            rule, app, title, self.active_category, self.active_group, self.active_activity
                        )
            else:  # The user has gone to another window. What this one showed last may be a tab they only passed.
                on_it = self.settled
        if not on_it:
            self.on_it = None
            return False
        here = (self.limit_keys[id(rule)], self._window())
        if self.on_it is None or self.on_it[0] != here:
            self.on_it = (here, now)
        if now - self.title_at >= dwell:
            self.settled = True
        return self.settled or now - self.on_it[1] >= dwell * UNSETTLED_DWELLS

    def _handle_hypr_line(self, line: str, now_ts: Optional[float] = None) -> bool:
        """Process one Hyprland socket2 event line. Returns True if active state changed."""
        if ">>" not in line:
            return False
        event, payload = line.split(">>", 1)
        now = now_ts if now_ts is not None else time.time()

        if event == "activewindow":
            self._awaits_address = now
            if payload.strip() in ("", ",") or self.presence.locked:
                # Locking takes the focus from every window, unlocking gives it back.
                self.presence.lock_may_have_changed(now)
            if "," in payload:
                app, title = payload.split(",", 1)
            else:
                app, title = payload, ""
            self._opened_private = opens_private_window(app, title)
            title, _ = redact_title_if_private(app, title, self.config)
            # Which window this is arrives next, in activewindowv2; hold the
            # update until then so a private title is never sent out.
            changed = self._schedule_window_switch(app, title, None, None, now)
            return changed and self._min_dwell_seconds() > 0.0
        elif event == "activewindowv2":
            addr = payload.strip()
            self._latest_address, self._awaits_address = addr, 0.0
            if self._opened_private and addr:
                self.private_windows[_bare_address(addr)] = True
            self._opened_private = False
            # The plain activewindow event carries no address, so this is the
            # first point where the title can be tied to its window.
            if self.pending_window is not None:
                self.pending_window["addressKnown"] = True
                pending_app = str(self.pending_window["app"])
                title = self._redact(pending_app, str(self.pending_window["title"]), addr)
                if title == PRIVATE_WINDOW_TITLE:
                    self.pending_window.update(title=title, address=addr)
                    if pending_app == self.active_app and title == self.active_title:
                        self.pending_window = None
            elif self._min_dwell_seconds() <= 0.0:
                title = self._redact(self.active_app, self.active_title, addr)
                if title != self.active_title:
                    self.active_title = title
                    self.active_address = addr
                    self.active_pid = None
                    self._refresh_classification(now)
                    return True
            if self._min_dwell_seconds() <= 0.0:
                if addr != self.active_address or not addr:
                    self.active_address = addr
                    self.active_pid = None
                    self._refresh_classification(now)
                    return True
            elif self.pending_window is None and addr != self.active_address:
                # Another window of the same app with the same title.
                title = self._redact(self.active_app, self.active_title, addr)
                if title != self.active_title:
                    return self._schedule_window_switch(self.active_app, title, addr, None, now)
                self.active_address = addr
                self.active_pid = None
            elif self.pending_window is not None:
                if addr != self.pending_window.get("address"):
                    self.pending_window["address"] = addr
                    self.pending_window["pid"] = None
                if self.pending_window["before"] is not None or not self.pending_window["pages"]:
                    self._join_stay(self.pending_window["before"])
        elif event == "windowtitlev2":
            if "," in payload:
                addr, title = payload.split(",", 1)
                addr = addr.strip()
                if self.pending_window is not None and addr == self.pending_window.get("address"):
                    pending_app = str(self.pending_window["app"])
                    title = self._redact(pending_app, title, addr)
                    return self._schedule_window_switch(
                        pending_app,
                        title,
                        addr,
                        self.pending_window.get("pid"),
                        now,
                    )
                if addr == self.active_address:
                    title = self._redact(self.active_app, title, addr)
                    if self.pending_window is not None and self.pending_window.get("addressKnown"):
                        return False  # Already left this window; its title no longer matters.
                    if title != self.active_title:
                        return self._schedule_window_switch(
                            self.active_app,
                            title,
                            self.active_address,
                            self.active_pid,
                            now,
                        )
        elif event == "openwindow":
            self.known_at.setdefault(_bare_address(payload.split(",", 1)[0]), (self.looks, self.looks))
        elif event == "closewindow":
            addr = payload.strip()
            self.overrides_by_key.pop(f"addr:{addr}", None)
            self.private_windows.pop(_bare_address(addr), None)
            self.window_labels.pop(f"addr:{addr}", None)
            up_to, _, process = self.asked_to_close.get(addr, (0.0, 0, 0))
            for windows in (self.known_at, self.covered, self.promised, self.asked_to_close, self.last_close_at):
                windows.pop(addr, None)
            if up_to > now:  # A dialog was answered, and the next one may come of that.
                self.asked_to_close.update({
                    window: (max(at, now), look, pid) for window, (at, look, pid) in self.asked_to_close.items() if pid == process
                })
            if self.pending_window is not None and self.pending_window.get("address") == addr:
                if self._awaits_address:
                    self.pending_window["address"] = None  # It was only assumed to be this one.
                else:
                    self.pending_window = None
            if addr == self.active_address:
                self._flush_span(now)
                if self._awaits_address and self.pending_window is None:
                    # Another window with the same app and title came to the front.
                    self.pending_window = {
                        "firstSeenAt": now, "seenAt": now, "app": self.active_app, "title": self.active_title,
                        "address": None, "pid": None, "addressKnown": False, "pages": {}, "before": None,
                    }
                # The next window is already in front, but not counted as in use
                # yet: a limit must not take it for the one that is gone.
                self._no_window()
                return True
        return False

    def _read_hyprland(self) -> bool:
        if self.hypr_sock is None:
            return False
        changed = False
        try:
            chunk = self.hypr_sock.recv(8192)
        except BlockingIOError:
            return False
        except OSError:
            chunk = b""

        if not chunk:
            self._disconnect_hyprland()
            self.next_reconnect_ts = time.time() + self.reconnect_delay
            self.reconnect_delay = min(30.0, self.reconnect_delay * 2.0)
            return False

        self.hypr_buf += chunk
        while b"\n" in self.hypr_buf:
            raw_line, self.hypr_buf = self.hypr_buf.split(b"\n", 1)
            line = raw_line.decode("utf-8", errors="replace").rstrip("\r")
            if self._handle_hypr_line(line):
                changed = True
        return changed

    # Commands that may save the config.
    _SAVING = frozenset({"session", "set_enforcement", "toggle_rule", "set_rule_mode", "add_rule", "delete_rule", "power"})
    # Commands that may move time into a limit, or change the limit.
    _MOVES_TIME = _SAVING | {"override", "set_override", "app_override", "reload"}

    def _handle_command(self, msg: Dict[str, Any]) -> None:
        cmd = str(msg.get("cmd") or "").strip()
        if cmd in self._MOVES_TIME:
            if cmd != "reload":  # there the Dashboard has already moved it
                self._watch_limits_now(time.time())
            self.limits_moved = True
            self.labelled = self.labelled or cmd in ("override", "set_override", "app_override")
        if cmd not in self._SAVING:
            self._run_command(msg)
            return
        with config_lock(self.config_path):
            # Start from what is saved now, so an edit the Dashboard just made
            # survives. A file that cannot be read keeps the settings in use.
            if self._config_readable():
                self._load_config()
            elif self.config_broken and cmd not in ("session", "power"):
                _emit({"event": "error", "message": "config.json has a mistake in it. Until it is corrected, limits only remind."})
                return
            self._run_command(msg)

    def _save_config(self) -> None:
        if not self.config_broken:  # else it would replace the user's settings with the defaults
            save_config(self.config, self.config_path)

    def _load_config(self) -> None:
        """Take over what the Dashboard saved. New rules count like labels: closing limits warn again.

        Not after every change to the limits themselves: _watch_limits() sees
        which one covers other windows, or has less time left than before.
        """
        before = self.config
        self.config, self.config_broken = ensure_config(self.config_path), False
        changed = {k for k in ("categories", "studyKeywords", "limits", "playBank", "ml", "activities") if before.get(k) != self.config.get(k)}
        if changed:
            self._follow_limits(before.get("limits"))
            if self._running and changed & {"limits", "playBank"}:
                self._note_more_time(before, time.time())
            by_label = self._warn_again_after_labels(before.get("activities"), time.time())
            if by_label or changed & {"categories", "studyKeywords", "ml"}:
                self.history_version, self.rules_changed = -1, True
            self._keep_timers()
        if before.get("warningsMinutes") != self.config.get("warningsMinutes"):
            self._keep_warnings_told(time.time())

    def _config_readable(self) -> bool:
        try:
            return isinstance(json.loads(self.config_path.read_text(encoding="utf-8")), dict)
        except (OSError, ValueError):
            return False

    def _run_command(self, msg: Dict[str, Any]) -> None:
        cmd = str(msg.get("cmd") or "").strip()
        now = time.time()

        if cmd == "ping":
            self._evaluate_limits(now)
            self._emit_status(now)
            return

        if cmd in ("input", "afk"):
            if cmd == "input":  # the keyboard and mouse went quiet, or are used again
                last = msg.get("lastInput")
                known = isinstance(last, (int, float)) and not isinstance(last, bool)
                self.presence.input_changed(now, bool(msg.get("idle")), float(last) if known else None)
            else:
                self.presence.force(now, bool(msg.get("afk")))
            if not self.presence.idle:
                self._somebody_by = 0.0
            self._check_presence(now)
            self._evaluate_limits(now)
            self._emit_status(now)
            return

        if cmd == "power":
            on = bool(msg.get("on"))
            if on != self._running:
                self._coach_tick(now)
                self._flush_span(now)
                self.config["enabled"] = on
                self._save_config()
                self._apply_switch(now)
            self._evaluate_limits(now)
            self._emit_status(now)
            return

        if not self._running and cmd in ("session", "override", "set_override", "app_override", "snooze"):
            _emit({"event": "error", "message": "FocusGuard is switched off"})
            return

        if cmd == "session":
            settings = dict(self.config.get("coach") or {})
            for key, name in (("focus", "focusMinutes"), ("break", "breakMinutes")):
                value = msg.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                    settings[name] = value
            settings = clean_settings(settings)
            if settings != self.config.get("coach"):
                self.config["coach"] = settings
                self._save_config()
            self.coach.settings = settings
            self._coach_tick(now)
            name, _, wanted = str(msg.get("action") or "").partition(":")
            session_id = int(wanted) if wanted.isdigit() else None
            if name in ("stop", "skip", "extend"):
                getattr(self.coach, name)(now, session_id)
            elif name in ("start", "dismiss"):
                getattr(self.coach, name)(now)
            self._phase_changed(now)
            self._evaluate_limits(now)
            self._emit_status(now)
            return

        if cmd == "snapshot":
            self._emit_snapshot(str(msg.get("range") or "today"))
            return

        if cmd == "set_enforcement":
            mode = str(msg.get("mode") or "")
            if mode not in VALID_ENFORCEMENT_MODES:
                _emit({"event": "error", "message": f"Invalid enforcement mode: {mode}"})
                return
            self.config["enforcementMode"] = mode
            self._save_config()
            self._evaluate_limits(now)
            self._emit_status(now)
            return

        if cmd in ("override", "set_override"):
            # A group (focus, chill, neutral) or, more exactly, an activity.
            group = read_label(msg.get("group"))
            if group is None and str(msg.get("group") or "auto").strip().lower() != "auto":
                _emit({"event": "error", "message": f"Unknown label: {msg['group']}"})  # Not "auto", which forgets.
                return
            self._flush_span(now)
            key = self._window_key()
            can_learn = bool(self.active_title) and self.active_title != PRIVATE_WINDOW_TITLE and self._ml_enabled()
            self.overrides_by_key.pop(key, None)
            if group is None:
                current = (self.active_app, self.active_title)
                undone = [w for w in {*self.window_labels.pop(key, []), current} if w[1] != PRIVATE_WINDOW_TITLE]
                undone = [w for w in undone if self.ml_model.forget(*w)]
                for window in undone:
                    self.session_choices.discard(self.ml_model.window_key(*window))
                    self._rescore(0.0, window)
                if undone:
                    self._rescore_today(now)
            else:
                self.chosen = self._window()
                # In a browser the choice is about this page, which the model
                # remembers. Elsewhere it also holds for the whole window.
                if not (can_learn and shows_pages(self.active_app)):
                    self.overrides_by_key[key] = group
                    if can_learn:
                        self.window_labels.setdefault(key, []).append((self.active_app, self.active_title))
                if can_learn:
                    self.session_choices.add(self.ml_model.window_key(self.active_app, self.active_title))
                    self._teach(self.active_app, self.active_title, group, now)
            self._refresh_classification(now)
            self._evaluate_limits(now)
            self._emit_status(now)
            return

        if cmd == "app_override":
            app_name = str(msg.get("app") or self.active_app or "").strip()
            if not app_name:
                _emit({"event": "error", "message": "app_override requires an app name"})
                return
            app_key = app_name.lower()
            raw_group = str(msg.get("group") or "auto").strip().lower()
            minutes_raw = msg.get("minutes", 60)
            try:
                minutes = float(60 if minutes_raw is None else minutes_raw)
            except (TypeError, ValueError):
                _emit({"event": "error", "message": f"Invalid minutes: {minutes_raw}"})
                return

            if self.active_app.strip().lower() == app_key:
                self._flush_span(now)

            before = self.app_overrides.get(app_key)
            if raw_group == "auto" or minutes < 0:
                self.app_overrides.pop(app_key, None)
            else:
                norm_group = read_label(raw_group)
                if norm_group is None:
                    _emit({"event": "error", "message": f"Invalid app_override group: {raw_group}"})
                    return
                expires_at = (now + minutes * 60.0) if minutes > 0 else 0.0
                self.app_overrides[app_key] = (norm_group, expires_at)
                if self.active_app.strip().lower() == app_key:
                    self.chosen = self._window()
                    # A choice made earlier for this window gives way to the session.
                    self.overrides_by_key.pop(self._window_key(), None)
                    self.session_choices.clear()

            if before is not None and self.app_overrides.get(app_key, ("",))[0] != before[0]:
                self.sessions_over[app_key] = before[0]
            if self.active_app.strip().lower() == app_key:
                self._refresh_classification(now)
            self.coach.save(now)
            self._evaluate_limits(now)
            self._emit_status(now)
            return

        if cmd == "snooze":
            rule_id = str(msg.get("ruleId") or self.last_alert.get("ruleId") or "")
            minutes = float(msg.get("minutes") or self.config.get("snoozeMinutes", 5))
            if not rule_id:
                _emit({"event": "error", "message": "No ruleId to snooze"})
                return
            self.snoozed_until[rule_id] = now + max(1.0, minutes * 60.0)
            self.coach.save(now)
            self._evaluate_limits(now)
            self._emit_status(now)
            return

        if cmd == "toggle_rule":
            rule_id = str(msg.get("ruleId") or "")
            for rule in objects_in(self.config.get("limits")):
                if str(rule.get("id")) == rule_id:
                    if "enabled" in msg:
                        rule["enabled"] = bool(msg["enabled"])
                    else:
                        rule["enabled"] = not bool(rule.get("enabled", False))
                    self._save_config()
                    self._evaluate_limits(now)
                    self._emit_status(now)
                    return
            _emit({"event": "error", "message": f"Rule not found: {rule_id}"})
            return

        if cmd == "set_rule_mode":
            rule_id = str(msg.get("ruleId") or "")
            mode = str(msg.get("mode") or "")
            if mode not in VALID_RULE_MODES:
                _emit({"event": "error", "message": f"Invalid rule mode: {mode}"})
                return
            for rule in objects_in(self.config.get("limits")):
                if str(rule.get("id")) == rule_id:
                    rule["mode"] = mode
                    self._save_config()
                    self._evaluate_limits(now)
                    self._emit_status(now)
                    return
            _emit({"event": "error", "message": f"Rule not found: {rule_id}"})
            return

        if cmd == "add_rule":
            rule = msg.get("rule")
            if not isinstance(rule, dict):
                app_name = str(msg.get("app") or "").strip()
                if not app_name:
                    _emit({"event": "error", "message": "add_rule requires a 'rule' object or 'app'"})
                    return
                mode_val = str(msg.get("mode") or "timer")
                if mode_val not in VALID_RULE_MODES:
                    mode_val = "timer"
                suffix = " Block" if mode_val == "block" else (" Timer" if mode_val == "timer" else " Reminder")
                rule = {
                    "name": f"{app_name}{suffix}",
                    "enabled": True,
                    "matchType": "app",
                    "pattern": f"^{re.escape(app_name)}$",
                    "mode": mode_val,
                    "dailyMinutes": int(msg.get("dailyMinutes", 30) or 0),
                    "usePlayBank": False,
                    "schedule": None,
                    "action": "close",  # only used once the rule is a timer or block
                }
            new_rule = {
                "id": str(rule.get("id") or f"rule-{uuid.uuid4().hex[:8]}"),
                "name": str(rule.get("name") or "Custom Limit"),
                "enabled": bool(rule.get("enabled", True)),
                "matchType": str(rule.get("matchType") or "category"),
                "pattern": str(rule.get("pattern") or ""),
                "mode": str(rule.get("mode") or "timer"),
                "dailyMinutes": int(rule.get("dailyMinutes", 30) or 0),
                "usePlayBank": bool(rule.get("usePlayBank", False)),
                "schedule": rule.get("schedule"),
                "action": str(rule.get("action") or "notify"),
            }
            try:
                own_list(self.config, "limits").append(new_rule)
            except ValueError as exc:
                _emit({"event": "error", "message": str(exc)})
                return
            self._save_config()
            self._evaluate_limits(now)
            self._emit_status(now)
            return

        if cmd == "delete_rule":
            rule_id = str(msg.get("ruleId") or "")
            if not any(str(r.get("id")) == rule_id for r in objects_in(self.config.get("limits"))):
                _emit({"event": "error", "message": f"Rule not found: {rule_id}"})
                return
            self.config["limits"] = [r for r in self.config["limits"] if not (isinstance(r, dict) and str(r.get("id")) == rule_id)]
            self._save_config()
            self._evaluate_limits(now)
            self._emit_status(now)
            return

        if cmd == "export":
            fmt = str(msg.get("format") or "aw-json")
            if fmt == "aw":
                fmt = "aw-json"
            rng = str(msg.get("range") or "today")
            if rng == "7d":
                rng = "week"
            self._flush_span(now)
            try:
                start_ts, end_ts = range_bounds(rng, now)
                stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
                if msg.get("out"):
                    out_path = Path(str(msg["out"])).expanduser()
                else:
                    ext = "json" if fmt == "aw-json" else "csv"
                    out_path = EXPORTS_DIR / f"focusguard-{rng}-{stamp}.{ext}"

                if fmt == "aw-json":
                    saved = self.store.export_aw_json(start_ts, end_ts, out_path)
                elif fmt == "csv":
                    saved = self.store.export_csv(start_ts, end_ts, out_path)
                else:
                    _emit({"event": "error", "message": f"Unsupported export format: {fmt}"})
                    return
                _emit({"event": "exported", "format": fmt, "path": str(saved)})
            except Exception as exc:
                _emit({"event": "error", "message": f"Export failed: {exc}"})
            return

        if cmd == "reload":
            if self.config_path.exists() and not self._config_readable():
                # A typo must not swap the user's rules for the defaults.
                _emit({"event": "error", "message": "config.json has a mistake in it; keeping the settings in use"})
                return
            self._flush_span(now)
            self._load_config()
            self.coach.settings = clean_settings(self.config.get("coach"))
            self.ml_model.load_from_db()
            self.classifier = Classifier(
                self.config.get("categories", []),
                self.config.get("studyKeywords", []),
            )
            if self._switched_on() != self._running:
                if self._running:  # Off: the session and the limits count up to now, as with "power".
                    self._coach_tick(now)
                    self._watch_limits_now(now)
                self._apply_switch(now)
            if self._running:
                self._redact_current()
            self._refresh_classification(now)
            self._evaluate_limits(now)
            self._emit_status(now)
            return

        _emit({"event": "error", "message": f"Unknown command: {cmd}"})

    def _read_stdin(self) -> None:
        try:
            chunk = os.read(sys.stdin.fileno(), 8192)
        except BlockingIOError:
            return
        except OSError:
            self.running = False
            return

        if not chunk:
            # Parent process closed stdin
            self.running = False
            return

        self.stdin_buf += chunk
        while b"\n" in self.stdin_buf:
            raw_line, self.stdin_buf = self.stdin_buf.split(b"\n", 1)
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                _emit({"event": "error", "message": f"Invalid JSON: {exc}"})
                continue
            if isinstance(msg, dict):
                self._handle_command(msg)

    def run(self) -> None:
        wake_r, wake_w = os.pipe()
        os.set_blocking(wake_r, False)
        os.set_blocking(wake_w, False)
        self.selector.register(wake_r, selectors.EVENT_READ, data="wake")

        def _stop(_signum: int, _frame: Any) -> None:
            self.running = False
            try:
                os.write(wake_w, b"\x00")
            except OSError:
                pass

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)

        stdin_fd = sys.stdin.fileno()
        os.set_blocking(stdin_fd, False)
        self.selector.register(stdin_fd, selectors.EVENT_READ, data="stdin")

        self._update_history()

        # Initial window state
        self._apply_switch(time.time())
        self._coach_tick(time.time(), time.monotonic())
        next_wakeup = self._evaluate_limits()
        self._emit_status()

        try:
            while self.running:
                now = time.time()
                timeout: Optional[float] = next_wakeup

                status_wait = self._next_status_wakeup(now)
                if status_wait is not None:
                    timeout = status_wait if timeout is None else min(timeout, status_wait)

                coach_wait = self.coach.next_wakeup(now) if self._running else None
                if coach_wait is not None:
                    timeout = coach_wait if timeout is None else min(timeout, coach_wait)

                if self._running:
                    # The shell kills this process when it reloads, so what has
                    # been counted is stored now and then even if nothing happens.
                    keep = max(0.0, self.span_start_ts + self._store_every() - now)
                    timeout = keep if timeout is None else min(timeout, keep)

                look_wait = self.presence.next_look(now) if self._running else None
                if look_wait is not None:
                    timeout = look_wait if timeout is None else min(timeout, look_wait)

                if self.pending_window is not None:
                    min_dwell = self._min_dwell_seconds()
                    pending_remaining = max(0.0, min_dwell - (now - float(self.pending_window["seenAt"])))
                    timeout = pending_remaining if timeout is None else min(timeout, pending_remaining)

                if self.hypr_sock is None and self.next_reconnect_ts > 0:
                    reconn_wait = max(0.05, self.next_reconnect_ts - now)
                    timeout = reconn_wait if timeout is None else min(timeout, reconn_wait)

                events = self.selector.select(timeout=timeout)

                asked, now = now, time.time()
                state_changed = self._woke(now, time.monotonic())

                for key, _ in events:
                    if key.data == "wake":
                        try:
                            os.read(wake_r, 64)
                        except OSError:
                            pass
                    elif key.data == "stdin":
                        self._read_stdin()
                    elif key.data == "hypr":
                        if self._read_hyprland():
                            state_changed = True
                    elif key.data == "gamepad" and self.gamepads.touched(key.fd):
                        self.presence.pad_used(now)
                        state_changed = True

                if not self.running:
                    break
                if events and not state_changed and all(key.data == "gamepad" for key, _ in events):
                    # A worn stick trembling: go on waiting, unless something is due.
                    if next_wakeup is not None:
                        next_wakeup = max(0.0, next_wakeup - max(0.0, now - asked))
                    if next_wakeup != 0.0:
                        continue

                if self._commit_pending_window(now):
                    state_changed = True

                if self._check_presence(now):
                    state_changed = True

                if self.hypr_sock is None and self.next_reconnect_ts > 0 and now >= self.next_reconnect_ts:
                    self._connect_hyprland()

                if self._coach_tick(now):
                    state_changed = True

                if not events and now - self.span_start_ts >= self._store_every():
                    self._flush_span(now)  # store as we go, in case the process is killed

                if state_changed or not events:
                    next_wakeup = self._evaluate_limits(now)
                    self._emit_status(now)
                else:
                    next_wakeup = self._evaluate_limits(now)
        finally:
            self.gamepads.close()
            self._flush_span(time.time())
            self._coach_tick(time.time())
            self.coach.save(time.time())
            self._disconnect_hyprland()
            try:
                self.selector.unregister(wake_r)
            except (KeyError, ValueError, OSError):
                pass
            for fd in (wake_r, wake_w):
                try:
                    os.close(fd)
                except OSError:
                    pass
            self.selector.close()
            self.store.close()


def main() -> int:
    daemon = FocusGuardDaemon()
    daemon.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
