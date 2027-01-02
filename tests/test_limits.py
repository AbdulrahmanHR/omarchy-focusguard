"""Limits that close windows, tried on a pretend desktop: nobody loses a window without having been told."""

from __future__ import annotations

import datetime as dt
import json
import random
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from desk import Desk, focusguard_core, load_daemon  # noqa: E402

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

    def test_the_two_lines_about_a_window_read_apart(self) -> None:
        """Between them nobody knows which window it is, so nothing is closed, and nothing said."""
        with Desk({**GAMES, "mode": "block", "schedule": {"start": "18:01", "end": "23:00"}}, minDwellSeconds=0) as desk:
            desk.use("steam", seconds=30).use("editor", seconds=60)
            desk.daemon.hypr_sock = mock.Mock()
            game = desk.windows[0]
            desk.windows.reverse()
            for line in ("activewindow>>steam,Steam", f"activewindowv2>>{game['address']}"):
                desk.daemon._handle_hypr_line(line, desk.now)
                desk.tick()
                self.assertEqual(desk.closed(), [])
            self.assertEqual([e.text for e in desk.said()], ["Games is blocked now. This window closes in 5 min, so save your work."])
            desk.daemon.hypr_sock = None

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
        for earned in (15, 30, 90, 118):
            with self.subTest(earned=earned), Desk(BY_BANK, playBank=BANK) as desk:
                desk.use("steam", seconds=560)
                self.assertEqual([e.text for e in desk.said()], ["Games: 5m remaining", "Games: 1m remaining"])
                desk.use("code", seconds=earned * 3)
                back = desk.at
                desk.use("steam", seconds=400)
                close = desk.closed()[0]
                self.assertEqual(len(self.told_before(desk, close, back)), 1, "once is enough")
                self.assertNear(close - back, 40 + earned)

    def test_a_warning_that_comes_too_late_leaves_time_to_save(self) -> None:
        """Back with fourteen seconds left, "1m remaining" would be the last thing to see."""
        for warnings in ([5, 1], [1], [0.2], [30]):
            with self.subTest(warnings=warnings), Desk(BY_BANK, playBank=BANK, warningsMinutes=warnings) as desk:
                desk.use("steam", seconds=605).use("code", seconds=60)
                back = desk.at
                desk.use("steam", seconds=400)
                notes = self.told_before(desk, desk.closed()[-1], back)
                self.assertEqual([e.text for e in notes], ["Games is nearly used up. This window closes in 5 min, so save your work."])
                self.assertNear(desk.closed()[-1], back + 303)

    def test_a_bank_that_fills_up_is_not_worth_a_warning(self) -> None:
        """A limit on a browser: its pages for work fill up the bank, the others use it."""
        with Desk({**BY_BANK, "pattern": "^brave$"}, playBank=BANK) as desk:
            desk.use("brave", "Zxqv blorp - YouTube", 580)
            back = desk.at
            desk.use("brave", "Python Tutorial for Beginners", 200)
            self.assertEqual((desk.said(since=back), desk.closed()), ([], []))
            again = desk.at
            desk.use("brave", "Zxqv blorp - YouTube", 200)
            self.assertEqual(len(self.told_before(desk, desk.closed()[0], again)), 1)

    def test_a_window_that_counts_as_work_waits_too(self) -> None:
        """The bank is empty, and this app is under the limit whatever it is used for."""
        with Desk({**BY_BANK, "pattern": "^(steam|brave)$"}, playBank=BANK, warningsMinutes=[]) as desk:
            desk.use("steam", seconds=605)
            self.assertIn("closes in 5 min", desk.said()[-1].text)
            desk.use("brave", "Python Tutorial for Beginners", 200)
            self.assertEqual(desk.closed(), [])

    def test_seconds_that_come_back_are_not_announced(self) -> None:
        with Desk(BY_BANK, playBank=BANK) as desk:
            desk.use("steam", seconds=700)
            told = len(desk.said())
            desk.use("code", seconds=17).use("steam", seconds=10)
            self.assertNotIn("1m remaining", [e.text for e in desk.said()[told:]])

    def test_what_was_earned_back_and_spent_elsewhere_is_no_surprise(self) -> None:
        with Desk(BY_BANK, playBank=BANK) as desk:
            desk.use("steam", seconds=605).use("code", seconds=1800).use("mpv", "Film", 700)
            back = desk.at
            desk.use("steam", seconds=290)
            self.assertEqual(desk.closed(since=back), [])
            self.assertIn("closes in 5 min", desk.said("Games", back)[0].text)
            desk.wait(20)
            self.assertEqual(len(desk.closed(since=back)), 1)

    def test_what_a_label_takes_does_not_undo_what_was_given_back(self) -> None:
        with Desk(BY_BANK, playBank=BANK) as desk:
            desk.use("zxqv", "Zxqv blorp", 900).use("steam", seconds=605)
            desk.use("code", seconds=1200).use("mpv", "Film", 500)  # earned back, and used up by a film
            desk.use("zxqv", seconds=5).do("override", group="play").use("code")  # a quarter of an hour more, by a label
            back = desk.at
            desk.use("steam", seconds=290)
            self.assertEqual(desk.closed(since=back), [])
            self.assertIn("closes in 5 min", desk.said(since=back)[0].text)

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
                    self.assertLess(bank["used_sec"] - bank["earned_sec"], 305)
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


    def test_a_second_limit_running_out_does_not_put_off_the_first(self) -> None:
        for warnings in ([5, 1], [1]):
            with self.subTest(warnings=warnings), Desk(
                GAMES, {**GAMES, "id": "s", "name": "Second", "pattern": "steam", "dailyMinutes": 0.1}, warningsMinutes=warnings
            ) as desk:
                desk.edit(lambda cfg: cfg["limits"][1].update(dailyMinutes=600))
                desk.use("steam", seconds=420)  # the first said five minutes at 300
                desk.edit(lambda cfg: cfg["limits"][1].update(dailyMinutes=7.5)).wait(400)
                self.assertNear(desk.closed()[0], 600)
                self.told_before(desk, desk.closed()[0], 0)

    def test_a_window_that_does_not_close_keeps_what_the_other_limit_owes_it(self) -> None:
        """The first one asks it to close, in vain. That is no notice about the second."""
        block = {**GAMES, "id": "b", "name": "Block", "mode": "block", "enabled": False}
        with Desk(GAMES, block) as desk:
            desk.use("steam", seconds=550).do("toggle_rule", ruleId="b").wait(30)
            self.assertEqual(desk.said("Block"), [])  # the other one closes it first
            desk.asks_first = True
            desk.wait(23).do("toggle_rule", ruleId="g").wait(5)
            asked = [e.limit for e in desk.events if e.kind == "asked"]
            self.assertEqual(set(asked), {"Games"})
            self.assertIn("closes in 5 min", desk.said("Block")[0].text)
            desk.wait(280)
            self.assertEqual([e.limit for e in desk.events if e.kind == "asked"], asked)

    def test_one_name_for_two_limits(self) -> None:
        """What one of them said is not said for the other."""
        with Desk(GAMES, {**GAMES, "id": "o", "pattern": "^other$", "dailyMinutes": 5}, warningsMinutes=[]) as desk:
            desk.use("steam", seconds=950)
            self.assertNear(desk.closed()[0], 900)
            opened = desk.at
            desk.use("other", seconds=700)
            self.assertNear(desk.closed(since=opened)[0], opened + 600)
            self.assertIn("closes in 5 min", desk.said(since=opened)[0].text)


class TestOnceADay(LimitCase):
    """With "limitRepeatMinutes": 0, a limit that only reminds says once a day that it is used up."""

    LIMIT = {"id": "g", "name": "Games", "pattern": "^steam$", "mode": "remind", "action": "notify", "dailyMinutes": 10}

    def used_up(self, desk: Desk) -> int:
        return len([e for e in desk.said("Games") if "reached" in e.text])

    def test_more_minutes_are_used_up_again(self) -> None:
        for minutes, told in ((30, 2), (12, 1), (8, 1), (10, 1)):  # at 15 minutes, only the first gives any time
            with self.subTest(minutes=minutes), Desk(self.LIMIT, limitRepeatMinutes=0) as desk:
                desk.use("steam", seconds=15 * 60)
                self.assertEqual(self.used_up(desk), 1)
                desk.edit(lambda cfg: cfg["limits"][0].update(dailyMinutes=minutes)).wait(40 * 60)
                self.assertEqual(self.used_up(desk), told)

    def test_a_larger_chill_bank_is_used_up_again(self) -> None:
        limit = {**self.LIMIT, "matchType": "group", "pattern": "play", "dailyMinutes": 0, "usePlayBank": True}
        for minutes, told in ((40, 2), (15, 1)):
            with self.subTest(minutes=minutes), Desk(limit, limitRepeatMinutes=0) as desk:
                desk.edit(lambda cfg: cfg["playBank"].update(dailyBasePlayMinutes=15))
                desk.use("steam", seconds=20 * 60)
                self.assertEqual(self.used_up(desk), 1)
                desk.edit(lambda cfg: cfg["playBank"].update(dailyBasePlayMinutes=minutes)).wait(60 * 60)
                self.assertEqual(self.used_up(desk), told)

    def test_more_time_that_is_not_used_does_not_repeat_it(self) -> None:
        for repeat in (0, 10):
            with self.subTest(repeat=repeat), Desk(self.LIMIT, limitRepeatMinutes=repeat) as desk:
                desk.use("steam", seconds=15 * 60)
                for _ in range(5):
                    desk.edit(lambda cfg: cfg["limits"][0].update(dailyMinutes=30)).edit(lambda cfg: cfg["limits"][0].update(dailyMinutes=10))
                self.assertEqual(self.used_up(desk), 1)
                self.assertEqual(self.used_up(desk.wait(4 * 60)), 1)

    def test_more_time_changes_nothing_when_it_repeats_anyway(self) -> None:
        with Desk(self.LIMIT, limitRepeatMinutes=10) as desk:
            desk.use("steam", seconds=601).edit(lambda cfg: cfg["limits"][0].update(dailyMinutes=12)).wait(20 * 60)
            self.assertEqual([round(e.at / 60) for e in desk.said("Games") if "reached" in e.text], [10, 20, 30])

    def test_more_time_is_remembered_after_a_crash_and_without_an_id(self) -> None:
        with Desk(self.LIMIT, limitRepeatMinutes=0) as desk:
            desk.use("steam", seconds=15 * 60).edit(lambda cfg: cfg["limits"][0].update(dailyMinutes=30))
            desk.restart(killed=True)
            self.assertEqual(self.used_up(desk.wait(40 * 60)), 2)
        with Desk({k: v for k, v in self.LIMIT.items() if k != "id"}, limitRepeatMinutes=0) as desk:
            desk.use("steam", seconds=15 * 60).edit(lambda cfg: cfg["limits"][0].update(dailyMinutes=30, pattern="^steam"))
            self.assertEqual(self.used_up(desk.wait(40 * 60)), 2)

    def test_more_time_is_remembered_while_the_computer_is_off(self) -> None:
        with Desk(self.LIMIT, limitRepeatMinutes=0) as desk:
            desk.use("steam", seconds=15 * 60).edit(lambda cfg: cfg["limits"][0].update(dailyMinutes=30))
            desk.restart(gap=45 * 60)
            self.assertEqual(self.used_up(desk.wait(40 * 60)), 2)

    def test_a_used_up_limit_that_becomes_a_block_with_odd_minutes(self) -> None:
        for minutes in ("x", [1], None):
            with self.subTest(minutes=minutes), Desk(self.LIMIT, limitRepeatMinutes=0) as desk:
                desk.use("steam", seconds=15 * 60).edit(lambda cfg: cfg["limits"][0].update(mode="block", dailyMinutes=minutes))
                desk.wait(60).edit(lambda cfg: cfg["limits"][0].update(mode="remind", dailyMinutes=30)).wait(60)

    def test_a_busy_database_does_not_stop_it(self) -> None:
        with Desk(self.LIMIT, limitRepeatMinutes=0) as desk:
            desk.use("steam", seconds=590)
            desk.daemon.store.conn.execute("PRAGMA busy_timeout=20")
            other = sqlite3.connect(desk.dir / "activity.db", isolation_level=None)
            self.addCleanup(other.close)
            other.execute("BEGIN IMMEDIATE")
            desk.daemon._save_timers(desk.now)
            other.execute("CREATE TABLE written (x)")
            other.execute("COMMIT")
            self.assertEqual(self.used_up(desk.wait(600)), 1)

    def test_other_changes_do_not_repeat_it(self) -> None:
        with Desk(self.LIMIT, limitRepeatMinutes=0) as desk:
            desk.use("steam", seconds=15 * 60)
            desk.edit(lambda cfg: cfg["limits"][0].update(name="Games")).edit(lambda cfg: cfg.update(minDwellSeconds=2))
            self.assertEqual(self.used_up(desk.wait(60 * 60)), 1)

    def test_a_crash_right_after_it_does_not_repeat_it(self) -> None:
        for seconds in (0, 2, 8, 30):
            with self.subTest(seconds=seconds), Desk(self.LIMIT, limitRepeatMinutes=0) as desk:
                desk.use("steam", seconds=600)
                while not self.used_up(desk):
                    desk.wait(0.5)
                desk.wait(seconds).restart(killed=True)
                self.assertEqual(self.used_up(desk.wait(300)), 1)


