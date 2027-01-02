"""Who is there: active, watching, or away. The shapes come from real tools (hyprctl 0.57,
pactl 17, busctl, Chromium, mpv); the titles are made up."""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

BIN_DIR = Path(__file__).resolve().parent.parent / "bin"
sys.path.insert(0, str(BIN_DIR))

import focusguard_presence as presence  # noqa: E402
from focusguard_core import clean_presence, ensure_config  # noqa: E402
from focusguard_presence import Gamepads, Presence, watching  # noqa: E402

NOON = dt.datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
SETTINGS = {"detectWatching": True, "maxWatchMinutes": 120}


def window(app="chromium", title="Lecture One - Site - Chromium", pid=100, **more):
    return {
        "address": "0x1", "mapped": True, "hidden": False, "visible": True, "workspace": {"id": 1, "name": "1"}, "class": app,
        "title": title, "initialClass": app, "pid": pid, "fullscreen": 0, "tags": [], "focusHistoryID": 0,
        "inhibitingIdle": False, "contentType": "none", "pinned": False, "exe": app, **more,
    }


def stream(app="chromium", pid=150, corked=False, mute=False, **props):
    return {"corked": corked, "mute": mute, "properties": {
        "application.name": app.capitalize(), "application.process.id": str(pid), "application.process.binary": app, **props}}


def player(status="Playing", title="Lecture One", name="chromium", pid=100, url=""):
    return {"name": name, "pid": pid, "status": status, "title": title, "url": url}


def desktop(*windows, locked=False, **found):
    """What gather() returns. Process 150 is a child of 100, the browser."""
    return {
        "monitors": [{"id": 0, "activeWorkspace": {"id": 1, "name": "1"}, "specialWorkspace": {"id": 0, "name": ""},
                      "solitaryBlockedBy": ["LOCK"] if locked else ["WINDOWED", "CANDIDATE"]}],
        "windows": list(windows), "playback": [], "capture": [], "players": [], "inhibitors": [],
        "parents": {150: 100, 100: 1}, **found,
    }


VIDEO_LOCK = {"app": "/usr/lib/chromium/chromium", "reason": "Video Wake Lock"}


