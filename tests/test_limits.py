"""Limits that close windows, tried on a pretend desktop: nobody loses a window without having been told."""

from __future__ import annotations

import datetime as dt
import random
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from desk import Desk, focusguard_core  # noqa: E402

GAMES = {"id": "g", "name": "Games", "pattern": "^steam$", "dailyMinutes": 10}
GAMING = {"id": "g", "name": "Games", "matchType": "category", "pattern": "^Chill > Gaming$", "dailyMinutes": 10}
# Ten minutes to begin with, and a minute more for every three of work.
BANK = {"enabled": True, "mode": "ratio", "dailyBasePlayMinutes": 10, "earnMinutesPerWorkHour": 20, "dailyMaxPlayMinutes": 600}
BY_BANK = {**GAMES, "dailyMinutes": 0, "usePlayBank": True}


class LimitCase(unittest.TestCase):
    def told_before(self, desk: Desk, close: float, since: float, limit: str = "Games") -> list:
        """The notices about this limit from a moment on, up to a close. There has to be one."""
        notes = [e for e in desk.said(limit, since) if e.at < close]
        self.assertTrue(notes, f"closed at {close} with nothing said since {since}: {desk.events}")
        return notes

    def assertNear(self, seconds: float, wanted: float) -> None:
        self.assertAlmostEqual(seconds, wanted, delta=5.0)


class TestTheRightWindow(LimitCase):
    """Once a window has closed, the next one comes to the front before the daemon counts it as in use."""

    def closed(self, desk: Desk) -> list:
        return [e.text for e in desk.events if e.kind == "close"]

    def test_the_window_behind_a_closed_one_is_left_alone(self) -> None:
        for limit in (GAMES, {**GAMES, "mode": "block"}):
            with self.subTest(limit.get("mode")), Desk(limit) as desk:
                desk.use("editor", "Unsaved work", 30).use("steam", seconds=700)
                self.assertEqual(self.closed(desk), ["steam"])
                self.assertEqual(desk.front["name"], "editor")

    def test_nor_is_another_window_of_the_same_app(self) -> None:
        with Desk({**GAMES, "matchType": "title", "pattern": "reddit"}) as desk:
            desk.use("brave", "Unsaved form", 30, name="form").use("brave", "Pictures : reddit", 700, name="reddit")
            self.assertEqual(self.closed(desk), ["reddit"])

    def test_nor_the_window_behind_one_the_user_closes(self) -> None:
        with Desk(GAMES, warningsMinutes=[]) as desk:
            desk.use("editor", "Unsaved work", 30).use("steam", seconds=610)
            self.assertIn("closes in 5 min", desk.said()[-1].text)
            desk.close().wait(400)
            self.assertEqual(self.closed(desk), [])
            desk.use("steam", seconds=5)
            self.assertEqual(self.closed(desk), ["steam"])


    ORDERS = {
        "closed first": ("closewindow>>{gone}", "activewindow>>{app},{title}", "activewindowv2>>{address}"),
        "closed between": ("activewindow>>{app},{title}", "closewindow>>{gone}", "activewindowv2>>{address}"),
        "closed last": ("activewindow>>{app},{title}", "activewindowv2>>{address}", "closewindow>>{gone}"),
    }

    def test_whatever_order_the_desktop_tells_it_in(self) -> None:
        for dwell in (0, 3):
            for order, lines in self.ORDERS.items():
                for ticks in (True, False):  # the daemon may wake up after each line, or after all of them
                    with self.subTest(dwell=dwell, order=order, ticks=ticks), Desk(GAMES, minDwellSeconds=dwell) as desk:
                        desk.use("editor", "Unsaved work", 5).use("steam", seconds=610 - 15)
                        gone = desk.windows.pop()["address"]  # it closes by itself, with seconds left
                        for line in lines:
                            desk.now += 0.01
                            desk.daemon._handle_hypr_line(line.format(gone=gone, **desk.front), desk.now)
                            if ticks:
                                desk.tick()
                        desk.now += 60  # and is used up, had it still been in front
                        desk.tick()
                        desk.wait(10)
                        self.assertEqual(self.closed(desk), [])
                        self.assertEqual((desk.daemon.active_app, desk.daemon.active_address), ("editor", desk.front["address"]))

    def test_another_window_just_like_the_closed_one_is_still_followed(self) -> None:
        for dwell in (0, 3):
            for order, lines in self.ORDERS.items():
                with self.subTest(dwell=dwell, order=order), Desk({**GAMES, "dailyMinutes": 600}, minDwellSeconds=dwell) as desk:
                    desk.use("steam", "Level 1", 60, name="one").use("steam", "Level 1", 60, name="two")
                    gone = desk.windows.pop()["address"]
                    for line in lines:
                        desk.daemon._handle_hypr_line(line.format(gone=gone, **desk.front), desk.now)
                        desk.tick()
                    desk.wait(300)
                    self.assertEqual((desk.daemon.active_app, desk.daemon.active_address), ("steam", desk.front["address"]))
                    self.assertNear(36000 - desk.left(), 420)

    def test_a_process_is_not_a_window(self) -> None:
        with Desk(GAMES) as desk:
            desk.use("editor", "Unsaved work", 30).use("steam", seconds=590)
            daemon = desk.daemon
            daemon.active_address, daemon.active_pid = "", 4242
            desk.windows.reverse()  # by now another window is in front
            with mock.patch.object(desk.mod, "_close_window", return_value=True) as close:
                desk.now += 100
                daemon._evaluate_limits(desk.now)
                close.assert_not_called()