class TestTheClockIsSet(LimitCase):
    BLOCK = {**GAMING, "mode": "block", "enabled": False}

    def back(self, desk: Desk, seconds: float) -> None:
        desk.now -= seconds
        desk.began -= seconds
        desk.tick()

    def test_back_during_the_wait(self) -> None:
        """What is left of five minutes does not become an hour."""
        with Desk(self.BLOCK, start="21:00") as desk:
            desk.use("steam", seconds=20).do("toggle_rule", ruleId="g").wait(100)
            self.back(desk, 3600)
            desk.wait(190)
            self.assertEqual(desk.closed(), [])
            desk.wait(20)
            self.assertEqual(len(desk.closed()), 1)

    def test_back_after_the_limit_was_heard_of(self) -> None:
        """What was said a minute ago was still said a minute ago, and half an hour is half an hour."""
        for wait, minutes in ((60, 1), (1900, 5)):
            with self.subTest(wait=wait), Desk(self.BLOCK, start="21:00") as desk:
                desk.use("steam", seconds=20).do("toggle_rule", ruleId="g").wait(400)
                self.assertEqual(len(desk.closed()), 1)
                desk.do("toggle_rule", ruleId="g").use("steam", seconds=20).use("code", seconds=5)
                self.back(desk, 7200)
                desk.wait(wait).do("toggle_rule", ruleId="g")
                back = desk.at
                desk.use("steam", seconds=minutes * 60)
                self.assertEqual(desk.closed(since=back), [])
                self.assertIn(f"closes in {minutes} min", desk.said(since=back)[0].text)
                desk.wait(10)
                self.assertEqual(len(desk.closed(since=back)), 1)


class TestALimitThatChanges(LimitCase):
    """What the user was told counts for the windows the limit covered then, and for half an hour if it was changed since."""

    def used_up(self, desk: Desk) -> None:
        desk.use("mpv", "Film", 700).use("steam", seconds=605).use("code", seconds=60)
        self.assertEqual(len(desk.closed()), 1)

    def test_it_covers_another_app_from_now_on(self) -> None:
        """Also one that was put in its place by hand, and a window that is only opened later."""
        for name, change in {
            "another pattern": lambda cfg: cfg["limits"][0].update(pattern="^mpv$", name="Films"),
            "both": lambda cfg: cfg["limits"][0].update(pattern="^(steam|mpv)$", name="Films"),
            "another in its place": lambda cfg: cfg.update(limits=[{**cfg["limits"][0], "id": "f", "pattern": "^mpv$", "name": "Films"}]),
        }.items():
            for later in (0, 2400):
                for window in ("mpv", "new"):
                    with self.subTest(name, later=later, window=window), Desk(GAMES) as desk:
                        self.used_up(desk)
                        desk.edit(change).wait(later)
                        opened = desk.at
                        desk.use("mpv", "Another film", 290, name=window)
                        self.assertEqual(desk.closed(since=opened), [])
                        self.assertIn("closes in 5 min", desk.said("Films", opened)[0].text)
                        desk.wait(20)
                        self.assertEqual(len(desk.closed("Films", opened)), 1)

    def test_what_it_covered_before_and_still_does_keeps_its_wait(self) -> None:
        with Desk(GAMES, warningsMinutes=[]) as desk:
            desk.use("steam", seconds=605)
            for n in range(12):
                desk.wait(20).edit(lambda cfg, n=n: cfg["limits"][0].update(pattern="^(steam|mpv)$" if n % 2 else "steam"))
            desk.wait(80)
            self.assertNear(desk.closed()[0], 900)
            for n in range(4):
                desk.edit(lambda cfg, n=n: cfg["limits"][0].update(pattern="^steam" if n % 2 else "steam"))
                opened = desk.at
                desk.use("steam", seconds=30)
                self.assertNear(desk.closed(since=opened)[0], opened + 3)

    def test_pointed_at_something_else_and_back(self) -> None:
        """What it covers again, it begins to close again."""
        both = {**GAMES, "pattern": "^(steam|lutris)$"}
        block = {"mode": "block", "dailyMinutes": 0}
        for name, limit, app, title, away in (
            ("one of two taken out", both, "lutris", "Dungeon", {"pattern": "^steam$"}),
            ("a title", {**GAMES, "matchType": "title", "pattern": "dungeon|maze"}, "brave", "Maze : a guide", {"pattern": "dungeon"}),
            ("all of it", {**GAMING, "usePlayBank": True}, "steam", "Dungeon", {"pattern": "^Chill > Video$"}),
            ("a block", {**both, **block}, "lutris", "Dungeon", {"pattern": "^steam$"}),
        ):
            back = {"pattern": limit["pattern"]}
            for later, opened_first in ((600, True), (600, False), (2400, True), (2400, False)):
                with self.subTest(name, later=later, opened_first=opened_first), Desk(limit, playBank=BANK) as desk:
                    desk.use("steam", "Dungeon", 605).use("discord", seconds=60)
                    self.assertEqual(len(desk.closed()), 1)
                    desk.edit(lambda cfg: cfg["limits"][0].update(away)).wait(5)
                    if opened_first:
                        desk.use(app, title, name="new")
                    desk.wait(later).edit(lambda cfg: cfg["limits"][0].update(back))
                    began = desk.at
                    if not opened_first and limit.get("mode") == "block":
                        desk.use(app, title, 5, name="new")
                        self.assertEqual(len(desk.closed(since=began)), 1, "a block closes what is opened")
                        continue
                    minutes = 1 if later == 600 else 5
                    desk.use(app, title, minutes * 60 - 5, name="new")
                    self.assertEqual(desk.closed(since=began), [])
                    self.assertIn(f"closes in {minutes} min", desk.said(since=began)[0].text)
                    desk.wait(15)
                    self.assertEqual(len(desk.closed(since=began)), 1)

    def test_it_is_said_once(self) -> None:
        """After a command the main loop looks again, by the time it was when it woke: a moment before the notice."""
        with Desk({**GAMES, "enabled": False}) as desk:
            desk.use("steam", seconds=900).do("toggle_rule", ruleId="g")
            desk.daemon._evaluate_limits(desk.now - 0.01)
            self.assertEqual(len(desk.said()), 1)

    def test_a_block_that_becomes_a_timer(self) -> None:
        with Desk({**GAMES, "mode": "block", "dailyMinutes": 0}) as desk:
            desk.use("code").use("steam", seconds=5)
            self.assertEqual(len(desk.closed()), 1)
            desk.wait(3000).do("set_rule_mode", ruleId="g", mode="timer").wait(600)
            opened = desk.at
            desk.use("steam", seconds=295)
            self.assertEqual(desk.closed(since=opened), [])
            self.assertIn("closes in 5 min", desk.said(since=opened)[0].text)
            desk.wait(20)
            self.assertEqual(len(desk.closed(since=opened)), 1)

    OFF_AND_ON = {
        "switched": (lambda desk: desk.do("toggle_rule", ruleId="g"),) * 2,
        "reminding": (lambda desk: desk.do("set_enforcement", mode="remind"), lambda desk: desk.do("set_enforcement", mode="enforce")),
        "taken out and put back": (lambda desk: desk.edit(lambda cfg: cfg.update(limits=[])), lambda desk: desk.edit(lambda cfg: cfg.update(limits=[
            {**GAMES, "enabled": True, "matchType": "app", "mode": "timer", "schedule": None, "usePlayBank": False, "action": "close"}]))),
        "more minutes and less": (lambda desk: desk.edit(lambda cfg: cfg["limits"][0].update(dailyMinutes=300)),
                                  lambda desk: desk.edit(lambda cfg: cfg["limits"][0].update(dailyMinutes=10))),
    }

    def test_on_again_with_the_window_open(self) -> None:
        for name, (off, on) in self.OFF_AND_ON.items():
            for away, minutes in ((1200, 1), (1900, 5)):
                if name == "more minutes and less":
                    minutes = 5  # there was time left again, and it was used
                with self.subTest(name, away=away), Desk(GAMES) as desk:
                    desk.use("steam", seconds=590)
                    off(desk).wait(away)
                    on(desk)
                    began = desk.at
                    desk.wait(minutes * 60 - 5)
                    self.assertEqual(desk.closed(), [])
                    self.assertIn(f"closes in {minutes} min", desk.said(since=began)[0].text)
                    desk.wait(10)
                    self.assertEqual(len(desk.closed()), 1)

    def test_on_again_and_again(self) -> None:
        """A minute in every half hour, whatever is done every fifty seconds."""
        for name, (off, on) in self.OFF_AND_ON.items():
            with self.subTest(name), Desk(GAMES) as desk:
                desk.use("steam", seconds=605)
                over = 0.0
                for _ in range(72):  # an hour
                    off(desk).wait(1)
                    on(desk)
                    opened = desk.at
                    desk.use("steam", seconds=49)
                    closed = desk.closed(since=opened)
                    over += (closed[0] if closed else desk.at) - opened
                self.assertLess(over, 72 * 4 + 3 * 60)

    def test_two_with_one_id(self) -> None:
        """One added and taken out again does not make the other forget what it said."""
        with Desk(GAMES) as desk:
            desk.use("steam", seconds=605)
            for n in range(6):
                desk.edit(lambda cfg, n=n: cfg["limits"].pop() if n % 2 else cfg["limits"].append({**cfg["limits"][0], "pattern": "^other$"}))
                opened = desk.at
                desk.use("steam", seconds=30)
                self.assertNear(desk.closed(since=opened)[0], opened + 3)

    def test_the_bank_is_used_up_by_something_else(self) -> None:
        """With the settings FocusGuard comes with: eleven minutes of a game, then a film, then the game again."""
        for film in (360, 2400):
            with self.subTest(film=film), Desk() as desk:
                desk.use("steam", seconds=661)
                self.assertEqual([e.text for e in desk.said()], ["Gaming Limit: 5m remaining"])
                desk.use("mpv", "Film", film)
                back = desk.at
                desk.use("steam", seconds=295)
                self.assertEqual(desk.closed(), [])
                self.assertIn("closes in 5 min", desk.said("Gaming Limit", back)[0].text)
                desk.wait(20)
                self.assertEqual(len(desk.closed()), 1)

    def test_a_glance_at_something_else_is_no_reason_to_wait(self) -> None:
        with Desk({**GAMING, "dailyMinutes": 0, "usePlayBank": True}, playBank=BANK) as desk:
            desk.use("steam", seconds=570).use("mpv", "Film", 20).use("steam", seconds=60)
            self.assertNear(desk.closed()[0], 600)


