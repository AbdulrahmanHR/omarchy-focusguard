"""Unit tests for FocusGuard core logic, storage, rules, and exports."""

from __future__ import annotations

import csv
import datetime as dt
import importlib.util
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

PLUGIN_DIR = Path(__file__).resolve().parent.parent
BIN_DIR = PLUGIN_DIR / "bin"
if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))

from focusguard_core import (  # noqa: E402
    PRIVATE_WINDOW_TITLE,
    ActivityStore,
    Classifier,
    LimitEvaluator,
    PlayBank,
    ensure_config,
    is_in_schedule,
    is_private_window,
    load_default_config,
    normalize_group,
    redact_title_if_private,
)
from focusguard_ml import PersonalClassifier, extract_features  # noqa: E402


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
        self.assertEqual(cat_game, "Leisure > Gaming")
        self.assertEqual(grp_game, "play")

        cat_vid, grp_vid = self.clf.classify("firefox", "Funny Cats Compilation - YouTube")
        self.assertEqual(cat_vid, "Leisure > Video")
        self.assertEqual(grp_vid, "play")

    def test_coding_notes_social_communication_and_fallback(self) -> None:
        self.assertEqual(self.clf.classify("kitty", "bash"), ("Focus > Coding", "work"))
        self.assertEqual(self.clf.classify("obsidian", "Vault"), ("Focus > Notes & Reading", "work"))
        self.assertEqual(self.clf.classify("firefox", "r/linux - Reddit"), ("Leisure > Social", "play"))
        self.assertEqual(self.clf.classify("discord", "General"), ("Communication", "neutral"))
        self.assertEqual(self.clf.classify("mystery-app", "Untitled"), ("Uncategorized", "neutral"))

    def test_override_group_and_productivity_alias(self) -> None:
        self.assertEqual(normalize_group("productivity"), "work")
        self.assertEqual(normalize_group("PRODUCTIVITY"), "work")
        self.assertEqual(normalize_group("work"), "work")
        self.assertIsNone(normalize_group("unknown"))

        cat, grp = self.clf.classify("firefox", "Funny Cats - YouTube", override_group="work")
        self.assertEqual(cat, "Leisure > Video")
        self.assertEqual(grp, "work")

        cat2, grp2 = self.clf.classify("firefox", "Funny Cats - YouTube", override_group="productivity")
        self.assertEqual(cat2, "Leisure > Video")
        self.assertEqual(grp2, "work")

    def test_study_keywords_highest_priority(self) -> None:
        clf = Classifier(
            self.cfg["categories"],
            study_keywords=["CS301", "مراجعة", "  "],
        )
        # Beats Leisure > Video on YouTube
        cat, grp = clf.classify("brave-browser", "CS301 Week 4 Walkthrough - YouTube")
        self.assertEqual(cat, "Focus > Study & Research")
        self.assertEqual(grp, "work")

        # Case-insensitive & non-English substring
        cat2, grp2 = clf.classify("brave-browser", "مراجعة الفصل الأول - YouTube")
        self.assertEqual(cat2, "Focus > Study & Research")
        self.assertEqual(grp2, "work")

        # Even beats Leisure > Gaming regex when keyword matches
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

    def test_queries_and_exports(self) -> None:
        day_start = dt.datetime(2026, 5, 10, 9, 0, 0).timestamp()
        self.store.record_span(day_start, day_start + 1800, "code", "main.py", "Work > Coding", "work", False)
        self.store.record_span(day_start + 1800, day_start + 2400, "steam", "Steam", "Leisure > Gaming", "play", False)
        self.store.record_span(day_start + 2400, day_start + 2700, "steam", "Steam", "Leisure > Gaming", "play", True)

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
            "pattern": "^Leisure > Gaming$",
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
            "pattern": "^Leisure > Video$",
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
            "pattern": "^Leisure > Gaming$",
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
            category="Leisure > Gaming",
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
            category="Leisure > Gaming",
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
            category="Leisure > Gaming",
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
            category="Leisure > Gaming",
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
            category="Leisure > Gaming",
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
            category="Leisure > Gaming",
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
            category="Leisure > Video",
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
            category="Leisure > Gaming",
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
            self.assertEqual(cfg["schemaVersion"], 1)
            self.assertEqual(cfg["minDwellSeconds"], 3)
            self.assertEqual(cfg["enforcementMode"], "enforce")
            self.assertEqual(cfg["studyKeywords"], [])