class TestTimeGivenBack(LimitCase):
    """A warning is about the time there was. Time given back since needs one of its own."""

    def test_a_little_earned_back_is_warned_about_again(self) -> None:
        for earned in (8, 30, 90, 118):
            with self.subTest(earned=earned), Desk(BY_BANK, playBank=BANK) as desk:
                desk.use("steam", seconds=560)
                self.assertEqual([e.text for e in desk.said()], ["Games: 5m remaining", "Games: 1m remaining"])
                desk.use("code", seconds=earned * 3)
                back = desk.at
                desk.use("steam", seconds=400)
                close = desk.closed()[0]
                self.assertEqual(len(self.told_before(desk, close, back)), 1, "once is enough")
                self.assertNear(close - back, 40 + earned)

    def test_a_warning_seconds_before_says_seconds(self) -> None:
        with Desk(BY_BANK, playBank=BANK) as desk:
            desk.use("steam", seconds=605).use("code", seconds=75).use("steam", seconds=60)
            self.assertRegex(desk.said()[-2].text, r"^Games is nearly used up. This window closes in 2\d seconds")

    def test_leaving_and_coming_back_is_no_reason_to_warn_again(self) -> None:
        with Desk(GAMES) as desk:
            desk.use("steam", seconds=560)
            for _ in range(5):
                desk.use("code", seconds=60).use("steam", seconds=5)
            desk.wait(30)
            self.assertEqual(len(desk.said()), 3, "at five minutes, at one, and when it closes")
            self.assertEqual(len(desk.closed()), 1)


class TestWarningsOff(LimitCase):
    def test_every_close_is_announced(self) -> None:
        with Desk(GAMES, warningsMinutes=[]) as desk:
            for more in (0, 10, 6, 20):  # five of these minutes were used while it waited
                desk.edit(lambda cfg, more=more: cfg["limits"][0].update(dailyMinutes=cfg["limits"][0]["dailyMinutes"] + more))
                began, left = desk.at, desk.left()
                desk.use("steam", seconds=left + 5)
                self.assertEqual(desk.closed(since=began), [], more)
                self.assertEqual([e.text for e in desk.said(since=began)], ["Games is used up. This window closes in 5 min, so save your work."])
                desk.wait(310)
                self.assertNear(desk.closed(since=began)[0], began + left + 300)

    def test_earning_a_little_at_a_time_buys_nothing_extra(self) -> None:
        for warnings in ([], [5, 1]):
            with self.subTest(warnings=warnings), Desk(BY_BANK, playBank=BANK, warningsMinutes=warnings) as desk:
                desk.use("steam", seconds=950)
                for work in (10, 30, 100, 700, 20, 300, 1000, 5, 5, 5):
                    desk.use("code", seconds=work).use("steam", seconds=400)
                    _, bank = desk.daemon._today_summary_with_live(desk.now)
                    self.assertLess(bank["used_sec"] - bank["earned_sec"], 305 if not warnings else 5)
                self.assertGreater(len(desk.closed()), 6)


