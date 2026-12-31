"""Focus sessions, breaks, and gentle reminders for FocusGuard.

The coach is told what the user is doing (`observe`) and keeps the counters. It
never polls: `next_wakeup` says when something could next happen. Every reminder
is stored with what came of it, so the Dashboard can show which ones helped.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Callable, Dict, List, Optional

DEFAULTS: Dict[str, Any] = {
    "focusMinutes": 50,
    "breakMinutes": 10,
    "nudgeEnabled": True,
    "nudgeMinutes": 30,
    "standEnabled": True,
    "standMinutes": 60,
    "driftEnabled": True,
    "driftMinutes": 2,  # leisure inside a session before a reminder
    "driftAgainMinutes": 10,  # at most one drift reminder in this long
    "soundEnabled": True,
    "soundVolume": 60,  # for outputs without their own in soundVolumes
    "soundVolumes": {},  # output id -> {"name", "volume"}
    "soundProfile": "gentle",
}
LIMITS = {
    "focusMinutes": (5, 240), "breakMinutes": (1, 60), "nudgeMinutes": (5, 240), "standMinutes": (15, 240),
    "driftMinutes": (1, 30), "driftAgainMinutes": (5, 60), "soundVolume": (5, 100),
}
KINDS = ("nudge", "stand", "drift", "break", "resume")

BACK_SEC = 60.0  # time off leisure that ends a drift
SLEEP_SEC = 60.0  # a gap between the clocks this long is the computer sleeping
HOLD_SEC = 60.0  # how often to look again while reminders cannot be seen
FOCUS_RUN_SEC = 120.0  # focus that counts as "did something useful"
LONG_AWAY_SEC = 600.0  # away this long starts the "nothing useful" count afresh
ANSWER_SEC = {"drift": 300.0}  # time at the PC to act on a reminder...
ANSWER_DEFAULT_SEC = 600.0  # ...and for the other kinds
QUIET_SEC = 300.0  # never two reminders outside a session closer than this
EXTEND_SEC = 300.0
RESUME_GAP_SEC = 900.0  # everything survives a restart shorter than this
RESTART_SEC = 120.0  # a restart this short is counted as if it never happened
SAVE_SEC = 10.0  # no need to save more often than this while nothing changes

SCHEMA = """
CREATE TABLE IF NOT EXISTS coach_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    start_ts REAL NOT NULL,
    end_ts REAL,
    goal_sec REAL NOT NULL,
    focus_sec REAL NOT NULL DEFAULT 0,
    drift_sec REAL NOT NULL DEFAULT 0,
    finished INTEGER NOT NULL DEFAULT 0,
    break_taken INTEGER
);
CREATE TABLE IF NOT EXISTS coach_prompts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    kind TEXT NOT NULL,
    outcome TEXT
);
CREATE TABLE IF NOT EXISTS coach_state (id INTEGER PRIMARY KEY CHECK (id = 1), saved_ts REAL, state TEXT);
"""


def _clean_volumes(raw: Any) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    low, high = LIMITS["soundVolume"]
    for output, saved in raw.items() if isinstance(raw, dict) else ():
        volume = saved.get("volume") if isinstance(saved, dict) else None
        if isinstance(volume, (int, float)) and not isinstance(volume, bool) and volume == volume:
            name = saved.get("name")
            out[output] = {"name": name if isinstance(name, str) and name else output, "volume": int(max(low, min(high, volume)))}
    return out


def clean_settings(raw: Any) -> Dict[str, Any]:
    """Return coach settings with anything missing or out of range corrected."""
    out = {**DEFAULTS, "soundVolumes": {}}
    if isinstance(raw, dict):
        for key, default in DEFAULTS.items():
            value = raw.get(key, default)
            if key == "soundVolumes":
                out[key] = _clean_volumes(value)
            elif isinstance(default, bool):
                out[key] = value if isinstance(value, bool) else default
            elif isinstance(default, str):
                out[key] = value if isinstance(value, str) and 0 < len(value) <= 64 else default
            elif isinstance(value, (int, float)) and not isinstance(value, bool) and abs(value) < float("inf"):
                low, high = LIMITS[key]
                out[key] = int(max(low, min(high, value)))
    return out


class Coach:
    def __init__(self, conn: sqlite3.Connection, settings: Any = None, now: float = 0.0,
                 cannot_show: Callable[[], bool] = lambda: False) -> None:
        self._conn = conn
        self._conn.executescript(SCHEMA)
        self.settings = clean_settings(settings)
        self.phase = "idle"  # idle, focus, or break
        self.session_id: Optional[int] = None
        self.goal_sec = self.done_sec = self.drift_sec = 0.0
        self.break_sec = self.break_end = self.break_work_sec = 0.0
        self.since_focus = self.focus_run = self.since_pause = self.away_run = self.drift_run = 0.0
        self.drift_told = False
        self.off_run = 0.0  # time off leisure since the drift
        self.last_drift = self.last_reminder = 0.0
        # Asked before a reminder: true in fullscreen or Do Not Disturb.
        self._cannot_show = cannot_show
        self.hold_until = 0.0
        # Other timers the tracker wants kept across a restart.
        self.extra: Dict[str, Any] = {}
        self.old_extra: Any = None  # the same, from a run that ended too long ago to go on with
        self.pending: List[Dict[str, Any]] = []
        self._group, self._afk = "neutral", False
        self._last_now: Optional[float] = None
        self._last_mono: Optional[float] = None
        self.saved_at = 0.0  # last, by this run or the one it goes on with
        self.away_from = 0.0  # since when nobody has been there, if so
        # What was counted lately, in case it turns out nobody was there:
        # [start, end, group, phase, session].
        self._recent: List[List[Any]] = []
        self._load(now)

    # ---- what the user asks for ----

    def start(self, now: float) -> None:
        if self.phase == "focus":
            return
        if self.phase == "break":
            self._end_break(now, cut_short=True)
        self._answer(("nudge", "resume"), "followed")
        self.phase = "focus"
        self.goal_sec = self.settings["focusMinutes"] * 60.0
        self.done_sec = self.drift_sec = self.drift_run = self.off_run = 0.0
        self.drift_told = False
        cur = self._conn.execute("INSERT INTO coach_sessions (start_ts, goal_sec) VALUES (?, ?)", (now, self.goal_sec))
        self.session_id = cur.lastrowid
        self._save(now)

    def stop(self, now: float, session_id: Optional[int] = None) -> None:
        """End the session, or the break. An id (from a button) must be the current one."""
        if session_id is not None and session_id != self.session_id:
            return
        if self.phase == "break":
            self._end_break(now, cut_short=True)
        elif self.phase == "focus":
            self._write_session(now)
            self._answer(("drift",), None)
            self.session_id = None
        self.phase = "idle"
        self.since_focus = self.focus_run = 0.0
        self._save(now)

    def skip(self, now: float, session_id: Optional[int] = None) -> None:
        """Skip the rest of the break; does nothing outside one."""
        if self.phase == "break":
            self.stop(now, session_id)

    def extend(self, now: float, session_id: Optional[int] = None) -> None:
        """Put the break off and keep going for a few more minutes."""
        if self.phase != "break" or (session_id is not None and session_id != self.session_id):
            return
        self._answer(("break",), "followed" if self._rested(now, cut_short=True) else "ignored")
        self.phase = "focus"
        self.goal_sec = self.done_sec + EXTEND_SEC
        self._save(now)

    def switch_off(self, now: float) -> None:
        """End everything that is running; time until observe() is called again is not counted."""
        self.stop(now)
        self._answer(KINDS, None)
        self._reset_counters()
        self._group, self._afk = "neutral", False
        self._last_now = self._last_mono = None
        self._save(now)

    def dismiss(self, now: float) -> None:
        """Done for now: the open question was neither followed nor ignored."""
        self._answer(("nudge", "resume"), None)
        self.since_focus = 0.0
        self._save(now)

    # ---- what the user is doing ----

    def observe(self, now: float, group: str, afk: bool, mono: Optional[float] = None) -> List[Dict[str, Any]]:
        """Count the time since the last call and return the reminders to send."""
        wall = 0.0 if self._last_now is None else now - self._last_now
        if wall < 0.0:
            self.break_end += wall  # the clock was set back
        elapsed = max(0.0, wall)
        if mono is not None:
            if self._last_mono is not None:
                # The monotonic clock stops while the computer sleeps.
                awake = max(0.0, mono - self._last_mono)
                if elapsed - awake >= SLEEP_SEC:
                    self._slept(elapsed - awake)
                    elapsed = awake
            self._last_mono = mono
        self._last_now = now
        reminders = self._count(now, elapsed) if elapsed > 0.0 else []
        changed = (group, afk) != (self._group, self._afk)
        self._group, self._afk = group, afk
        if self.phase == "break" and now >= self.break_end:
            self._end_break(now, cut_short=False)
            self.phase = "idle"
            self._reset_counters()
            reminders.append(self._remind(now, "resume"))
            self._save(now)
        reminders += self._show_missed(now)
        if reminders or changed or now - self.saved_at >= SAVE_SEC:
            self._save(now)
        return reminders

    def away_since(self, now: float, since: float) -> None:
        """Nobody has been there since then: take back what was counted, and start the pause there.

        A session that reached its goal or a reminder that went out in the
        meantime stays as it is: the user finds both on coming back.
        """
        lost = {"work": 0.0, "play": 0.0, "neutral": 0.0}
        for start, end, group, phase, session in self._recent:
            if phase == self.phase and session == self.session_id:
                lost[group if group in lost else "neutral"] += max(0.0, end - max(start, since))
        total = sum(lost.values())
        if self.phase == "focus":
            self.done_sec = max(0.0, self.done_sec - lost["work"] - lost["neutral"])
            self.drift_sec = max(0.0, self.drift_sec - lost["play"])
        elif self.phase == "break":
            self.break_work_sec = max(0.0, self.break_work_sec - lost["work"])
        else:
            self.since_focus = max(0.0, self.since_focus - lost["play"] - lost["neutral"])
        for p in self.pending:
            if p["active"] > 0.0:
                p["active"] = max(0.0, p["active"] - total)
                p["good"] = max(0.0, p["good"] - total)
        self._recent = [[start, min(end, since), *doing] for start, end, *doing in self._recent if start < since]
        self.since_pause = self.focus_run = self.drift_run = 0.0
        self.away_run = max(0.0, now - since)
        self._afk = True
        self._save(now)

    def _slept(self, seconds: float) -> None:
        """The computer was asleep, so nobody was sitting at it."""
        self.since_pause = self.focus_run = self.drift_run = 0.0
        self.away_run += seconds
        if self.away_run >= LONG_AWAY_SEC:
            self.since_focus = 0.0
        self._answer(("stand",), "followed")

    def _held(self, now: float) -> bool:
        """Whether a reminder due now should wait because it would not be seen."""
        if now < self.hold_until:
            return True
        if self._cannot_show():
            self.hold_until = now + HOLD_SEC
            return True
        return False

    def _show_missed(self, now: float) -> List[Dict[str, Any]]:
        """Send again what went out while it could not be seen."""
        missed = [p for p in self.pending if p["missed"]]
        if not missed or self._held(now):
            return []
        for p in missed:
            p["missed"] = False
            p["active"] = min(p["active"], 0.0)
        return [{"kind": p["kind"], "minutes": self._minutes_for(p["kind"]), "session": self.session_id, "again": True} for p in missed]

    def _count(self, now: float, dt: float) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        focus, leisure = self._group == "work", self._group == "play"
        self._judge_pending(now, dt, focus, leisure)

        if self._afk:
            self.away_run += dt
            self.since_pause = 0.0
            self.focus_run = self.drift_run = 0.0
            if self.away_run >= LONG_AWAY_SEC:
                self.since_focus = 0.0
            return out
        self.away_run = 0.0
        self.since_pause += dt
        doing = [self._group, self.phase, self.session_id]
        if self._recent and self._recent[-1][2:] == doing and now - dt - self._recent[-1][1] < 1.0:
            self._recent[-1][1] = now
        else:
            self._recent = self._recent[-99:] + [[now - dt, now, *doing]]

        if self.phase == "break":
            if focus:
                self.break_work_sec += dt
            return out

        if self.phase == "focus":
            if leisure:
                self.off_run = 0.0
                self.drift_sec += dt
                self.drift_run += dt
                if self._drift_left(now) == 0.0 and not self._held(now):
                    self.drift_told = True
                    self.last_drift = now
                    out.append(self._remind(now, "drift"))
                return out
            self.off_run += dt
            if self.off_run >= BACK_SEC:
                self.drift_run = 0.0
                self.drift_told = False
            self.done_sec += dt
            if self.done_sec >= self.goal_sec:
                self._write_session(now, finished=True)
                self.phase = "break"
                self.break_sec = self.settings["breakMinutes"] * 60.0
                self.break_end = now + self.break_sec
                self.break_work_sec = 0.0
                out.append(self._remind(now, "break"))
                self._save(now)
            return out

        if focus:
            self.focus_run += dt
            self.since_focus = 0.0 if self.focus_run >= FOCUS_RUN_SEC else max(0.0, self.since_focus - dt)
        else:
            self.focus_run = max(0.0, self.focus_run - dt)
            self.since_focus += dt
        if now - self.last_reminder >= QUIET_SEC:
            nudge = not focus and self._nudge_left() == 0.0
            if (nudge or self._stand_left() == 0.0) and not self._held(now):
                if nudge:
                    self.since_focus = 0.0
                else:
                    self.since_pause = 0.0
                out.append(self._remind(now, "nudge" if nudge else "stand"))
        return out

    def _drift_left(self, now: float) -> Optional[float]:
        if not self.settings["driftEnabled"] or self.drift_told or any(p["kind"] == "drift" for p in self.pending):
            return None
        again = self.last_drift + self.settings["driftAgainMinutes"] * 60.0 - now
        return max(0.0, self.settings["driftMinutes"] * 60.0 - self.drift_run, again)

    def _nudge_left(self) -> Optional[float]:
        if not self.settings["nudgeEnabled"]:
            return None
        return max(0.0, self.settings["nudgeMinutes"] * 60.0 - self.since_focus)

    def _stand_left(self) -> Optional[float]:
        if not self.settings["standEnabled"]:
            return None
        return max(0.0, self.settings["standMinutes"] * 60.0 - self.since_pause)

    def next_wakeup(self, now: float) -> Optional[float]:
        """Seconds until a counter could reach its mark, or None if nothing is running."""
        waits: List[float] = []
        if self.phase == "break":
            waits.append(self.break_end - now)
        if any(p["missed"] for p in self.pending):
            waits.append(self.hold_until - now)
        if not self._afk:
            waits.extend(ANSWER_SEC.get(p["kind"], ANSWER_DEFAULT_SEC) - p["active"] for p in self.pending)
            waits.extend(p["need"] - p["good"] for p in self.pending if self._is_good(p["kind"]))
            if self.phase == "focus":
                if self._group != "play":
                    waits.append(self.goal_sec - self.done_sec)
                elif self._drift_left(now) is not None:
                    waits.append(max(self._drift_left(now), self.hold_until - now))
            elif self.phase == "idle":
                quiet = QUIET_SEC - (now - self.last_reminder)
                marks = [self._stand_left(), None if self._group == "work" else self._nudge_left()]
                waits.extend(max(quiet, m, self.hold_until - now) for m in marks if m is not None)
        soonest = min(waits, default=float("inf"))
        return max(0.5, soonest) if soonest != float("inf") else None

    # ---- reminders and what came of them ----

    def _remind(self, now: float, kind: str) -> Dict[str, Any]:
        cur = self._conn.execute("INSERT INTO coach_prompts (ts, kind) VALUES (?, ?)", (now, kind))
        self._conn.commit()
        self.last_reminder = now
        prompt = {"id": cur.lastrowid, "kind": kind, "active": 0.0, "good": 0.0, "need": FOCUS_RUN_SEC, "missed": False}
        if kind == "drift":
            prompt["need"] = BACK_SEC
        if kind == "break":
            self._answer(("drift",), "followed")
            prompt.update(self._UNTIL_BREAK_ENDS)
        if kind in ("break", "resume"):
            # These come at a set time, seen or not.
            prompt["missed"] = self._held(now)
        self.pending.append(prompt)
        return {"kind": kind, "minutes": self._minutes_for(kind), "session": self.session_id}

    # A break is judged when it ends, not by the clock every other reminder has.
    _UNTIL_BREAK_ENDS = {"active": float("-inf"), "need": 1e9}

    def _minutes_for(self, kind: str) -> int:
        return int(
            {
                "nudge": self.settings["nudgeMinutes"],
                "stand": self.settings["standMinutes"],
                "break": self.settings["breakMinutes"],
                "resume": self.settings["focusMinutes"],
            }.get(kind, 0)
        )

    def _is_good(self, kind: str) -> bool:
        if kind in ("nudge", "resume"):
            return self._group == "work"
        return kind == "drift" and self._group != "play"

    def _judge_pending(self, now: float, dt: float, focus: bool, leisure: bool) -> None:
        for p in list(self.pending):
            if self._afk:
                if p["kind"] == "stand":
                    self._settle(p, "followed")
                continue
            p["active"] += dt
            if self._is_good(p["kind"]):
                p["good"] += dt
            if p["good"] >= p["need"]:
                self._settle(p, "followed")
            elif p["active"] >= ANSWER_SEC.get(p["kind"], ANSWER_DEFAULT_SEC):
                self._settle(p, "ignored")

    def _settle(self, prompt: Dict[str, Any], outcome: Optional[str]) -> None:
        self.pending.remove(prompt)
        if prompt["missed"] and outcome == "ignored":
            outcome = None  # never seen
        self._conn.execute("UPDATE coach_prompts SET outcome = ? WHERE id = ?", (outcome, prompt["id"]))
        self._conn.commit()

    def _answer(self, kinds: Any, outcome: Optional[str]) -> None:
        for p in [p for p in self.pending if p["kind"] in kinds]:
            self._settle(p, outcome)

    # ---- bookkeeping ----

    def _rested(self, now: float, cut_short: bool) -> bool:
        rested = self.break_sec - max(0.0, self.break_end - now) if cut_short else self.break_sec
        return rested >= 0.5 * self.break_sec and self.break_work_sec < 0.5 * rested

    def _end_break(self, now: float, cut_short: bool) -> None:
        taken = self._rested(now, cut_short)
        self._answer(("break",), "followed" if taken else "ignored")
        self._conn.execute("UPDATE coach_sessions SET break_taken = ? WHERE id = ?", (int(taken), self.session_id))
        self._conn.commit()
        self.session_id = None

    def _write_session(self, now: float, finished: bool = False) -> None:
        self._conn.execute(
            "UPDATE coach_sessions SET end_ts = ?, focus_sec = ?, drift_sec = ?, finished = MAX(finished, ?) WHERE id = ?",
            (now, self.done_sec, self.drift_sec, int(finished), self.session_id),
        )
        self._conn.commit()

    def _reset_counters(self) -> None:
        self.since_focus = self.focus_run = self.since_pause = self.away_run = self.drift_run = self.off_run = 0.0
        self.drift_told = False

    _KEPT = (
        "phase", "session_id", "goal_sec", "done_sec", "drift_sec", "break_sec", "break_end", "break_work_sec",
        "since_focus", "focus_run", "since_pause", "away_run", "drift_run", "off_run", "drift_told",
        "last_drift", "last_reminder", "extra", "away_from",
    )

    def save(self, now: float) -> None:
        """Keep the running session for the next start."""
        self._save(now)

    def _save(self, now: float) -> None:
        self.saved_at = now
        if self.phase == "focus":
            self._write_session(now)
        self._conn.execute(
            "INSERT OR REPLACE INTO coach_state (id, saved_ts, state) VALUES (1, ?, ?)",
            (
                now,
                json.dumps(
                    {
                        **{k: getattr(self, k) for k in self._KEPT},
                        "group": self._group,
                        "afk": self._afk,
                        # JSON has no infinity, which a break's open question uses.
                        "pending": [{**p, "active": max(p["active"], -1e12)} for p in self.pending],
                    }
                ),
            ),
        )
        self._conn.commit()

    def _load(self, now: float) -> None:
        row = self._conn.execute("SELECT saved_ts, state FROM coach_state WHERE id = 1").fetchone()
        try:
            state = json.loads(row[1]) if row else {}
        except (TypeError, ValueError):
            return
        gap = now - float(row[0] or 0.0) if row else 0.0
        if not isinstance(state, dict) or "phase" not in state or gap < 0.0:
            return
        if gap > RESUME_GAP_SEC:
            self.old_extra = state.get("extra")
            last = state.get("last_drift")  # The wait for the next one may be longer than this.
            self.last_drift = float(last) if isinstance(last, (int, float)) and last <= now else 0.0
            return
        self.saved_at = float(row[0])
        for key in self._KEPT:
            if key in state:
                setattr(self, key, state[key])
        self.pending = [p for p in state.get("pending") or [] if {"id", "kind", "active", "good", "need", "missed"} <= set(p)]
        if gap <= RESTART_SEC:
            # The first observe() counts the gap, as whatever was going on before it.
            self._group, self._afk = str(state.get("group") or "neutral"), bool(state.get("afk"))
            self._last_now = float(row[0])
        else:
            self.since_pause = self.focus_run = self.drift_run = 0.0
            if gap >= LONG_AWAY_SEC:
                self.since_focus = 0.0

    def status(self, now: float) -> Dict[str, Any]:
        paused = ""
        if self.phase == "focus":
            paused = "away" if self._afk else ("leisure" if self._group == "play" else "")
        left = {"focus": self.goal_sec - self.done_sec, "break": self.break_end - now}.get(self.phase, 0.0)
        total = {"focus": self.goal_sec, "break": self.break_sec}.get(self.phase, 0.0)
        return {
            "phase": self.phase,
            "leftSec": int(max(0.0, left)),
            "totalSec": int(total),
            "paused": paused,
            "focusMinutes": self.settings["focusMinutes"],
            "breakMinutes": self.settings["breakMinutes"],
        }