class TestTheSaveDialog(LimitCase):
    """ "Save changes?" in a window of its own is the last chance to save."""

    def test_it_gets_the_five_minutes(self) -> None:
        for limit in (GAMES, {**GAMES, "mode": "block", "schedule": {"start": "18:05", "end": "23:00"}}):
            with self.subTest(limit.get("mode")), Desk(limit, warningsMinutes=[]) as desk:
                desk.use("steam", "Unsaved", 600 if limit is GAMES else 300)
                desk.front["pid"] = 42
                desk.asks_first = True
                desk.wait(300)
                asked = [e for e in desk.events if e.kind == "asked"]
                self.assertEqual(len(asked), 1)
                desk._open("steam", "Save changes?", "dialog")["pid"] = 42
                desk.use("steam", name="dialog", seconds=290)
                self.assertEqual([e for e in desk.events if e.kind == "asked"], asked)
                self.assertIn("closes in 5 min", desk.said(since=asked[0].at + 1)[0].text)
                desk.wait(20)
                self.assertEqual(len([e for e in desk.events if e.kind == "asked"]) > 1, True)

    BLOCK = {**GAMES, "mode": "block", "schedule": {"start": "18:05", "end": "23:00"}}

    def unsaved(self, desk: Desk, *names: str) -> None:
        """These documents are open and not saved, and it is time for the last one to close."""
        for name in names:
            desk.use("steam", name=name, seconds=5)
            desk.front.update(pid=42, asks="Save changes?")
        while not desk.asked(names[-1]):
            desk.wait(5)

    def test_what_comes_of_it_gets_them_too(self) -> None:
        """ "Save as", and "Replace it?" above that."""
        for limit in (GAMES, self.BLOCK):
            for dwell in (3, 0):
                for order in ("then", "before", "above"):
                    with self.subTest(limit.get("mode"), dwell=dwell, order=order), Desk(limit, warningsMinutes=[], minDwellSeconds=dwell) as desk:
                        self.unsaved(desk, "doc")
                        document, asked = next(w for w in desk.windows if w["name"] == "doc"), len(desk.asked("doc"))
                        desk.wait(100)
                        if order == "then":
                            desk.close().wait(1)
                            asked += dwell == 0 and limit is self.BLOCK  # it was in front again
                        desk.dialog(document, "Save as", "as")
                        if order == "before":
                            desk._gone(next(w["address"] for w in desk.windows if w["name"] == "doc?"))
                        opened = desk.at
                        desk.wait(290)
                        self.assertEqual((desk.closed(), len(desk.asked("doc"))), ([], asked))
                        self.assertIn("closes in 5 min", desk.said(since=opened)[0].text)
                        desk.wait(20)
                        self.assertEqual(len(desk.asked("as")), 1)

    def test_each_document_asks(self) -> None:
        for limit in (GAMES, self.BLOCK):
            with self.subTest(limit.get("mode")), Desk(limit, warningsMinutes=[]) as desk:
                self.unsaved(desk, "one", "two")
                desk.wait(15).close().close()
                while not desk.asked("one"):
                    desk.wait(5)
                asked = desk.at
                desk.wait(280)
                self.assertEqual((desk.closed(), len(desk.asked("one"))), ([], 1))
                self.assertIn("closes in 5 min", desk.said(since=asked)[-1].text)

    def test_nobody_answers(self) -> None:
        """Three times five minutes, and then it is asked once a minute, for as long as they try."""
        for limit in (GAMES, self.BLOCK):
            with self.subTest(limit.get("mode")), Desk(limit, warningsMinutes=[]) as desk:
                self.unsaved(desk, "doc")
                began = desk.at
                desk.wait(7200)
                asked = desk.asked("doc", began)
                self.assertGreaterEqual(min(b - a for a, b in zip(asked, asked[1:])), 59)
                self.assertGreater(len(asked), 90)
                shown = [closed - max(at for at in asked if at < closed) for closed in desk.asked("doc?", began)]
                self.assertEqual([seconds > 200 for seconds in shown[:4]], [True, True, True, False])
                self.assertLess(sum(shown), 15 * 60 + 5 * len(shown))
                self.assertLess(max(shown[3:]), 5)

    def test_a_window_that_ignores_it_is_asked_once_a_minute(self) -> None:
        with Desk(GAMES) as desk:
            desk.use("code").use("steam", seconds=590)
            desk.asks_first = True
            for _ in range(60):
                desk.wait(5).use("code", seconds=5).use("steam")
            asked = desk.asked("steam")
            self.assertGreaterEqual(min(b - a for a, b in zip(asked, asked[1:])), 59)
            self.assertGreater(len(asked), 7)

    def test_opening_it_again_and_again(self) -> None:
        """It closes at once: the window that was asked to close is gone, and no dialog can come of it."""
        for limit in (GAMES, self.BLOCK):
            with self.subTest(limit.get("mode")), Desk(limit, warningsMinutes=[]) as desk:
                self.unsaved(desk, "doc")
                desk.wait(20).close().close()
                began, over = desk.at, 0.0
                for n in range(100):
                    opened = desk.at
                    desk._open("steam", "Again", f"n{n}")["pid"] = 42
                    desk.use("steam", name=f"n{n}", seconds=10)
                    over += min([*desk.closed(since=opened), desk.at]) - opened
                self.assertLess(over, 100 * 4 + (0 if limit is self.BLOCK else 300))  # a used-up limit has just said "in 5 min"

    def test_a_window_opened_after_the_other_has_closed_is_no_dialog(self) -> None:
        with Desk(GAMES) as desk:
            desk.use("code", seconds=5).use("steam", seconds=590)
            desk.front["pid"] = 42
            desk.wait(20)
            self.assertEqual(len(desk.closed()), 1)
            desk._open("steam", "Again")["pid"] = 42
            opened = desk.at
            desk.use("steam", seconds=5)
            self.assertNear(desk.closed(since=opened)[0], opened + 3)

    def test_another_process_or_a_window_that_was_there_is_no_dialog(self) -> None:
        for pid, before in ((43, False), (42, True)):
            with self.subTest(pid=pid, before=before), Desk(GAMES) as desk:
                if before:
                    desk.use("steam", "Lobby", 10, name="second")
                    desk.front["pid"] = pid
                desk.use("steam", seconds=580)
                desk.front["pid"] = 42
                desk.asks_first = True
                desk.wait(20)
                if not before:
                    desk._open("steam", "Again", "second")["pid"] = pid
                asked = len([e for e in desk.events if e.kind == "asked"])
                self.assertGreater(asked, 0)
                desk.use("steam", name="second", seconds=6)
                self.assertGreater(len([e for e in desk.events if e.kind == "asked"]), asked)


class TestAFileThatCannotBeRead(LimitCase):
    def test_after_a_restart_it_only_reminds(self) -> None:
        for text in ('{"enforcementMode": "remind",, }', "", '["a list"]', "\0"):
            with self.subTest(text=text), Desk() as desk:
                desk.config_path.write_text(text, encoding="utf-8")
                desk.restart()
                desk.use("steam", seconds=1500)
                self.assertEqual((desk.closed(), desk.daemon.config["enforcementMode"]), ([], "remind"))
                self.assertIn("Gaming Limit daily limit reached", [e.text for e in desk.said()])

    def test_nothing_is_saved_over_it(self) -> None:
        with Desk(GAMES) as desk:
            good = desk.config_path.read_text(encoding="utf-8")
            desk.config_path.write_text(good[:-1] + ",", encoding="utf-8")
            desk.restart()
            for command in ({"cmd": "set_enforcement", "mode": "enforce"}, {"cmd": "toggle_rule", "ruleId": "gaming-timer"},
                            {"cmd": "add_rule", "app": "x"}, {"cmd": "delete_rule", "ruleId": "gaming-timer"},
                            {"cmd": "session", "action": "start", "focus": 33}, {"cmd": "power", "on": False}, {"cmd": "power", "on": True}):
                desk.do(**command)
                self.assertEqual(desk.config_path.read_text(encoding="utf-8"), good[:-1] + ",", command)
                self.assertEqual([p.name for p in desk.dir.glob("config.json*")], ["config.json"])
                self.assertEqual(desk.daemon.config["enforcementMode"], "remind")
            self.assertEqual(desk.daemon.coach.phase, "idle")
            desk.config_path.write_text(good, encoding="utf-8")  # and once it can be read again
            desk.do("reload").use("steam", seconds=700)
            self.assertEqual(len(desk.closed()), 1)
            desk.do("set_enforcement", mode="remind")
            self.assertIn('"remind"', desk.config_path.read_text(encoding="utf-8"))

    def test_no_file_is_the_first_run(self) -> None:
        with Desk() as desk:
            desk.config_path.unlink()
            desk.restart()
            self.assertEqual((desk.daemon.config["enforcementMode"], desk.daemon.config_broken), ("remind", False))
            self.assertTrue(desk.config_path.exists())
            desk.use("steam", "Dungeon", 60 * 60)
            self.assertEqual(desk.closed(), [], "a new installation only reminds")
            self.assertTrue(desk.said("Gaming Limit"))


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