class TestWatching(unittest.TestCase):
    def check(self, seen, expected, game=False):
        self.assertEqual(watching(seen, game), expected)

    def test_video_in_the_focused_window(self):
        self.check(desktop(window(), playback=[stream()], players=[player()], inhibitors=[VIDEO_LOCK]), (True, "video"))
        # mpv holds a Wayland inhibitor and gives no process id.
        mpv = {"corked": False, "mute": False, "properties": {"application.name": "mpv", "application.id": "mpv"}}
        self.check(desktop(window("mpv", "film.mkv - mpv", inhibitingIdle=True), playback=[mpv]), (True, "video"))
        self.check(desktop(window("mpv", "film.mkv - mpv"), playback=[mpv]), (True, "sound"))

    def test_paused_video(self):
        # Chromium keeps its stream running for a while after a pause.
        self.check(desktop(window(), playback=[stream()], players=[player("Paused")]), (False, "paused"))
        self.check(desktop(window("mpv", "film.mkv - mpv"), playback=[stream("mpv", 100, corked=True)]), (False, "idle"))

    def test_music_in_the_background(self):
        song = player(title="Song Six")
        self.check(desktop(window("code", "main.py", 7, exe="code"), playback=[stream("spotify", 900)],
                           players=[player(title="Song Six", name="spotify", pid=900)]), (False, "audio"))
        # In another tab of the focused browser, or in a tab that shows no video.
        self.check(desktop(window(title="Reading Page - Chromium"), playback=[stream()], players=[song]), (False, "audio"))
        self.check(desktop(window(title="Song Six - Site - Chromium"), playback=[stream()], players=[song]), (False, "audio"))
        self.check(desktop(window("spotify", "Song Six", 900, exe="spotify"), playback=[stream("spotify", 900)]), (False, "audio"))
        self.check(desktop(window("vlc", "song - VLC", 7, exe="vlc"), playback=[stream("vlc", 7)],
                           players=[player(name="vlc", pid=7, url="file:///m/song.mp3")]), (False, "audio"))
        self.check(desktop(window("mpv", "song.mp3 - mpv", 7), playback=[stream("mpv", 7)]), (False, "audio"))
        self.check(desktop(window("com.mitchellh.ghostty", "music", 7), playback=[stream("cmus", 8)], parents={8: 7}), (False, "audio"))

    def test_muted_fullscreen_video(self):
        full = window(fullscreen=2)
        self.check(desktop(full, inhibitors=[VIDEO_LOCK]), (True, "video"))
        self.check(desktop(full, players=[player()]), (True, "fullscreen"))
        self.check(desktop(full), (False, "idle"))  # a slide show in an empty room

    def test_title_decides_when_wake_locks_cannot_be_read(self):
        self.check(desktop(window(), players=[player()], inhibitors=None), (True, "playing"))
        self.check(desktop(window(), players=[player(title="Song Six")], inhibitors=None), (False, "idle"))
        self.check(desktop(window(title="Lecture One - YouTube Music"), players=[player()], inhibitors=None), (False, "idle"))

    def test_video_beside_the_window_with_focus(self):
        notes = window("obsidian", "Notes", 7, exe="electron")
        beside = window(focusHistoryID=1)
        self.check(desktop(notes, beside, inhibitors=[VIDEO_LOCK]), (True, "video"))
        away = window(focusHistoryID=1, workspace={"id": 5, "name": "5"})
        self.check(desktop(notes, away, playback=[stream()], inhibitors=[VIDEO_LOCK]), (False, "audio"))
        docs = window(title="Docs - Chromium")  # another window of the browser that plays on workspace 5
        self.check(desktop(docs, away, playback=[stream()], players=[player()], inhibitors=[VIDEO_LOCK]), (False, "audio"))
        covered = window("obsidian", "Notes", 7, exe="electron", fullscreen=2)
        self.check(desktop(covered, beside, inhibitors=[VIDEO_LOCK]), (False, "idle"))

    def test_call(self):
        # In a call while another window has the focus.
        editor = window("code", "main.py", 7, exe="code")
        self.check(desktop(editor, playback=[stream()], capture=[stream()]), (True, "call"))
        self.check(desktop(editor, playback=[stream()], capture=[stream("voxtype", 30)]), (False, "audio"))  # dictation
        recorder = stream(**{"stream.capture.sink": "true"})
        self.check(desktop(editor, playback=[stream()], capture=[recorder]), (False, "audio"))
        self.check(desktop(editor, playback=[stream("easyeffects", 9)], capture=[stream("easyeffects", 9)]), (False, "audio"))

    def test_unrelated_inhibitors_say_nothing(self):
        # Omarchy's stay-awake is no inhibitor at all; other tools own no window.
        self.check(desktop(window(), inhibitors=[{"app": "caffeine", "reason": "by hand"}]), (False, "idle"))
        self.check(desktop(window(inhibitingIdle=True, tags=["noidle*"])), (False, "idle"))
        self.check(desktop(window(), inhibitors=[{"app": "chromium", "reason": "Playing audio"}]), (False, "idle"))

    def test_a_game_left_running(self):
        game = window("steam_app_123", "Game", 7, fullscreen=2, inhibitingIdle=True)
        self.check(desktop(game, playback=[stream("game", 7)]), (False, "game"))
        native = window("Racer", "Racer", 7, fullscreen=2, inhibitingIdle=True)
        self.check(desktop(native, playback=[stream("racer", 7)]), (False, "audio"))  # not known as a game either
        sdl = {"app": "Racer", "reason": "Playing a game"}
        self.check(desktop(native, inhibitors=[sdl]), (False, "idle"))
        self.check(desktop(native, playback=[stream("racer", 7)]), (False, "game"), game=True)

    def test_a_video_about_a_game(self):
        film = window("mpv", "Elden Ring walkthrough.mkv - mpv", 7, fullscreen=2, inhibitingIdle=True)
        self.check(desktop(film, playback=[stream("mpv", 7)]), (True, "video"), game=True)

    def test_sandboxed_app_is_known_by_name(self):
        zen = window("org.mozilla.firefox", "Lecture One", 7, exe="firefox-bin", fullscreen=2)
        self.check(desktop(zen, playback=[stream("firefox", 2)], parents={}), (True, "fullscreen"))
        lock = {"app": "org.mozilla.firefox", "reason": "video-playing"}
        self.check(desktop(zen, inhibitors=[lock], parents={}), (True, "video"))

    def test_own_reminders_and_nothing_known(self):
        self.check(desktop(window(fullscreen=2), playback=[stream("pw-play", 150)]), (False, "idle"))
        self.check({}, (False, "idle"))
        saver = window(presence.SCREENSAVER, "", 7, fullscreen=2, inhibitingIdle=True)
        self.check(desktop(saver, playback=[stream()]), (False, "screensaver"))