class TestMidnight(LimitCase):
    def test_a_short_limit_warns_again_after_midnight(self) -> None:
        for minutes in (0.5, 1, 2):
            for warnings in ([5, 1], [1], []):
                with self.subTest(minutes=minutes, warnings=warnings), Desk({**GAMES, "dailyMinutes": minutes}, start="23:55", warningsMinutes=warnings) as desk:
                    desk.use("editor", seconds=300 - minutes * 60 + 15)
                    desk.use("steam", seconds=900)
                    self.told_before(desk, desk.closed()[0], 300)
                    self.assertGreater(desk.closed()[0], 300 + minutes * 60 - 5)


class TestSeveralLimits(LimitCase):
    REMINDER = {"id": "r", "name": "Break", "pattern": "^steam$", "dailyMinutes": 2, "mode": "remind", "action": "notify"}

    def test_a_used_up_reminder_does_not_hide_the_warnings_of_a_limit_that_closes(self) -> None:
        for limits in ((self.REMINDER, GAMES), (GAMES, self.REMINDER), ({**self.REMINDER, "mode": "block"}, GAMES)):
            with self.subTest(limits=[x["name"] for x in limits]), Desk(*limits) as desk:
                desk.use("steam", seconds=1000)
                self.assertEqual([e.text for e in desk.said("Games")][:2], ["Games: 5m remaining", "Games: 1m remaining"])
                self.assertNear(desk.closed()[0], 600)
                desk.edit(lambda cfg: next(x for x in cfg["limits"] if x["id"] == "g").update(dailyMinutes=30))
                back = desk.at
                desk.use("steam", seconds=1300)
                self.told_before(desk, desk.closed(since=back)[0], back + 30)

    def test_the_reminder_still_reminds_while_the_other_is_about_to_close(self) -> None:
        with Desk({**self.REMINDER, "dailyMinutes": 7}, GAMES) as desk:
            desk.use("steam", seconds=590)
            self.assertIn("Break daily limit reached", [e.text for e in desk.said("Break")])
            self.assertEqual([e.text for e in desk.said("Games")], ["Games: 5m remaining", "Games: 1m remaining"])
            self.assertEqual(desk.daemon.last_alert["ruleName"], "Games")


class TestAppSessions(LimitCase):
    LIMITS = {
        "timer": GAMING,
        "activity": {**GAMING, "matchType": "group", "pattern": "playing"},
        "block": {**GAMING, "mode": "block"},
    }

    def session(self, desk: Desk, minutes: float = 20) -> None:
        """The limit is used up and has closed the game; then the game counts as something else for a while."""
        desk.use("editor", seconds=30).use("steam", seconds=700)
        self.assertTrue(desk.closed())
        desk.do("app_override", app="steam", group="neutral", minutes=minutes)

    def test_the_end_of_a_session_leaves_time_to_save(self) -> None:
        for kind, limit in self.LIMITS.items():
            with self.subTest(kind), Desk(limit) as desk:
                self.session(desk)
                began = desk.at
                desk.use("steam", seconds=1600)
                self.assertNear(self.told_before(desk, desk.closed(since=began)[0], began + 5)[0].at, began + 1200)
                self.assertNear(desk.closed(since=began)[0], began + 1500)
                again = desk.at
                desk.use("steam", seconds=30)
                self.assertNear(desk.closed(since=again)[0], again + 3)

    def test_it_may_end_behind_another_window_or_while_nobody_is_there(self) -> None:
        for kind, limit in self.LIMITS.items():
            for where in ("behind", "away", "restarted", "killed", "cancelled"):
                with self.subTest(kind, where=where), Desk(limit) as desk:
                    self.session(desk)
                    began = desk.at
                    desk.use("steam", seconds=1100)
                    if where == "behind":
                        desk.use("editor", seconds=600)
                    elif where == "away":
                        desk.leave(600)
                    elif where == "cancelled":
                        desk.use("editor").do("app_override", app="steam", group="auto")
                    else:
                        desk.use("editor", seconds=70).wait(20)
                        desk.restart(gap=100, killed=where == "killed")
                    self.assertEqual(desk.closed(since=began), [])
                    back = desk.at
                    desk.use("steam", seconds=290)
                    self.assertEqual(desk.closed(since=began), [])
                    self.assertIn("closes in 5 min", desk.said("Games", back)[0].text)
                    desk.wait(20)
                    self.assertEqual(len(desk.closed(since=began)), 1)

    def test_a_session_that_made_no_difference_buys_nothing(self) -> None:
        with Desk(GAMES) as desk:  # a limit on the app itself
            self.session(desk, minutes=1)
            began = desk.at
            desk.use("editor", seconds=100).use("steam", seconds=30)
            self.assertNear(desk.closed(since=began)[0], began + 103)


    def test_the_end_of_a_focus_session_leaves_time_to_save(self) -> None:
        """A page nobody is sure about counts as focus during one."""
        video, page = {**GAMING, "matchType": "category", "pattern": "^Chill > Video$"}, "Zxqv blorp - YouTube"
        for mode in ("timer", "block"):
            for behind in (False, True):
                with self.subTest(mode, behind=behind), Desk({**video, "mode": mode}) as desk:
                    desk.use("code", seconds=30).use("brave", page, 700)
                    self.assertTrue(desk.closed())
                    desk.use("code").do("session", action="start", focus=20)
                    began = desk.at
                    desk.use("brave", page, 1100)
                    if behind:
                        desk.use("code", seconds=300).use("brave")
                    self.assertEqual(desk.daemon.coach.phase, "focus" if not behind else "break")
                    desk.wait(280 if behind else 385)
                    self.assertEqual(desk.closed(since=began), [])
                    self.assertIn("closes in 5 min", desk.said(since=began)[0].text)
                    desk.wait(30)
                    self.assertEqual(len(desk.closed(since=began)), 1)