class TestWindowsBroughtIn(LimitCase):
    """A window that was open before a limit covered it is not one that was opened in spite of it."""

    LEISURE = {**GAMING, "matchType": "group", "pattern": "play"}
    PAGE, OTHER = "Zxqv blorp - Notes", "Blorp zxqv - Drafts"

    def waits(self, desk: Desk, since: float, minutes: int = 5) -> None:
        self.assertEqual(desk.closed(since=since), [])
        self.assertIn(f"closes in {minutes} min", desk.said(since=since)[0].text)
        desk.wait(since + minutes * 60 - desk.at - 5)
        self.assertEqual(desk.closed(since=since), [])
        desk.wait(20)
        self.assertEqual(len(desk.closed(since=since)), 1)

    def test_an_app_that_counts_as_something_else_has_other_windows(self) -> None:
        for mode in ("block", "timer"):
            with self.subTest(mode), Desk({**self.LEISURE, "mode": mode}) as desk:
                if mode == "timer":
                    desk.use("steam", seconds=610)
                desk.use("zxqv", self.OTHER, 20, name="other").use("zxqv", self.PAGE, 20, name="page")
                desk.do("app_override", app="zxqv", group="play", minutes=60).use("code", seconds=400)
                back = desk.at
                desk.use("zxqv", name="other", seconds=5)
                self.waits(desk, back)

    def test_a_label_brings_in_a_window_that_is_not_in_front(self) -> None:
        for mode in ("block", "timer"):
            with self.subTest(mode), Desk({**self.LEISURE, "mode": mode}) as desk:
                if mode == "timer":
                    desk.use("steam", seconds=610)
                desk.use("brave", self.PAGE, 20, name="a").use("code", seconds=5)
                desk.teach("brave", self.PAGE, "play")
                back = desk.at
                desk.use("brave", name="a", seconds=5)
                self.waits(desk, back)

    def test_each_window_that_was_open_gets_all_of_it(self) -> None:
        """Also when another one was labelled a few minutes before."""
        with Desk({**self.LEISURE, "mode": "block"}) as desk:
            desk.use("zxqv", self.OTHER, 20, name="a").use("zxqv", self.PAGE, 20, name="b")
            for name in "ab":
                desk.use("code", seconds=60).teach("zxqv", self.OTHER if name == "a" else self.PAGE, "play")
                back = desk.at
                desk.use("zxqv", name=name, seconds=5)
                self.waits(desk, back)

    def test_also_when_the_window_showed_something_else_in_between(self) -> None:
        with Desk({**self.LEISURE, "mode": "block"}) as desk:
            desk.use("brave", self.PAGE, 20).use("brave", self.OTHER, 20).use("code", seconds=5)
            desk.teach("brave", self.PAGE, "play")
            back = desk.at
            desk.use("brave", self.PAGE, 8)
            self.waits(desk, back)

    def test_a_page_that_was_opened_in_spite_of_a_block_closes_at_once(self) -> None:
        with Desk({**self.LEISURE, "mode": "block"}) as desk:
            desk.use("brave", "Python Tutorial for Beginners", 20)
            opened = desk.at
            desk.use("brave", "Zxqv blorp - YouTube", 5)
            self.assertNear(desk.closed(since=opened)[0], opened + 3)

    def test_warnings_from_a_limit_that_could_only_remind_do_not_count(self) -> None:
        """A game that only the system knows is reminded about, until the user says that it is one."""
        with Desk({**GAMING, "dailyMinutes": 10}) as desk, mock.patch.object(desk.mod, "is_game_process", side_effect=lambda app, _pid: app == "found.exe"):
            desk.use("found.exe", seconds=570)
            self.assertEqual([e.text for e in desk.said()], ["Games: 5m remaining", "Games: 1m remaining"])
            labelled = desk.at
            desk.do("override", group="playing").wait(5)
            self.waits(desk, labelled)


class TestNobodyThere(LimitCase):
    """The five minutes to save are minutes at the computer."""

    def test_a_notice_nobody_was_there_for_is_sent_again(self) -> None:
        for limit in (GAMES, {**GAMING, "mode": "block", "schedule": {"start": "18:10", "end": "23:00"}}):
            with self.subTest(limit.get("mode")), Desk(limit, warningsMinutes=[]) as desk:
                desk.use("steam", seconds=550)
                desk.leave(3000)  # it is used up, or begins, before the absence is noticed
                back = desk.at
                self.assertEqual(desk.closed(), [])
                desk.wait(290)
                self.assertEqual(desk.closed(), [])
                desk.wait(150)
                self.assertIn("closes in 5 min", self.told_before(desk, desk.closed()[0], back)[-1].text)

    def test_what_is_left_of_the_wait_is_still_left_on_coming_back(self) -> None:
        for how in ("leave", "sleep"):
            with self.subTest(how), Desk(GAMES, warningsMinutes=[]) as desk:
                desk.use("steam", seconds=700)  # told at 600
                getattr(desk, how)(1000)
                self.assertEqual(desk.closed(), [])
                desk.wait(190)
                self.assertEqual(desk.closed(), [])
                desk.wait(20)
                self.assertEqual(len(desk.closed()), 1, "leaving puts it off, and buys nothing")

    def test_a_restart_while_nobody_is_there(self) -> None:
        """What was left of the wait is still left, also if they had left only just before, or the daemon was down for a while."""
        block = {**GAMES, "mode": "block", "schedule": {"start": "18:10", "end": "23:00"}}
        for limit in (GAMES, block):
            for restarts in (((900, 2, False),), ((900, 2, True),), ((400, 2, True), (900, 2, False), (1300, 60, True)), ((60, 600, False),), ((100, 400, True),)):
                with self.subTest(limit.get("mode"), restarts=restarts), Desk(limit, warningsMinutes=[]) as desk:
                    desk.use("steam", seconds=630)  # told at 600, or as soon as the block is seen
                    told = desk.said()[0].at
                    self.assertIn("closes in 5 min", desk.said()[0].text)
                    desk.leave(3000, *restarts)
                    self.assertEqual(desk.closed(), [])
                    back, had = desk.at, desk.at - 3000 - told
                    unseen = restarts[0][0] if restarts[0][0] < 180 else 0  # up to the restart, nobody knew that they had left
                    desk.wait(300 - had - unseen - 10)
                    self.assertEqual(desk.closed(), [])
                    desk.wait(unseen + 20)
                    self.assertEqual(len(desk.closed(since=back)), 1)

    def test_a_restart_closes_nothing_until_it_is_known_who_is_there(self) -> None:
        with Desk(GAMES, warningsMinutes=[]) as desk:
            desk.use("steam", seconds=890).restart(20)
            self.assertEqual(desk.closed(), [])
            desk.do("input", idle=False)
            self.assertEqual(len(desk.closed()), 1)
        with Desk(GAMES, warningsMinutes=[]) as desk:  # And if nobody says so, for a minute.
            desk.use("steam", seconds=890).restart(20)
            started = desk.at
            desk.wait(55)
            self.assertEqual(desk.closed(), [])
            desk.wait(10)
            self.assertNear(desk.closed()[0], started + 60)
            for _ in range(6):  # Once, or it would be a way to stay.
                desk.restart(killed=True)
                desk.use("steam", seconds=5)
            self.assertEqual(len(desk.closed()), 7)

    def test_the_wait_is_over_once_the_limit_has_closed_a_window(self) -> None:
        with Desk({**GAMES, "pattern": "^(steam|lutris)$"}, warningsMinutes=[]) as desk:
            desk.use("lutris").use("code").use("steam", seconds=880)
            desk.leave(1000)  # it closes twenty seconds later, before the absence is noticed
            self.assertEqual(len(desk.closed()), 1)
            back = desk.at
            desk.use("lutris", seconds=5)
            self.assertEqual([e.text for e in desk.said(since=back)], ["Games daily limit reached"])

    def test_a_label_given_while_nobody_is_there(self) -> None:
        with Desk({**GAMING, "matchType": "group", "pattern": "play", "mode": "block"}) as desk:
            desk.use("zxqv", "Zxqv blorp", 20)
            desk.do("afk", afk=True).do("app_override", app="zxqv", group="play", minutes=60).wait(100)
            desk.do("afk", afk=False)
            back = desk.at
            desk.wait(5)
            self.assertEqual(desk.closed(), [])
            self.assertIn("closes in 5 min", desk.said(since=back)[0].text)