class FakePads:
    def __init__(self):
        self.is_open = False

    def open(self):
        self.is_open = True
        return True

    def close(self):
        self.is_open = False


class TestPresence(unittest.TestCase):
    def setUp(self):
        self.now = NOON
        self.seen = desktop(window())
        self.reads = []
        self.pads = FakePads()
        self.p = Presence(self.now, self.read, self.pads)

    def read(self, evidence):
        self.reads.append(evidence)
        return self.seen

    def wait(self, seconds, settings=SETTINGS, game=False):
        """Let time pass, looking only when asked to."""
        end = self.now + seconds
        while (wait := self.p.next_look(self.now)) is not None and self.now + wait <= end:
            self.now += wait
            self.p.look(self.now, settings, 180.0, game)
        self.now = end

    def go_idle(self):
        """Input stopped 180 seconds before now."""
        self.p.input_changed(self.now, True, self.now - 180.0)

    def expect(self, state, reason):
        self.assertEqual((self.p.state, self.p.reason), (state, reason))

    def play(self):
        self.seen = desktop(window(), playback=[stream()], players=[player()], inhibitors=[VIDEO_LOCK])

    def stop(self):
        self.seen = desktop(window(), playback=[stream()], players=[player("Paused")])

    def test_nothing_runs_while_the_user_is_active(self):
        self.wait(3600)
        self.assertEqual((self.reads, self.p.next_look(self.now)), ([], None))

    def test_away_is_dated_back_to_the_last_input(self):
        started = self.now
        self.go_idle()
        self.wait(1)
        self.expect("active", "input")  # one look is not enough
        self.wait(10)
        self.expect("away", "idle")
        self.assertEqual(self.p.since, started - 180.0)
        self.p.input_changed(self.now, False)
        self.expect("active", "input")
        self.assertIsNone(self.p.next_look(self.now))
        self.assertFalse(self.pads.is_open)

    def test_watching_until_the_video_is_paused(self):
        self.play()
        self.go_idle()
        self.wait(600)
        self.expect("watching", "video")
        self.stop()
        paused = self.now
        self.wait(45)
        self.expect("away", "paused")
        self.assertLessEqual(abs(self.p.since - paused), presence.WATCH_SEC)

    def test_a_short_gap_between_videos_is_not_away(self):
        self.play()
        self.go_idle()
        self.wait(1)
        self.seen = desktop(window())
        self.wait(31)
        self.play()
        self.wait(20)
        self.expect("watching", "video")
        self.stop()
        self.wait(120)
        self.play()  # the next one starts by itself
        self.wait(61)
        self.expect("watching", "video")

    def test_too_long_without_input(self):
        self.play()
        begin = self.now - 180.0
        self.go_idle()
        self.wait(119 * 60 - 180)
        self.expect("watching", "video")
        self.wait(120)
        self.expect("away", "max-watch")
        self.assertEqual(self.p.since, begin + 7200)
        self.reads.clear()
        self.wait(3600)
        self.expect("away", "max-watch")
        self.assertFalse(any(self.reads))
        self.p.input_changed(self.now, False)
        self.go_idle()
        self.wait(4 * 3600, {"detectWatching": True, "maxWatchMinutes": 0})
        self.expect("watching", "video")

    def test_locking_is_away_at_once(self):
        self.play()
        self.p.lock_may_have_changed(self.now)
        self.wait(1)
        self.expect("active", "input")  # only an empty workspace
        self.seen = {**self.seen, **{"monitors": desktop(locked=True)["monitors"]}}
        locked = self.now
        self.p.lock_may_have_changed(self.now)
        self.wait(1)
        self.expect("away", "locked")
        self.assertLess(self.p.since - locked, 1.0)
        # Typing the password is not being back; opening the lock is.
        self.p.input_changed(self.now, False)
        self.wait(5)
        self.expect("away", "locked")
        self.seen = desktop(window())
        self.p.lock_may_have_changed(self.now)
        self.wait(1)
        self.expect("active", "input")
        self.assertIsNone(self.p.next_look(self.now))

    def test_locked_and_idle_never_looks(self):
        self.seen = desktop(window(), locked=True)
        self.go_idle()
        self.wait(1)
        self.expect("away", "locked")
        self.assertEqual(self.p.since, self.p.last_input)
        self.assertIsNone(self.p.next_look(self.now))

    def test_playing_with_a_controller(self):
        self.seen = desktop(window("steam_app_1", "Game", 7, fullscreen=2, inhibitingIdle=True))
        self.go_idle()
        self.wait(1)
        self.assertTrue(self.pads.is_open)
        for _ in range(20):
            self.p.pad_used(self.now)
            self.assertFalse(self.pads.is_open)  # a game in progress is not listened to
            self.wait(31)
            self.assertTrue(self.pads.is_open)
        self.expect("active", "gamepad")
        self.assertNotIn(True, self.reads[1:])
        last = self.p.last_input
        self.wait(240)
        self.expect("away", "game")
        self.assertEqual(self.p.since, last)
        self.p.pad_used(self.now)
        self.expect("active", "gamepad")

    def test_a_controller_nobody_listened_to_yet(self):
        self.seen = desktop(window("steam_app_1", "Game", 7, fullscreen=2, inhibitingIdle=True))
        started = self.now
        self.go_idle()  # playing with the controller all along, now in a cutscene
        self.wait(60)
        self.expect("active", "gamepad")
        self.wait(180)
        self.expect("away", "game")
        self.assertEqual(self.p.since, started)

    def test_an_empty_workspace_does_not_hurry_the_decision(self):
        self.play()
        self.go_idle()
        self.wait(25)
        self.seen = desktop()
        self.wait(5)  # first look without the video
        self.p.lock_may_have_changed(self.now)
        self.wait(5)
        self.expect("watching", "video")
        self.play()
        self.wait(30)
        self.expect("watching", "video")

    def test_clock_set_back(self):
        self.play()
        self.go_idle()
        self.wait(60)
        self.now -= 3600
        self.assertEqual(self.p.next_look(self.now), 0.0)
        self.stop()
        self.wait(30)
        self.expect("away", "paused")
        self.assertLessEqual(self.p.since, self.now)

    def test_detection_off(self):
        self.play()
        self.go_idle()
        self.wait(11, {"detectWatching": False, "maxWatchMinutes": 120})
        self.expect("away", "idle")
        self.assertNotIn(True, self.reads)

    def test_looks_get_rare_when_nobody_comes_back(self):
        self.go_idle()
        self.wait(8 * 3600)
        self.assertLess(len(self.reads), 8 * 12 + 15)