class TestLegacyCategoryRename(unittest.TestCase):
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
            self.assertEqual([c["name"] for c in saved["categories"]], ["Focus > Coding", "Leisure > Gaming", "Playlists"])
            self.assertEqual(
                [r["pattern"] for r in saved["limits"]],
                ["^Leisure > Gaming$", "Play > Me", "^((?:Leisure|Play) > Video|(?:Leisure|Play) > Social)$",
                 r"(?i)\b(?:Leisure|Play)\s*>|^((?:Leisure|Play)|(?:Focus|Productivity)) > |Playlists"],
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
            self.assertEqual(names, ["Leisure > Gaming", "Focus > Coding"])


class TestDaemonAppOverride(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmp.name) / "config.json"
        self.db_path = Path(self.tmp.name) / "activity.db"
        self.daemon_mod = _load_daemon_module()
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
            # Start on Brave watching YouTube (normally Leisure > Video)
            self.daemon._handle_hypr_line("activewindowv2>>abc1")
            self.daemon._handle_hypr_line("activewindow>>brave-browser,Funny Cats - YouTube")
            self.assertEqual(self.daemon.active_category, "Leisure > Video")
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

            # Once expired, _evaluate_limits reverts Brave back to Leisure > Video
            self.daemon._evaluate_limits(now + 15.0)
            self.assertNotIn("brave-browser", self.daemon.app_overrides)
            self.assertEqual(self.daemon.active_category, "Leisure > Video")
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
            self.assertEqual(self.daemon.active_category, "Leisure > Video")
            self.assertEqual(self.daemon.active_group, "play")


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

    def test_extract_features_unicode_bigrams_trigrams_and_period(self) -> None:
        feats = extract_features("Brave-Browser", "CS301 مراجعة الكيمياء العضوية", hour=9)
        self.assertIn("app:brave-browser", feats)
        self.assertIn("cs301", feats)
        self.assertIn("مراجعة", feats)
        self.assertIn("الكيمياء", feats)
        self.assertIn("cs301_مراجعة", feats)
        self.assertIn("c3:cs3", feats)
        self.assertIn("period:morning", feats)

    def test_train_predict_override_ambiguous_stats_and_reset(self) -> None:
        # Below min_examples -> abstains
        self.model.train_example("brave-browser", "Dr. Ahmed Organic Chemistry - YouTube", "work", hour=10)
        lbl, conf, probs = self.model.predict("brave-browser", "Dr. Ahmed Organic Chemistry - YouTube", hour=10)
        self.assertIsNone(lbl)
        self.assertEqual(conf, 0.0)
        self.assertEqual(probs, {})

        # Train 3 more work (including Arabic) and 3 play examples on YouTube
        work_titles = [
            "الدكتور أحمد كيمياء عضوية الجزء الثاني - YouTube",
            "الدكتور أحمد شرح التفاعلات الكيميائية - YouTube",
            "CS301 Lab Walkthrough with Professor - YouTube",
        ]
        play_titles = [
            "MrBeast Crazy Challenge 100 Hours - YouTube",
            "Top 10 Funny Pranks Compilation - YouTube",
            "Streamer Reacts to Memes Live - YouTube",
        ]
        for t in work_titles:
            self.model.train_example("brave-browser", t, "productivity", hour=10, source="user")
        for t in play_titles:
            self.model.train_example("brave-browser", t, "play", hour=21, source="user")

        # Predict Arabic study YouTube video -> confident work
        pred_lbl, pred_conf, pred_probs = self.model.predict(
            "brave-browser", "الدكتور أحمد شرح الكيمياء العضوية - YouTube", hour=10
        )
        self.assertEqual(pred_lbl, "work")
        self.assertGreaterEqual(pred_conf, 0.72)
        self.assertAlmostEqual(sum(pred_probs.values()), 1.0, places=3)

        # Classifier overrides ambiguous Leisure > Video when ML is confident
        cat, grp, src, ml_grp, ml_conf = self.clf.classify_detailed(
            "brave-browser",
            "الدكتور أحمد شرح الكيمياء العضوية - YouTube",
            ml_model=self.model,
            hour=10,
            ml_config=self.cfg["ml"],
        )
        self.assertEqual(cat, "Focus > AI Learned")
        self.assertEqual(grp, "work")
        self.assertEqual(src, "ml")
        self.assertEqual(ml_grp, "work")
        self.assertGreaterEqual(ml_conf, 0.72)

        # Non-ambiguous category (Coding) still takes precedence over ML
        cat_code, grp_code, src_code, _, _ = self.clf.classify_detailed(
            "kitty",
            "MrBeast Funny Pranks",
            ml_model=self.model,
            hour=21,
            ml_config=self.cfg["ml"],
        )
        self.assertEqual(cat_code, "Focus > Coding")
        self.assertEqual(grp_code, "work")
        self.assertEqual(src_code, "rule")

        # Reload from DB preserves model predictions
        reloaded = PersonalClassifier(self.store.conn, min_examples=6)
        r_lbl, r_conf, _ = reloaded.predict(
            "brave-browser", "الدكتور أحمد شرح الكيمياء العضوية - YouTube", hour=10
        )
        self.assertEqual(r_lbl, "work")
        self.assertAlmostEqual(r_conf, pred_conf, places=4)

        # stats() returns counts and discriminative top tokens
        st = self.model.stats()
        self.assertEqual(st["totalExamples"], 7)
        self.assertEqual(st["userExamples"], 7)
        self.assertEqual(st["classCounts"]["work"], 4)
        self.assertEqual(st["classCounts"]["play"], 3)
        work_tok_names = [t["token"] for t in st["topTokens"]["work"]]
        play_tok_names = [t["token"] for t in st["topTokens"]["play"]]
        self.assertIn("الدكتور", work_tok_names)
        self.assertTrue(any(tok in play_tok_names for tok in ("mrbeast", "pranks", "funny", "memes")))

        # reset() clears DB and memory
        self.model.reset()
        self.assertEqual(self.model.stats()["totalExamples"], 0)
        self.assertEqual(self.model.predict("brave-browser", "الدكتور أحمد - YouTube"), (None, 0.0, {}))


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
            "Leisure > Video",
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
                "pattern": "^Leisure > Gaming$",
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
            self.assertEqual(self.daemon.active_category, "Leisure > Gaming")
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

    def test_afk_discards_pending_window(self) -> None:
        base = 1_700_000_000.0
        self.daemon.active_app = "code"
        self.daemon.active_title = "main.py"
        self.daemon.span_start_ts = base
        self.daemon._refresh_classification(base)

        with mock.patch.object(self.daemon_mod, "_emit"):
            self.daemon._handle_hypr_line("activewindow>>steam,Steam", now_ts=base + 5.0)
            self.assertIsNotNone(self.daemon.pending_window)
            self.daemon._handle_command({"cmd": "afk", "afk": True})
            self.assertIsNone(self.daemon.pending_window)
            self.assertTrue(self.daemon.is_afk)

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
        self.store.record_span(today_pm, today_pm + 300, "steam", "Steam", "Leisure > Gaming", "play", False)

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

    def test_bad_config_lists_fall_back_to_defaults(self) -> None:
        self.cfg_path.write_text(json.dumps({"categories": 5, "limits": None}), encoding="utf-8")
        cfg = ensure_config(self.cfg_path, PLUGIN_DIR / "default-config.json")
        self.assertEqual(cfg["categories"], self.cfg["categories"])
        self.assertIsInstance(cfg["limits"], list)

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
                "Leisure > Video",
                "play",
                False,
            )
            insights = store.query_insights(days=7, now_ts=now_ts)
            titles = [item["title"] for item in insights["reviewQueue"]]
            self.assertNotIn(PRIVATE_WINDOW_TITLE, titles)
            self.assertIn("Funny Cats - YouTube", titles)
        finally:
            store.close()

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