class TestBlocksThatBegin(LimitCase):
    """A blocked window closes when it is opened. One that was open before gets the time to save."""

    BLOCK = {**GAMING, "mode": "block"}
    AFTERWARDS = {"start": "18:10", "end": "23:00"}

    def begins(self, desk: Desk, at: float) -> None:
        self.assertEqual(desk.closed(), [])
        self.assertIn("is blocked now. This window closes in 5 min", desk.said(since=at)[0].text)
        desk.wait(at + 300 - desk.at - 10)
        self.assertEqual(desk.closed(), [])
        desk.wait(80)
        self.assertEqual(len(desk.closed()), 1)
        again = desk.at
        desk.use("steam", seconds=10)
        self.assertNear(desk.closed(since=again)[0], again + 3)

    def test_by_the_clock(self) -> None:
        with Desk({**self.BLOCK, "schedule": self.AFTERWARDS}) as desk:
            desk.use("steam", seconds=665)
            self.begins(desk, 600)

    def test_by_the_clock_behind_another_window(self) -> None:
        with Desk({**self.BLOCK, "schedule": self.AFTERWARDS}) as desk:
            desk.use("steam", seconds=300).use("code", seconds=600).use("steam", seconds=5)
            self.begins(desk, 900)

    def test_while_the_daemon_restarts(self) -> None:
        with Desk({**self.BLOCK, "schedule": self.AFTERWARDS}) as desk:
            desk.use("steam", seconds=580)
            desk.restart(gap=100)
            desk.wait(1)
            self.begins(desk, 680)

    def test_by_a_switch_or_a_setting(self) -> None:
        off = {**self.BLOCK, "enabled": False}
        for how in ("rule", "enforcing", "power", "added", "other windows"):
            limit = {"enforcing": self.BLOCK, "power": self.BLOCK, "other windows": {**self.BLOCK, "pattern": "^Other$"}}.get(how, off)
            with self.subTest(how), Desk(limit, enforcementMode="remind" if how == "enforcing" else "enforce", enabled=how != "power") as desk:
                desk.use("steam", seconds=60)
                if how == "rule":
                    desk.do("toggle_rule", ruleId="g")
                elif how == "enforcing":
                    desk.do("set_enforcement", mode="enforce")
                elif how == "power":
                    desk.do("power", on=True)
                elif how == "added":
                    desk.do("add_rule", rule={**self.BLOCK, "id": "new", "action": "close"})
                else:
                    desk.edit(lambda cfg: cfg["limits"][0].update(pattern=self.BLOCK["pattern"]))
                self.begins(desk, 60)

    def test_a_timer_that_becomes_a_block(self) -> None:
        for behind in (False, True):
            with self.subTest(behind=behind), Desk({**GAMING, "dailyMinutes": 60}) as desk:
                desk.use("steam", seconds=60)
                if behind:
                    desk.use("code", seconds=5)
                desk.do("set_rule_mode", ruleId="g", mode="block")
                began = desk.at
                desk.use("steam", seconds=5)
                self.begins(desk, began + 3 * behind)

    # Ways for a block to cover the browser from now on: the limits at first, and what is done while it is behind.
    NEW = {**GAMES, "id": "new", "name": "Games", "enabled": True, "matchType": "app", "pattern": "^brave$", "mode": "block",
           "schedule": None, "action": "close"}
    CHILL = {**NEW, "matchType": "group", "pattern": "play"}
    WAYS = {
        "added": (GAMES, lambda desk: desk.edit(lambda cfg: cfg["limits"].append({**TestBlocksThatBegin.NEW}))),
        "added for a word": (GAMES, lambda desk: desk.edit(
            lambda cfg: cfg["limits"].append({**TestBlocksThatBegin.NEW, "matchType": "title", "pattern": "notes"}))),
        "another pattern": ({**NEW, "pattern": "^other$"}, lambda desk: desk.edit(lambda cfg: cfg["limits"][0].update(pattern="^brave$"))),
        "another pattern, no id": ({**NEW, "id": "", "pattern": "^other$"}, lambda desk: desk.edit(lambda cfg: cfg["limits"][0].update(pattern="^brave$"))),
        "taken out and put back": (NEW, lambda desk: (
            desk.edit(lambda cfg: cfg.update(limits=[])).use("brave", "First", 5).use("code", seconds=5),
            desk.edit(lambda cfg: cfg.update(limits=[{**TestBlocksThatBegin.NEW}])))),
        "switched on": ({**NEW, "enabled": False}, lambda desk: desk.do("toggle_rule", ruleId="new")),
        "a timer before": ({**NEW, "mode": "timer", "dailyMinutes": 600}, lambda desk: desk.do("set_rule_mode", ruleId="new", mode="block")),
        "by the clock": ({**NEW, "schedule": {"start": "18:03", "end": "23:00"}}, lambda desk: desk.wait(200)),
        "the app labelled": (CHILL, lambda desk: desk.edit(lambda cfg: cfg["categories"].append(
            {"id": "app-label:brave", "app": "brave", "name": "Chill > Brave", "group": "play", "appRegex": "^brave$", "priority": 1000}))),
        "the app for a while": (CHILL, lambda desk: desk.do("app_override", app="brave", group="play", minutes=60)),
    }

    def test_behind_another_window_with_another_title_by_now(self) -> None:
        """A page goes on by itself: a video ends, and the next one starts."""
        for name, (limit, begin) in self.WAYS.items():
            for restart in (False, True):
                with self.subTest(name, restart=restart), Desk(limit) as desk:
                    if name != "taken out and put back":
                        desk.use("brave", "First notes", 20)
                    desk.use("code", seconds=20)
                    begin(desk)
                    desk.behind("brave", "Second notes")
                    if restart:
                        desk.restart()
                    back = desk.at
                    desk.use("brave", seconds=5)
                    self.assertEqual(desk.closed(), [])
                    self.assertIn("closes in 5 min", desk.said(since=back)[0].text)
                    desk.wait(290)
                    self.assertEqual(desk.closed(), [])
                    desk.wait(20)
                    self.assertEqual(len(desk.closed()), 1)

    def test_a_window_that_was_never_in_front(self) -> None:
        for name, (limit, begin) in self.WAYS.items():
            if name == "taken out and put back":
                continue
            for since in ("opened behind", "open before the daemon"):
                with self.subTest(name, since=since), Desk(limit) as desk:
                    desk.use("code", seconds=5)
                    if since == "opened behind":
                        desk.behind("brave", "First notes")
                    else:
                        desk.windows.insert(0, {"name": "brave", "app": "brave", "title": "First notes", "address": "ffa"})
                        desk.restart()
                    begin(desk)
                    back = desk.at
                    desk.use("brave", seconds=5)
                    self.assertEqual(desk.closed(), [])
                    self.assertIn("closes in 5 min", desk.said(since=back)[0].text)

    def test_a_wait_of_yesterday_is_not_one_of_today(self) -> None:
        with Desk({**self.BLOCK, "schedule": {"start": "18:10", "end": "19:00"}}) as desk:
            desk.use("steam", seconds=605).use("code", seconds=86400 + 600)
            back = desk.at
            desk.use("steam", seconds=290)
            self.assertEqual(desk.closed(), [])
            self.assertIn("closes in 5 min", desk.said(since=back)[0].text)

    def test_nor_if_another_window_was_told_about_first_today(self) -> None:
        with Desk({**self.BLOCK, "schedule": {"start": "18:10", "end": "19:00"}}) as desk:
            desk.use("steam", seconds=5).use("lutris", seconds=600).use("steam", seconds=30).use("code", seconds=86400)
            self.assertEqual(desk.closed(), [])
            for app in ("lutris", "steam"):
                back = desk.at
                desk.use(app, seconds=100)
                self.assertIn("closes in 5 min", desk.said(since=back)[0].text)
                desk.use("code", seconds=5)

    def test_in_front_for_less_than_it_takes_to_count(self) -> None:
        with Desk({**self.BLOCK, "schedule": self.AFTERWARDS}) as desk:
            desk.use("steam", seconds=1).use("code", seconds=700).use("steam", seconds=60)
            self.assertEqual(desk.closed(), [])

    def test_opened_while_it_was_switched_off(self) -> None:
        with Desk(self.BLOCK) as desk:
            desk.use("code").do("power", on=False)
            desk.use("steam").use("code").wait(60).do("power", on=True)
            desk.wait(60).use("steam", seconds=60)
            self.assertEqual(desk.closed(), [])

    def test_after_the_daemon_was_down_for_hours(self) -> None:
        with Desk({**self.BLOCK, "schedule": {"start": "19:00", "end": "23:00"}}) as desk:
            desk.use("steam", seconds=60).use("code", seconds=30).restart(gap=7200)
            desk.use("steam", seconds=60)
            self.assertEqual(desk.closed(), [])

    def test_not_announced_by_the_desktop(self) -> None:
        """Connected, the daemon hears of every new window. One it knows nothing about may have been there before."""
        with Desk(self.BLOCK) as desk:
            desk.use("code")
            desk.daemon.hypr_sock = mock.Mock()
            desk.use("steam")
            del desk.daemon.known_at[desk.front["address"]]
            desk.wait(200)
            self.assertEqual(desk.closed(), [])
            desk.wait(110)
            self.assertEqual(len(desk.closed()), 1)
            desk.daemon.hypr_sock = None

    def test_a_window_from_before_the_daemon_gets_the_five_minutes_once(self) -> None:
        """Nobody knows whether it was open before the block began."""
        with Desk(self.NEW) as desk:
            desk.use("code", seconds=5)
            desk.windows.insert(0, {"name": "brave", "app": "brave", "title": "First", "address": "ffa"})
            desk.daemon.coach.extra = {}  # as an older version left it
            desk.restart()
            back = desk.at
            desk.use("brave", seconds=100).use("code").behind("brave", "Second").restart()
            desk.use("brave", seconds=190)
            self.assertIn("closes in 5 min", desk.said(since=back)[0].text)
            self.assertEqual(desk.closed(), [])
            desk.wait(20)
            self.assertEqual(len(desk.closed()), 1)

    def test_two_windows_each_get_what_they_were_told(self) -> None:
        """One was open before the block, the other was opened just after the user heard of it, and nobody knows when."""
        with Desk({**self.BLOCK, "enabled": False}) as desk:
            desk.use("steam", seconds=30).do("toggle_rule", ruleId="g").wait(30)
            desk.daemon.hypr_sock = mock.Mock()
            desk.use("lutris")
            del desk.daemon.known_at[desk.front["address"]]
            desk.wait(5)
            self.assertIn("closes in 1 min", desk.said()[-1].text)
            told = desk.said()[-1].at
            desk.wait(90)
            self.assertNear(desk.closed()[0], told + 60)
            desk.daemon.hypr_sock = None

    def test_no_title_buys_time_from_a_block_that_was_there(self) -> None:
        blocked = {**self.NEW, "matchType": "title", "pattern": "notes"}
        with Desk(blocked) as desk:
            desk.use("brave", "Papers", 20)
            for n in range(3):  # going there in front of the user, or behind their back
                desk.use("brave", f"Notes {n}", 5)
                self.assertEqual(len(desk.closed()), 2 * n + 1)
                desk.use("brave", "Papers", 20).use("code").behind("brave", f"Notes {n}, page 2").use("brave", seconds=5)
                self.assertEqual(len(desk.closed()), 2 * n + 2)
                desk.use("brave", "Papers", 20)
            self.assertNotIn("closes in", " ".join(e.text for e in desk.said()))
            desk.use("code").behind("other", "Notes").use("other", seconds=5)
            self.assertEqual(len(desk.closed()), 7, "opened behind, with the block in force")

    def test_changing_the_page_or_the_block_does_not_renew_the_wait(self) -> None:
        """Every trick within one wait, and for half an hour after it."""
        tricks = {
            "titles": lambda desk, n: None,
            "switched off and on": lambda desk, n: desk.do("toggle_rule", ruleId="new").do("toggle_rule", ruleId="new"),
            "another pattern": lambda desk, n: desk.edit(lambda cfg: cfg["limits"][-1].update(pattern="^brave$" if n % 2 else "^(brave)$")),
            "restart": lambda desk, n: desk.restart(),
            "a label": lambda desk, n: desk.use("mpv", f"Film {n}", 4).do("override", group="play").use("zxqv"),
        }
        for kind, new in (("app", self.NEW), ("group", {**self.CHILL, "pattern": "work"})):
            for name, trick in tricks.items():
                if kind == "group" and name == "another pattern":
                    continue
                with self.subTest(name, kind=kind), Desk(GAMES) as desk:
                    desk.use("brave", "Python Tutorial 0", 20).use("zxqv", seconds=20)
                    desk.edit(lambda cfg: cfg["limits"].append({**new}))
                    began, opened = desk.at, 0.0
                    for n in range(1, 60):
                        trick(desk, n)
                        desk.behind("brave", f"Python Tutorial {n}")
                        at = desk.at
                        desk.use("brave", seconds=25)
                        if desk.closed():
                            opened += desk.closed()[0] - at
                            break
                        opened += 25
                        desk.use("zxqv", seconds=5)
                    self.assertTrue(desk.closed(), "it stayed open")
                    self.assertLess(desk.closed()[0] - began, 400)

    def test_opening_it_again_and_touching_the_limit_buys_nothing(self) -> None:
        """In the seconds before a window counts as in use, or from behind another one."""
        def twice(first, second) -> callable:
            return lambda desk, n: (first(desk), second(desk))

        def pattern(text: str) -> callable:
            return lambda desk: desk.edit(lambda cfg: cfg["limits"][0].update(pattern=text))

        page = "Zxqv blorp {} - YouTube"
        for limit in (self.NEW, self.CHILL, {**self.NEW, "mode": "timer", "dailyMinutes": 1}):
            own = limit["pattern"]
            tricks = {
                "off and on": twice(lambda desk: desk.do("toggle_rule", ruleId="new"), lambda desk: desk.do("toggle_rule", ruleId="new")),
                "main switch": twice(lambda desk: desk.do("power", on=False), lambda desk: desk.do("power", on=True)),
                "another pattern and back": twice(pattern("^other$"), pattern(own)),
                "taken out and put back": lambda desk, n, limit=limit: (
                    desk.edit(lambda cfg: cfg.update(limits=[])), desk.edit(lambda cfg: cfg.update(limits=[{**limit}]))),
                "restart": lambda desk, n: desk.restart(killed=bool(n % 2)),
                "another window labelled": lambda desk, n: desk.use("zxqv", f"Thing {n}", 4).do("override", group="work").use("brave"),
            }
            for name, trick in tricks.items():
                with self.subTest(name, mode=limit["mode"], kind=limit["matchType"]), Desk(limit) as desk:
                    desk.use("code", seconds=5).use("brave", page.format(0), 400)
                    self.assertTrue(desk.closed())
                    over = 0.0
                    for n in range(1, 9):
                        opened = desk.at
                        desk.use("brave", page.format(n))
                        trick(desk, n)
                        desk.use("code", seconds=4).behind("brave", page.format(f"{n}, part 2")).use("brave", seconds=200)
                        over += desk.closed(since=opened)[0] - opened if desk.closed(since=opened) else 200
                    # Once five minutes, if it had none yet, and else the seconds until each one counts.
                    self.assertLess(over, 8 * 13 + 310)

    def test_a_blocked_window_still_closes_when_it_is_opened(self) -> None:
        with Desk({**self.BLOCK, "schedule": self.AFTERWARDS}) as desk:
            desk.use("code", seconds=700).use("steam", seconds=5)
            self.assertNear(desk.closed()[0], 703)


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

    def test_a_wait_that_an_older_version_saved_is_not_cut_short(self) -> None:
        with Desk(self.BLOCK) as desk:
            self.removal(desk)
            extra = desk.daemon.coach.extra  # as 1.8.1 saved it, under the name of the limit
            desk.daemon.coach.extra = {"labels": extra["labels"], "closeFrom": {}, "labelFrom": {"No games": desk.now + 300}, "notified": {}}
            desk.restart()
            desk.wait(290)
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