class TestLimitsWithoutAnId(LimitCase):
    BLOCK = {"name": "No games", "matchType": "group", "pattern": "playing", "mode": "block"}

    def removal(self, desk: Desk) -> None:
        """A film counts as watching, until that label is removed and its time counts as playing."""
        desk.use("mpv", "Film", 10).do("override", group="watching").wait(10)
        desk.edit(lambda cfg: focusguard_core.edit_labels(cfg, {"op": "remove", "key": "watching", "into": "playing"}))
        self.assertIn("closes in 5 min", desk.said()[-1].text)

    def test_a_block_renamed_during_its_wait_still_waits(self) -> None:
        for how in ("reload", "restart"):
            with self.subTest(how), Desk(self.BLOCK) as desk:
                self.removal(desk)
                desk.wait(60)
                desk.edit(lambda cfg: cfg["limits"][0].update(name="Not now"), reload=how == "reload")
                if how == "restart":
                    desk.restart()
                desk.wait(200)
                self.assertEqual(desk.closed(), [])
                desk.wait(60)
                self.assertNear(desk.closed()[0], 320)

    def test_a_wait_saved_under_the_old_name_is_kept(self) -> None:
        with Desk(self.BLOCK) as desk:
            self.removal(desk)
            daemon = desk.daemon
            daemon.label_from["No games"] = daemon.label_from.pop("block:group:playing")  # as 1.8.1 saved it
            desk.restart()
            desk.wait(200)
            self.assertEqual(desk.closed(), [])

    def test_limits_that_look_alike_each_speak_for_themselves(self) -> None:
        day, evening = {"start": "09:00", "end": "17:00"}, {"start": "17:00", "end": "23:00"}
        for ids in ({}, {"id": "g"}):
            with self.subTest(ids=ids), Desk(
                {**ids, **self.LIMIT, "schedule": day}, {**ids, **self.LIMIT, "schedule": evening}, start="16:30"
            ) as desk:
                desk.use("steam", seconds=700)
                self.assertNear(desk.closed()[0], 600)
                desk.use("editor", seconds=1200)
                evening_at = desk.at
                desk.use("steam", seconds=290)
                self.assertEqual(desk.closed(since=evening_at), [], "nothing was said about the limit for the evening")
                self.assertIn("closes in 5 min", desk.said(since=evening_at)[0].text)
                desk.wait(20)
                self.assertEqual(len(desk.closed(since=evening_at)), 1)

    LIMIT = {"name": "Games", "pattern": "^steam$", "dailyMinutes": 10}


if __name__ == "__main__":
    unittest.main()