class TestGather(unittest.TestCase):
    def test_missing_and_hanging_tools(self):
        with mock.patch.object(presence.shutil, "which", return_value=None):
            self.assertEqual(watching(presence.gather()), (False, "idle"))
        slow = {"playback": ["sleep", "30"], "bus": ["echo", "not json"], "windows": ["echo", '[{"pid": 0}, 3]']}
        start = time.monotonic()
        with mock.patch.object(presence, "_QUESTIONS", slow), mock.patch.object(presence, "READ_SEC", 0.3):
            seen = presence.gather()
        self.assertLess(time.monotonic() - start, 2.0)
        self.assertEqual((seen["playback"], seen["windows"], seen["inhibitors"]), ([], [{"pid": 0}], None))

    def test_an_answer_without_end_is_dropped(self):
        seen = presence._ask({"big": ["yes", "[" * 1000], "half": ["sh", "-c", "echo 1; exec sleep 30"], "good": ["echo", "[1]"]},
                             time.monotonic() + 1.0)
        self.assertEqual(seen, {"good": [1]})
        large = {"large": [sys.executable, "-c", "import json; print(json.dumps(['x' * 1000] * 1000))"]}
        self.assertEqual(presence._ask(large, time.monotonic() + 10), {"large": ["x" * 1000] * 1000})

    def test_a_player_that_is_not_running_is_never_asked(self):
        asked = []

        def ask(commands, _deadline):
            asked.append(commands)
            return {"bus": [{"name": "org.mpris.MediaPlayer2.off", "pid": None},
                            {"name": "org.mpris.MediaPlayer2.on", "pid": 5}]} if "bus" in commands else {}

        with mock.patch.object(presence, "_ask", ask):
            presence.gather(True)
        self.assertEqual(list(asked[1]), ["org.mpris.MediaPlayer2.on"])
        self.assertIn("--auto-start=no", asked[1]["org.mpris.MediaPlayer2.on"])

    def test_player_from_busctl(self):
        reply = {"type": "a{sv}", "data": [{
            "PlaybackStatus": {"type": "s", "data": "Playing"},
            "Metadata": {"type": "a{sv}", "data": {"xesam:title": {"type": "s", "data": "Lecture One"}}},
        }]}
        self.assertEqual(
            presence._player("org.mpris.MediaPlayer2.chromium.instance62338", 62338, reply), player(pid=62338)
        )
        self.assertEqual(presence._player("org.mpris.MediaPlayer2.mpv", None, None)["status"], "")