class TestOpenWindows(unittest.TestCase):
    def test_asking_the_desktop(self) -> None:
        mod = load_daemon()
        for code, out, want in ((0, '[{"address": "0xa1"}, {"address": "0xb2"}]', ["0xa1", "0xb2"]), (0, "[]", []), (0, "oops", None), (0, "[{}]", None), (1, "[]", None)):
            done = mock.Mock(returncode=code, stdout=out)
            with mock.patch.object(mod.shutil, "which", return_value="hyprctl"), mock.patch.object(mod.subprocess, "run", return_value=done):
                self.assertEqual(mod._query_open_windows(), want, out)
        with mock.patch.object(mod.shutil, "which", return_value=None):
            self.assertIsNone(mod._query_open_windows())


class TestWhatIsSaved(LimitCase):
    """The saved state is kept beside the history, and does not say more than that."""

    KEPT = ("close_from", "heard", "promised", "given_back", "last_in_front", "began", "known_at", "again_at", "brought_by", "sessions_over", "dialogs")

    def test_a_restart_loses_none_of_it(self) -> None:
        with Desk({**GAMING, "matchType": "group", "pattern": "play"}, {**GAMES, "id": "b", "mode": "block", "pattern": "^lutris$", "enabled": False},
                  warningsMinutes=[]) as desk:
            desk.use("steam", seconds=605).use("lutris", seconds=5).do("toggle_rule", ruleId="b").wait(5)
            desk.do("toggle_rule", ruleId="g").do("toggle_rule", ruleId="g").wait(400)
            desk.use("mpv", "Film", 20).do("app_override", app="mpv", group="work", minutes=1).use("code", seconds=70)  # it ends behind
            desk.do("session", action="start", focus=5).wait(400).leave(300)
            daemon = desk.daemon
            daemon.dialogs["42"], daemon.again_at["g"] = (desk.now, 2), desk.now
            daemon.brought_by["g"] = (desk.now, daemon.looks)
            daemon.promised[desk.windows[0]["address"]] = {"b": (desk.now + 200, daemon.looks), "g": (-300.0, 3)}
            before = {name: json.loads(json.dumps(getattr(daemon, name))) for name in self.KEPT}
            self.assertEqual([name for name in self.KEPT if not before[name]], [])
            daemon.coach.save(desk.now)
            looks, desk.mod.FocusGuardDaemon._apply_switch = daemon.looks, lambda *_a: None
            desk.restart(killed=True)
            self.assertGreaterEqual(desk.daemon.looks, looks)
            self.assertEqual({name: json.loads(json.dumps(getattr(desk.daemon, name))) for name in self.KEPT}, before)

    def saved(self, desk: Desk) -> str:
        desk.daemon.coach.save(desk.now)
        return desk.daemon.store.conn.execute("SELECT state FROM coach_state").fetchone()[0]

    def test_nothing_about_titles(self) -> None:
        states = []
        for title in ("Zxqv blorp", "Blorp zxqv"):
            with Desk({**GAMES, "pattern": "^brave$"}) as desk:
                desk.use("brave", title, 20).use("code", seconds=20).use("brave", title + " 2", 20)
                desk.daemon.store.clear_history("all")
                states.append(self.saved(desk))
        self.assertEqual(states[0], states[1])

    def test_a_hundred_windows_take_little_room(self) -> None:
        limits = [{**GAMES, "id": f"a-limit-with-a-long-id-{n}", "pattern": "^brave$", "dailyMinutes": 600} for n in range(6)]
        with Desk(*limits, minDwellSeconds=0) as desk:
            for n in range(100):
                desk.use("brave", name=f"w{n}")
                for page in range(3):
                    desk.use("brave", f"Page {n} {page}", name=f"w{n}")
            self.assertLess(len(self.saved(desk)), 12_000)


class TestNoDodging(LimitCase):
    """Five minutes to save, not five minutes again and again."""

    SWITCHES = ("off and on in the file", "reminding and closing in the file", "enforcing switched", "main switch", "limit switched", "limit mode", "another app and back")

    @staticmethod
    def tricks() -> dict:
        def limit(cfg: dict) -> dict:
            return next(x for x in cfg["limits"] if x["pattern"] in (GAMES["pattern"], GAMING["pattern"]))

        def label(cfg: dict, name: str) -> None:
            focusguard_core.edit_labels(cfg, {"op": "rename", "key": "watching", "label": name})

        def by_hand(change) -> callable:
            return lambda desk, n: (desk.edit(lambda cfg: change(cfg, n, True)), desk.edit(lambda cfg: change(cfg, n, False)))

        def commands(off: dict, on: dict) -> callable:
            return lambda desk, n: (desk.do(**off), desk.wait(5), desk.do(**on))

        return {
            "nothing": lambda desk, n: None,
            "another window": lambda desk, n: desk.use("code", seconds=20),
            "away": lambda desk, n: desk.leave(400),
            "sleep": lambda desk, n: desk.sleep(400),
            "restart": lambda desk, n: desk.restart(),
            "killed": lambda desk, n: desk.restart(killed=True),
            "another name": by_hand(lambda cfg, n, _first: limit(cfg).update(name=f"Games {n}")),
            "off and on in the file": by_hand(lambda cfg, _n, first: limit(cfg).update(enabled=not first)),
            "reminding and closing in the file": by_hand(lambda cfg, _n, first: limit(cfg).update(action="notify" if first else "close")),
            "another limit": by_hand(lambda cfg, n, first: cfg["limits"].append({**GAMES, "id": f"n{n}", "pattern": "^other$"}) if first else None),
            "a label renamed": by_hand(lambda cfg, n, _first: label(cfg, f"Films {n}")),
            "other warnings": by_hand(lambda cfg, n, first: cfg.update(warningsMinutes=[7, n + 1] if first else [5, 1])),
            "enforcing switched": commands({"cmd": "set_enforcement", "mode": "remind"}, {"cmd": "set_enforcement", "mode": "enforce"}),
            "main switch": commands({"cmd": "power", "on": False}, {"cmd": "power", "on": True}),
            "limit switched": commands({"cmd": "toggle_rule", "ruleId": "g", "enabled": False}, {"cmd": "toggle_rule", "ruleId": "g", "enabled": True}),
            "another app and back": by_hand(lambda cfg, _n, first: cfg["limits"][0].update(pattern="^other$" if first else GAMES["pattern"])),
            "limit mode": commands({"cmd": "set_rule_mode", "ruleId": "g", "mode": "remind"}, {"cmd": "set_rule_mode", "ruleId": "g", "mode": "timer"}),
        }

    def overtime(self, desk: Desk, trick, used_up: float) -> float:
        """Seconds the game was open past its limit, playing the same trick every few minutes."""
        over = used_up
        for n in range(10):
            trick(desk, n)
            opened = desk.at
            desk.use("steam", seconds=240)
            closed = desk.closed(since=opened)
            over += (closed[0] if closed else desk.at) - opened
        return over

    def test_no_trick_buys_the_five_minutes_twice(self) -> None:
        by_hand = {k: v for k, v in GAMES.items() if k != "id"}
        for limit in (GAMES, by_hand):
            for warnings in ([], [5, 1]):
                for name, trick in self.tricks().items():
                    if limit is by_hand and name in ("limit switched", "limit mode"):
                        continue
                    with self.subTest(name, id=limit.get("id"), warnings=warnings), Desk(limit, warningsMinutes=warnings) as desk:
                        desk.use("code").use("steam", seconds=603 if warnings == [] else 590)
                        # Ten times three seconds, until a window counts, and a minute in every half
                        # hour for a limit that starts closing again.
                        again = 120 if name in self.SWITCHES else 0
                        self.assertLess(self.overtime(desk, trick, 3 if warnings == [] else -10), 345 + again)

    def test_nor_does_it_for_a_block(self) -> None:
        block = {**GAMES, "mode": "block", "schedule": {"start": "18:10", "end": "23:59"}}
        for name, trick in self.tricks().items():
            if name != "limit mode":
                with self.subTest(name), Desk(block) as desk:
                    desk.use("code").use("steam", seconds=603)
                    self.assertIn("closes in 5 min", desk.said()[-1].text)
                    self.assertLess(self.overtime(desk, trick, 3), 345 + (120 if name in self.SWITCHES else 0))

    def test_a_wait_goes_on_whatever_else_is_changed(self) -> None:
        """And at its end the window closes, as the user was told."""
        def label_another(desk: Desk) -> None:
            desk.use("brave", "Zxqv blorp", 5).do("override", group="play").use("steam")

        changes = {
            "a pattern": lambda desk: desk.edit(lambda cfg: cfg["limits"][0].update(pattern="^(steam)$")),
            "another window labelled": label_another,
            "a name": lambda desk: desk.edit(lambda cfg: cfg["limits"][0].update(name="Games now")),
            "off and on": lambda desk: desk.do("toggle_rule", ruleId="g").do("toggle_rule", ruleId="g"),
        }
        for ids in ({"id": "g"}, {}):
            for name, change in changes.items():
                if name == "off and on" and not ids:
                    continue
                with self.subTest(name, ids=ids), Desk({**{k: v for k, v in GAMES.items() if k != "id"}, **ids}, warningsMinutes=[]) as desk:
                    desk.use("steam", seconds=700)
                    self.assertIn("closes in 5 min", desk.said()[-1].text)
                    change(desk)
                    desk.wait(190 - (desk.at - 700))
                    self.assertEqual(desk.closed(), [])
                    desk.wait(20)
                    self.assertNear(desk.closed()[0], 900)

    def test_labelling_a_window_back_and_forth(self) -> None:
        with Desk({**GAMING, "matchType": "group", "pattern": "playing"}, warningsMinutes=[]) as desk:
            desk.use("code").use("steam", seconds=603)
            over = self.overtime(desk, lambda desk, n: (desk.use("steam").do("override", group="watching"), desk.wait(5), desk.do("override", group="playing")), 3)
            self.assertLess(over, 345 + 10 * 65)

    def test_switching_one_limit_repeats_nothing_about_another(self) -> None:
        with Desk(GAMES, {**GAMES, "id": "o", "name": "Other", "pattern": "^other$"}) as desk:
            desk.use("steam", seconds=570)
            self.assertEqual(len(desk.said()), 2)
            for _ in range(3):
                desk.do("toggle_rule", ruleId="o").wait(4).do("toggle_rule", ruleId="o")
            self.assertEqual(len(desk.said()), 2)
            desk.wait(60)
            self.assertNear(desk.closed()[0], 600)

    def test_a_limit_off_for_long_warns_again(self) -> None:
        for name in ("enforcing switched", "main switch", "limit switched"):
            with self.subTest(name), Desk(GAMES) as desk:
                desk.use("code").use("steam", seconds=700)
                self.assertTrue(desk.closed())
                switch = {"enforcing switched": ({"cmd": "set_enforcement", "mode": "remind"}, {"cmd": "set_enforcement", "mode": "enforce"}),
                          "main switch": ({"cmd": "power", "on": False}, {"cmd": "power", "on": True}),
                          "limit switched": ({"cmd": "toggle_rule", "ruleId": "g"}, {"cmd": "toggle_rule", "ruleId": "g"})}[name]
                desk.do(**switch[0])
                desk.use("steam", seconds=2000)
                desk.do(**switch[1])
                on = desk.at
                desk.wait(290)
                self.assertEqual(desk.closed(since=on), [])
                self.assertIn("closes in 5 min", desk.said(since=on)[0].text)
                desk.wait(20)
                self.assertEqual(len(desk.closed(since=on)), 1)

    def test_each_limit_is_told_about_and_one_promise_holds_for_all(self) -> None:
        evening = {"start": "18:12", "end": "23:00"}
        with Desk(GAMES, {**GAMES, "id": "e", "name": "Evening", "dailyMinutes": 1, "schedule": evening}, warningsMinutes=[]) as desk:
            desk.use("steam", seconds=605)
            self.assertIn("closes in 5 min", desk.said("Games")[0].text)
            desk.edit(lambda cfg: cfg["limits"][0].update(dailyMinutes=60)).wait(200)
            self.assertIn("closes in 5 min", desk.said("Evening")[0].text)
            told = desk.said("Evening")[0].at
            self.assertGreaterEqual(told, 720)
            desk.edit(lambda cfg: cfg["limits"][0].update(dailyMinutes=1)).wait(400)
            self.assertNear(desk.closed()[0], told + 300)


