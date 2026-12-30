"""Limits that close windows, tried on a pretend desktop: nobody loses a window without having been told."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