class TestGamepads(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "event7")
        os.mkfifo(self.path)
        self.fds = []
        self.pads = Gamepads(self.fds.append, self.fds.remove, lambda: [self.path, "/nowhere"])
        self.pads.open()
        self.out = os.open(self.path, os.O_WRONLY)

    def tearDown(self):
        self.pads.close()
        os.close(self.out)
        self.tmp.cleanup()

    def send(self, *events):
        os.write(self.out, b"".join(struct.pack("llHHi", 0, 0, *event) for event in events))
        return self.pads.touched(self.fds[0])

    def test_button_and_stick(self):
        with mock.patch.object(Gamepads, "_axis", return_value=(0, 65535)):
            self.assertFalse(self.send((3, 0, 100), (0, 0, 0), (3, 0, 900)))  # trembling
            self.assertTrue(self.send((3, 0, 20000), (0, 0, 0)))
            self.assertTrue(self.send((1, 0x130, 1), (0, 0, 0)))

    def test_noise_is_given_up_and_unplugging_is_safe(self):
        with mock.patch.object(Gamepads, "_NOISE", 3):
            for _ in range(3):
                self.assertFalse(self.send((3, 0, 1)) if self.fds else False)
        self.assertEqual(self.fds, [])
        self.pads.open()
        fd = self.fds[0]
        with mock.patch.object(presence.os, "read", side_effect=OSError(19, "gone")):
            self.assertFalse(self.pads.touched(fd))
        self.assertEqual(self.fds, [])
        self.assertFalse(self.pads.touched(fd))