class TestTitlesThatNeverSettle(LimitCase):
    """A tab leaves a game's page for one whose title changes faster than a title needs to settle."""

    WIKI = "Minecraft Wiki - Brave"

    def turn(self, desk: Desk, *titles: str, times: int, each: float = 2.0) -> Desk:
        for i in range(times):
            if not desk.windows:
                break
            desk.turn(titles[i % len(titles)], each)
        return desk

    def test_the_page_that_was_left_stops_counting(self) -> None:
        for name, titles in {
            "a chat flashes": ["Team chat", "(1) New message"],
            "always another": [f"{n} jobs running in {'abcdefghij'[n % 10] * 4}" for n in range(300)],
        }.items():
            for each in (0.5, 2.0):
                with self.subTest(name, each=each), Desk(GAMING) as desk:
                    desk.use("brave", self.WIKI, 300)
                    self.turn(desk, *titles, times=int(600 / each), each=each)
                    self.assertEqual(desk.closed(), [])
                    self.assertAlmostEqual(desk.left(), 300, delta=3)
                    self.assertNotEqual(desk.daemon.active_title, self.WIKI)

    def test_a_page_left_just_before_the_end_is_not_closed(self) -> None:
        for before in (0.5, 2.0, 2.9):
            for titles in (["Python Tutorial - Brave"], ["Team chat", "(1) New message"]):
                with self.subTest(before=before, titles=titles), Desk(GAMING) as desk:
                    desk.use("brave", self.WIKI, 600 - before)
                    self.turn(desk, *titles, times=30)
                    self.assertEqual(desk.closed(), [])
                    self.assertFalse([e for e in desk.said() if e.at >= 600 - before], "nothing closes, so nothing is said")
                    desk.turn(self.WIKI, 20)
                    self.assertEqual(len(desk.closed()), 1, "but going back to it does")

    def test_a_game_cannot_hide_behind_its_title(self) -> None:
        for titles in (["(1) Minecraft Wiki - Brave", self.WIKI], ["New message!", self.WIKI],
                       [f"Minecraft {'abcdefghij'[n % 10] * 3} - Brave" for n in range(100)]):
            with self.subTest(titles[:2]), Desk(GAMING) as desk:
                desk.use("brave", self.WIKI, 300)
                self.turn(desk, *titles, times=400)
                self.assertEqual(len(desk.closed()), 1)
                self.assertAlmostEqual(desk.closed()[0], 600, delta=12)

    def test_tabs_the_user_only_passes_do_not_count(self) -> None:
        tabs = ["Alpha page", "Bcd", "Cats", "Dogs", "Trees", self.WIKI, "News today", "Maps"]
        for first in range(len(tabs)):
            with self.subTest(first=first), Desk({**GAMING, "mode": "block"}) as desk:
                desk.use("brave", "Python Tutorial - Brave", 300)
                self.turn(desk, *tabs[first:], *tabs[:first], times=16, each=1.5)
                desk.turn("Python Tutorial - Brave", 60)
                self.assertEqual((desk.closed(), desk.said()), ([], []))

    def test_several_games_among_the_tabs_change_nothing(self) -> None:
        """In any order, in the same window or after coming from another, with a block or a limit that is used up."""
        games = [self.WIKI, "Minecraft Servers - Brave", "Minecraft Mods - Brave"]
        others = ["Alpha page", "Netflix", "GitHub - pull request", "Pictures : reddit", "Gmail - Inbox", "Dogs"]
        for seed in range(60):
            rng, tabs = random.Random(seed), games + others
            rng.shuffle(tabs)
            block, switch = seed % 2 == 0, seed % 4 < 2
            with self.subTest(seed=seed), Desk({**GAMING, "mode": "block"} if block else {**GAMING, "dailyMinutes": 1}) as desk:
                if not block:
                    desk.use("brave", self.WIKI, 58).turn("Python Tutorial - Brave", 30)
                desk.use("brave", "Python Tutorial - Brave", 60)
                if switch:
                    desk.use("code", "essay.py", 60).use("brave")
                self.turn(desk, *tabs, times=18, each=rng.choice((0.7, 1.5, 2.5)))
                if desk.windows:
                    desk.turn("Python Tutorial - Brave", 60)
                self.assertEqual(desk.closed(), [])

    def test_a_tab_passed_on_the_way_to_another_window_closes_nothing(self) -> None:
        others = ("Alpha page", "Netflix", "GitHub - pull request", "Gmail - Inbox", "Dogs")
        for block in (True, False):
            for then in ("spinner", "hopping", "back"):
                with self.subTest(block=block, then=then), Desk({**GAMING, "mode": "block"} if block else {**GAMING, "dailyMinutes": 1}) as desk:
                    if not block:
                        desk.use("brave", self.WIKI, 58).turn("Python Tutorial - Brave", 30)
                    desk.use("code", "essay.py", 5).use("brave", "Python Tutorial - Brave", 60)
                    self.turn(desk, self.WIKI, *others, times=6, each=1.5)
                    desk.turn(self.WIKI, 0.5).use("foot", "\u280b build")
                    if then == "spinner":
                        self.turn(desk, "\u2819 build", "\u2839 build", times=60, each=0.5)
                    elif then == "hopping":
                        for n in range(15):
                            desk.use(("code", "foot")[n % 2], seconds=2)
                    else:
                        self.turn(desk, "\u2819 build", "\u2839 build", times=8, each=0.5)
                        desk.use("brave", seconds=1).turn("Python Tutorial - Brave", 30)
                    self.assertEqual(desk.closed(), [])

    def test_a_page_the_model_only_guesses_is_not_closed_for_the_last_one(self) -> None:
        with Desk({**GAMES, "matchType": "group", "pattern": "play"}) as desk:
            desk.use("brave", self.WIKI, 598)
            with mock.patch.object(desk.daemon, "_may_close", side_effect=lambda _rule: desk.daemon.active_title == self.WIKI):
                desk.turn("Pictures : reddit", 60)
                self.assertEqual(desk.closed(), [])

    def test_the_bar_does_not_promise_time_that_is_over(self) -> None:
        with Desk({**GAMING, "dailyMinutes": 1}) as desk:
            desk.use("brave", "Python Tutorial - Brave", 30)
            self.turn(desk, self.WIKI, "New message!", times=100)
            self.assertEqual(desk.closed(), [])
            self.assertLess(desk.left(), 0)
            self.assertEqual(desk.daemon.last_alert["remainingSec"], 0)

    def test_a_block_still_closes_a_game_that_never_settles(self) -> None:
        with Desk({**GAMING, "mode": "block"}) as desk:
            desk.use("brave", "Python Tutorial - Brave", 60)
            self.turn(desk, *(f"Minecraft {'abcdefghij'[n % 10] * 3} - Brave" for n in range(60)), times=60, each=1.0)
            self.assertEqual(len(desk.closed()), 1)
            self.assertLess(desk.closed()[0], 85)

    def test_a_flashing_page_is_found_after_many_tabs(self) -> None:
        with Desk(GAMING) as desk:
            desk.use("brave", self.WIKI, 300)
            self.turn(desk, *(f"Tab {'abcdefghijklmnopqrstuvwxyzabcdefghijklmnopqrstuvwxyz'[n:n + 5]}" for n in range(40)), times=40, each=0.1)
            self.turn(desk, "Team chat", "(1) New message", times=300)
            self.assertEqual(desk.closed(), [])
            self.assertAlmostEqual(desk.left(), 300, delta=5)

    def test_a_counter_does_not_hide_a_title_from_its_limit(self) -> None:
        with Desk({**GAMES, "matchType": "title", "pattern": "^Minecraft", "dailyMinutes": 5}) as desk:
            desk.use("brave", self.WIKI, 200)
            self.turn(desk, *(f"({n}) {self.WIKI}" for n in range(1, 50)), times=300, each=1.0)
            self.assertEqual(len(desk.closed()), 1)
            self.assertAlmostEqual(desk.closed()[0], 300, delta=5)

    def test_a_label_for_an_hour_ends_while_titles_change(self) -> None:
        for wait in (48, 50, 51, 52, 53, 55):
            with self.subTest(wait=wait), Desk({**GAMES, "matchType": "group", "pattern": "play"}) as desk:
                desk.use("brave", "Python Tutorial - Brave", 30).do("app_override", app="brave", group="playing", minutes=1).wait(wait)
                self.turn(desk, "Alpha page", "GitHub - pull request", "Gmail - Inbox", "Bcd", times=4, each=2.5)
                desk.turn("Python Tutorial - Brave", 900)
                self.assertEqual((desk.closed(), desk.daemon.active_group), ([], "work"))

    def test_the_clock_set_back_while_titles_change(self) -> None:
        for after in (1, 4, 8):
            with self.subTest(after=after), Desk(GAMING) as desk:
                desk.use("brave", self.WIKI, 300).turn("Pictures : reddit", 1)
                self.turn(desk, "Team chat", "(1) New message", times=after, each=1.0)
                desk.now -= 3600
                self.turn(desk, "Team chat", "(1) New message", times=30)
                self.assertNotEqual(desk.daemon.active_title, self.WIKI)
                self.assertEqual(desk.closed(), [])

    def test_a_spinner_is_not_another_page(self) -> None:
        with Desk(GAMING) as desk:
            desk.use("brave", "\u280b Python Tutorial - Brave", 60)
            self.turn(desk, "\u2819 Python Tutorial - Brave", "\u2839 Python Tutorial - Brave", times=100, each=0.5)
            desk.daemon._flush_span(desk.now)
            titles = {row[0] for row in desk.daemon.store.conn.execute("SELECT title FROM spans")}
            self.assertEqual(len(titles), 1)

    def test_going_to_a_window_with_a_spinner_counts(self) -> None:
        with Desk(GAMES) as desk:
            desk.use("steam", seconds=300).use("foot", "spin 0")
            self.turn(desk, *(f"spin {n}" for n in range(200)), times=200)
            self.assertEqual((desk.closed(), desk.daemon.active_app), ([], "foot"))
            self.assertAlmostEqual(desk.left(), 300, delta=3)


class TestRandomDays(LimitCase):
    """Hours of somebody doing anything at all, watched by a judge who knows only what is on the screen and what time is left.

    A window is closed by a limit only if a notice about that limit was there
    for half a minute, from today, and not from before time was given back or
    before the limit covered this very window. No window stays open much
    longer than the last notice said, either.
    """

    PAGES = ("Zxqv blorp - YouTube", "Python Tutorial for Beginners", "Pictures : reddit", "Zxqv blorp")
    APPS = (("steam", ""), ("lutris", ""), ("code", ""), ("mpv", "Film"), ("zxqv", "Blorp"), *(("brave", page) for page in PAGES))
    LIMITS = (
        GAMES, BY_BANK, GAMING, {**GAMING, "matchType": "group", "pattern": "play", "dailyMinutes": 25},
        {**GAMING, "matchType": "group", "pattern": "playing", "usePlayBank": True},
        {**GAMING, "mode": "block", "schedule": {"start": "18:40", "end": "20:00"}},
        {**GAMING, "matchType": "group", "pattern": "watching", "mode": "block"},
        {**GAMES, "pattern": "^(steam|brave)$", "mode": "remind", "action": "notify", "dailyMinutes": 5},
    )

    def day(self, seed: int) -> list:
        """What the judge has to say about one day."""
        rng = random.Random(seed)
        limits = [{**limit, "id": f"l{n}", "name": f"Limit {n}"} for n, limit in enumerate(rng.sample(self.LIMITS, rng.randint(1, 3)))]
        for limit in limits:
            if limit.get("mode", "timer") == "timer":
                limit["dailyMinutes"] = 0 if limit["dailyMinutes"] == 0 else rng.choice((1, 4, 10, 25))
            if rng.random() < 0.3:
                del limit["id"]
        with Desk(*limits, start=rng.choice(("18:00", "22:00")), playBank={**BANK, "dailyBasePlayMinutes": rng.choice((0, 3, 10))},
                  warningsMinutes=rng.choice(([5, 1], [5, 1], [], [1], [5], [30, 2]))) as desk:
            judge = Judge(desk)
            while desk.at < 4 * 3600:
                self.act(desk, rng, judge)
            return judge.complaints

    def act(self, desk: Desk, rng: random.Random, judge: "Judge") -> None:
        number = rng.randrange(len(desk.daemon.config["limits"]))
        rule = desk.daemon.config["limits"][number]
        dice = rng.random()
        if dice < 0.62:
            app, title = rng.choice(self.APPS)
            desk.use(app, title, rng.choice((4, 20, 60, 200, 600)))
        elif dice < 0.68:
            desk.leave(rng.choice((100, 250, 1200)))
        elif dice < 0.70:
            desk.sleep(rng.choice((30, 900)))
        elif dice < 0.74:
            desk.restart(gap=rng.choice((1, 200)), killed=rng.random() < 0.5)
        elif dice < 0.78 and desk.windows:
            label = rng.choice(("playing", "watching", "work", "auto"))
            judge.chosen = desk.at
            desk.do("override", group=label)
        elif dice < 0.83 and desk.windows:
            judge.chosen = desk.at
            desk.do("app_override", app=desk.front["app"], group=rng.choice(("neutral", "work", "playing", "auto")), minutes=rng.choice((1, 10)))
        elif dice < 0.86:
            desk.do("session", action=rng.choice(("start", "stop")), focus=10)
        elif dice < 0.90:
            desk.do("toggle_rule", ruleId=str(rule.get("id") or "")).wait(rng.choice((2, 300)))
        elif dice < 0.93:
            desk.do("set_enforcement", mode=rng.choice(("enforce", "enforce", "remind")))
        elif dice < 0.97:
            change = rng.choice(({"dailyMinutes": rng.choice((2, 10, 30))}, {"name": rule["name"] + "'"}, {"enabled": True}))
            desk.edit(lambda cfg: cfg["limits"][number].update(change))
        else:
            desk.edit(lambda cfg: cfg.update(warningsMinutes=rng.choice(([5, 1], [], [10]))))

    def test_no_window_is_closed_without_a_fair_notice(self) -> None:
        for seed in (*range(30), 56, 66, 110, 115, 129, 403):  # the last ones went wrong once
            with self.subTest(seed=seed):
                self.assertEqual(self.day(seed), [])


class Judge:
    """Looks at the screen after every turn of the daemon, and never at what the daemon remembers of its notices."""

    def __init__(self, desk: Desk) -> None:
        self.desk, self.complaints, self.chosen = desk, [], -1.0
        self.rules: dict = {}  # name as in the notices -> what is known about that limit
        self.windows: dict = {}  # (address, limit) -> (title, covered), and since when it is covered in spite of being open
        self.seen = 0
        tick = desk.tick

        def and_look() -> None:
            tick()
            self.look()

        desk.tick = and_look  # type: ignore[method-assign]

    def look(self) -> None:
        desk, daemon = self.desk, self.desk.daemon
        for event in desk.events[self.seen:]:
            limit = event.limit.rstrip("'")
            if event.kind == "note" and ("remaining" in event.text or "closes in" in event.text):
                self.rules.setdefault(limit, {})["notes"] = [*self.rules.get(limit, {}).get("notes", []), event.at]
            elif event.kind == "close":
                self.judge(limit, event)
        self.seen = len(desk.events)
        if not daemon._running:
            return
        _, bank = daemon._today_summary_with_live(desk.now)
        for rule in daemon.config["limits"]:
            known = self.rules.setdefault(rule["name"].rstrip("'"), {})
            known["mode"] = rule["mode"]
            if rule["mode"] != "block" and not desk.gone:  # what seems to be earned then is taken back
                self.follow_time(rule, known, bank)
            self.follow_window(rule)

    def follow_time(self, rule: dict, known: dict, bank: dict) -> None:
        """Notices from before time came back, or from yesterday, are worth nothing."""
        left = bank["earned_sec"] - bank["used_sec"] if rule["usePlayBank"] else float("inf")
        if rule["dailyMinutes"] or not rule["usePlayBank"]:
            left = min(left, rule["dailyMinutes"] * 60 - self.desk.daemon._rule_used_with_live(rule, self.desk.now))
        left, today = max(0.0, left), dt.date.fromtimestamp(self.desk.now)
        least = min(left, known.get("least", left))
        if left > least + 7 or known.get("today", today) != today:
            known.update(notes=[at for at in known.get("notes", []) if at >= self.desk.at], least=left)
        else:
            known["least"] = left if known.get("notes", [0])[-1:] == [self.desk.at] else least
        known["today"] = today

    def follow_window(self, rule: dict) -> None:
        """A window that was open before the limit covered it needs a notice from after that."""
        desk, daemon = self.desk, self.desk.daemon
        if not desk.windows or daemon.active_address != desk.front["address"]:
            return
        covered = rule["action"] == "close" and daemon._may_close(rule) and focusguard_core.rule_matches(
            rule, daemon.active_app, daemon.active_title, daemon.active_category, daemon.active_group, daemon.active_activity)
        if rule["mode"] == "block":  # a timer that comes into force is told about like any other
            covered = covered and rule["enabled"] and daemon.config["enforcementMode"] == "enforce" and focusguard_core.is_in_schedule(
                rule["schedule"], dt.datetime.fromtimestamp(desk.now))
        key = (daemon.active_address, rule["name"].rstrip("'"))
        title, was_covered, since = self.windows.get(key, (daemon.active_title, covered, None))
        if covered and not was_covered and title == daemon.active_title:
            since = desk.at if not (rule["mode"] == "block" and self.chosen == desk.at) else None
        self.windows[key] = (daemon.active_title, covered, since if covered else None)

    def judge(self, limit: str, event) -> None:
        known = self.rules.get(limit, {})
        notes = [at for at in known.get("notes", []) if at <= event.at - 29]
        address = next((a for (a, name), _ in reversed(list(self.windows.items())) if name == limit and a == self.last_front), None)
        since = self.windows.get((address, limit), (None, None, None))[2]
        if since is not None and not [at for at in notes if at >= since - 0.1]:
            self.complaints.append(f"{event.at}: {event.text} closed by {limit}, which covers it only since {since}")
        elif known.get("mode") != "block" and not notes:
            self.complaints.append(f"{event.at}: {event.text} closed by {limit} without a notice")

    @property
    def last_front(self) -> str:
        return self.desk.closed_address


if __name__ == "__main__":
    unittest.main()