class TestDaemonPresence(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("focusguard_daemon_p", BIN_DIR / "focusguard-daemon.py")
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.tmp = tempfile.TemporaryDirectory()
        self.now = NOON
        for patch in (
            mock.patch.object(self.mod.time, "time", lambda: self.now),
            mock.patch.object(self.mod, "_emit", lambda msg: self.sent.append(msg)),
            mock.patch.object(self.mod, "_send_reminder"),
            mock.patch.object(self.mod, "_send_notification"),
            mock.patch.object(self.mod, "_play_sound", return_value=False),
            mock.patch.object(self.mod, "_cannot_show", return_value=False),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.sent = []
        self.daemon = self.mod.FocusGuardDaemon(Path(self.tmp.name) / "config.json", Path(self.tmp.name) / "a.db")
        self.daemon.config["limits"] = []
        self.seen = desktop(window())
        self.daemon.presence = Presence(self.now, lambda evidence: self.seen)
        self.show("code", "main.py")

    def tearDown(self):
        self.daemon.store.close()
        self.daemon.selector.close()
        self.tmp.cleanup()

    def show(self, app, title):
        self.daemon._flush_span(self.now)
        self.daemon.active_app, self.daemon.active_title = app, title
        self.daemon._refresh_classification(self.now)

    def spend(self, seconds):
        """The main loop, without the waiting: a wake every 10 seconds, storing every minute."""
        for _ in range(int(seconds / 10)):
            self.now += 10
            self.daemon._coach_tick(self.now)
            self.daemon._check_presence(self.now)
            if self.now - self.daemon.span_start_ts >= 60:
                self.daemon._flush_span(self.now)

    def idle(self):
        self.daemon._handle_command({"cmd": "input", "idle": True, "lastInput": self.now - 180})

    def today(self):
        return self.daemon._today_summary_with_live(self.now)[0]

    def test_stored_time_is_corrected(self):
        self.spend(600)
        self.show("steam", "Steam")
        self.daemon.config["limits"] = [{"id": "g", "enabled": True, "matchType": "group", "pattern": "play", "mode": "remind", "dailyMinutes": 60}]
        self.spend(300)
        self.idle()  # 120 seconds of the game were with input
        self.spend(60)
        today = self.today()
        self.assertEqual((today["workSec"], today["playSec"], today["afkSec"]), (600, 120, 240))
        self.assertEqual(self.daemon._rule_used_with_live(self.daemon.config["limits"][0], self.now), 120.0)
        rows = self.daemon.store.conn.execute("SELECT start_ts, end_ts FROM spans ORDER BY start_ts, end_ts").fetchall()
        for a, b in zip(rows, rows[1:]):
            self.assertAlmostEqual(a["end_ts"], b["start_ts"])  # no gap and no overlap
        status = [m for m in self.sent if m.get("event") == "status"][-1]
        self.assertEqual((status["afk"], status["presence"]), (False, "active"))  # sent before the second look
        self.daemon._emit_status(self.now)
        self.assertEqual({k: self.sent[-1][k] for k in ("afk", "presence", "presenceReason")},
                         {"afk": True, "presence": "away", "presenceReason": "game"})
        self.daemon._handle_command({"cmd": "input", "idle": False})
        self.spend(60)
        self.assertEqual(self.today()["playSec"], 180)

    def test_a_snapshot_in_the_same_pass(self):
        self.spend(600)
        self.idle()
        self.spend(10)
        self.now += 0.01
        self.daemon._flush_span(self.now)
        self.now -= 0.01
        self.spend(10)
        self.daemon.store.conn.execute("UPDATE spans SET end_ts = ROUND(end_ts)")
        self.assertEqual((self.today()["workSec"], self.today()["afkSec"]), (420, 200))

    def test_watching_counts_as_what_the_window_is(self):
        self.seen = desktop(window(), inhibitors=[VIDEO_LOCK])
        self.daemon._handle_command({"cmd": "session", "action": "start", "focus": 50})
        self.spend(600)
        self.idle()
        self.spend(1200)
        self.assertEqual((self.today()["workSec"], self.today()["afkSec"]), (1800, 0))
        status = self.daemon.coach.status(self.now)
        self.assertEqual((status["leftSec"], status["paused"]), (50 * 60 - 1800, ""))
        self.assertEqual(self.daemon.coach.since_pause, 1800.0)  # still sitting

    def test_session_time_is_taken_back(self):
        self.daemon._handle_command({"cmd": "session", "action": "start", "focus": 50})
        self.spend(600)
        self.idle()
        self.spend(300)
        status = self.daemon.coach.status(self.now)
        self.assertEqual((status["leftSec"], status["paused"]), (50 * 60 - 420, "away"))
        stored = self.daemon.store.conn.execute("SELECT focus_sec FROM coach_sessions").fetchone()[0]
        self.assertEqual((stored, self.today()["workSec"]), (420.0, 420))

    def test_leisure_in_a_session_is_taken_back_by_kind(self):
        self.daemon._handle_command({"cmd": "session", "action": "start", "focus": 50})
        self.spend(600)
        self.show("steam", "Steam")
        self.daemon._coach_tick(self.now)
        self.spend(100)
        self.idle()  # last input 80 seconds before the game window came up
        self.spend(60)
        self.assertEqual((self.daemon.coach.done_sec, self.daemon.coach.drift_sec), (520.0, 0.0))

    def test_a_restart_does_not_judge_older_time(self):
        self.spend(600)
        self.daemon._flush_span(self.now)
        self.daemon._watched_from = self.now
        self.daemon._handle_command({"cmd": "input", "idle": True, "lastInput": self.now - 500})
        self.spend(60)
        self.assertEqual((self.today()["workSec"], self.today()["afkSec"]), (600, 60))

    def test_lock_is_seen_when_the_focus_goes(self):
        self.spend(60)
        self.seen = desktop(window(), locked=True)
        self.daemon._handle_hypr_line("activewindow>>,", now_ts=self.now)
        self.assertEqual(self.daemon.presence.next_look(self.now), presence.LOCK_SEC)
        self.spend(120)
        self.assertEqual((self.today()["workSec"], self.today()["afkSec"]), (70, 110))

    def test_a_lock_before_the_idle_signal_is_dated_back_later(self):
        self.daemon._handle_command({"cmd": "session", "action": "start", "focus": 50})
        self.spend(600)
        self.spend(300)  # nobody there; then the screen locks by itself
        self.seen = desktop(window(), locked=True)
        self.daemon._handle_hypr_line("activewindow>>,", now_ts=self.now)
        self.spend(300)
        self.daemon._handle_command({"cmd": "input", "idle": True, "lastInput": self.now - 600})
        self.spend(60)
        self.assertEqual((self.today()["workSec"], self.today()["afkSec"]), (600, 660))
        self.assertEqual(self.daemon.coach.done_sec, 600.0)

    def test_switched_off_looks_at_nothing(self):
        with mock.patch.object(self.daemon, "_disconnect_hyprland"):
            self.daemon._handle_command({"cmd": "power", "on": False})
        self.idle()
        self.spend(60)
        self.assertFalse(self.daemon.is_afk)


class TestSettings(unittest.TestCase):
    def test_defaults_and_cleaning(self):
        self.assertEqual(clean_presence(None), SETTINGS)
        self.assertEqual(clean_presence({"detectWatching": "no", "maxWatchMinutes": -4}), {"detectWatching": True, "maxWatchMinutes": 0})
        self.assertEqual(clean_presence({"detectWatching": False, "maxWatchMinutes": 1e9})["maxWatchMinutes"], 1440)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"afkTimeoutSeconds": 60}))
            self.assertEqual(ensure_config(path)["presence"], SETTINGS)
            path.write_text(json.dumps({"presence": {"maxWatchMinutes": 30}}))
            self.assertEqual(ensure_config(path)["presence"], {"detectWatching": True, "maxWatchMinutes": 30})


if __name__ == "__main__":
    unittest.main()
