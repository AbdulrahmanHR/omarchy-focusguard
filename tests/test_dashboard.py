"""Tests for the Dashboard server and the core pieces it saves and reads through."""

from __future__ import annotations

import concurrent.futures
import datetime as _dt
import http.client
import importlib.util
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

PLUGIN_DIR = Path(__file__).resolve().parent.parent
BIN_DIR = PLUGIN_DIR / "bin"
sys.path.insert(0, str(BIN_DIR))

import focusguard_core as core  # noqa: E402
from focusguard_core import (  # noqa: E402
    ActivityStore,
    LimitEvaluator,
    config_lock,
    ensure_config,
    rule_matches,
    save_config,
)

DEFAULTS = PLUGIN_DIR / "default-config.json"


def _load_dashboard():
    spec = importlib.util.spec_from_file_location("focusguard_dashboard_server", BIN_DIR / "focusguard-dashboard.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TempDirCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.cfg_path = self.dir / "config.json"


class TestConfigFile(TempDirCase):
    def _broken(self) -> list[Path]:
        return sorted(self.dir.glob("config.json.broken-*"))

    def test_unparsable_config_is_kept_when_a_save_replaces_it(self) -> None:
        for text in (b'{"limits": [oops', b"\xff\xfe not utf-8", b'["a list"]'):
            with self.subTest(text=text):
                self.cfg_path.write_bytes(text)
                cfg = ensure_config(self.cfg_path, DEFAULTS)
                self.assertTrue(cfg["categories"])
                self.assertEqual(self.cfg_path.read_bytes(), text, "loading must not touch the file")
                before = self._broken()
                save_config(cfg, self.cfg_path)
                new = [p for p in self._broken() if p not in before]
                self.assertEqual([p.read_bytes() for p in new], [text])
                self.assertEqual(json.loads(self.cfg_path.read_text("utf-8")), cfg)

    def test_good_and_empty_configs_leave_nothing_behind(self) -> None:
        ensure_config(self.cfg_path, DEFAULTS)
        save_config({"schemaVersion": 1}, self.cfg_path)
        self.cfg_path.write_text("")
        save_config({"schemaVersion": 1}, self.cfg_path)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["config.json"])

    def test_failure_to_keep_the_broken_file_stops_the_save(self) -> None:
        self.cfg_path.write_text("{broken")
        with mock.patch.object(core.os, "link", side_effect=OSError), mock.patch.object(
            core.os, "rename", side_effect=OSError
        ):
            with self.assertRaises(OSError):
                save_config({}, self.cfg_path)
        self.assertEqual(self.cfg_path.read_text(), "{broken")
        self.assertEqual([p.name for p in self.dir.iterdir()], ["config.json"])

    def test_parallel_saves_all_succeed(self) -> None:
        save_config({"n": -1}, self.cfg_path)
        with concurrent.futures.ThreadPoolExecutor(16) as pool:
            list(pool.map(lambda n: save_config({"n": n, "pad": "x" * 5000}, self.cfg_path), range(200)))
        self.assertIn(json.loads(self.cfg_path.read_text())["n"], range(200))
        self.assertEqual([p.name for p in self.dir.iterdir()], ["config.json"])

    def test_mode_and_symlink_survive_a_save(self) -> None:
        real = self.dir / "dotfiles" / "fg.json"
        real.parent.mkdir()
        real.write_text("{}")
        real.chmod(0o600)
        self.cfg_path.symlink_to(real)
        save_config({"a": 1}, self.cfg_path)
        self.assertTrue(self.cfg_path.is_symlink())
        self.assertEqual(json.loads(real.read_text()), {"a": 1})
        self.assertEqual(real.stat().st_mode & 0o777, 0o600)

    def test_config_lock_serializes_read_change_write(self) -> None:
        save_config({"n": 0}, self.cfg_path)

        def bump(_: int) -> None:
            with config_lock(self.cfg_path):
                n = json.loads(self.cfg_path.read_text())["n"]
                save_config({"n": n + 1}, self.cfg_path)

        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            list(pool.map(bump, range(60)))
        self.assertEqual(json.loads(self.cfg_path.read_text())["n"], 60)


class TestGroupRules(TempDirCase):
    def test_group_rule_matches_current_and_old_names(self) -> None:
        cases = {
            "chill": "play", "leisure": "play", "Leisure": "play", "play": "play", "^leisure$": "play",
            "focus": "work", "work": "work", "productivity": "work", "neutral": "neutral",
        }
        for pattern, group in cases.items():
            for actual in ("work", "play", "neutral"):
                rule = {"matchType": "group", "pattern": pattern}
                self.assertEqual(rule_matches(rule, "", "", "", actual), actual == group, (pattern, actual))
        either = {"matchType": "group", "pattern": "chill|neutral"}
        self.assertEqual([rule_matches(either, "", "", "", g) for g in ("work", "play", "neutral")], [False, True, True])
        self.assertFalse(rule_matches({"matchType": "group", "pattern": "chill"}, "", "", ""))

    def test_group_rule_counts_usage_and_closes(self) -> None:
        now = _dt.datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
        ts = now.timestamp()
        rule = {"id": "g", "enabled": True, "matchType": "group", "pattern": "chill", "mode": "timer",
                "dailyMinutes": 10, "action": "close"}
        with ActivityStore(self.dir / "a.db") as store:
            # The same window counted as Chill once and as Focus once.
            store.record_span(ts - 3000, ts - 2100, "brave", "Video", "Chill > Video", "play", False)
            store.record_span(ts - 2100, ts - 1200, "brave", "Video", "Chill > Video", "work", False)
            store.record_span(ts - 1200, ts - 600, "brave", "Video", "Chill > Video", "play", True)
            used = store.usage_for_rule_today(rule, ts)
            self.assertEqual(used, 900)
            app_rule = {"matchType": "app", "pattern": "brave"}
            self.assertEqual(store.usage_for_rule_today(app_rule, ts), 1800)
        for group, closes in (("play", True), ("work", False)):
            out = LimitEvaluator.evaluate([rule], "brave", "Video", "Chill > Video", group, now, used, None)
            self.assertEqual(out["should_close"], closes)


class TestTimeline(TempDirCase):
    def test_late_spans_are_kept_and_neighbours_joined(self) -> None:
        start = 1_800_000_000.0
        with ActivityStore(self.dir / "a.db") as store:
            rows = []
            for i in range(3000):
                group = "play" if (i // 10) % 2 else "work"
                rows.append((start + i * 20, start + i * 20 + (19 if i % 10 == 4 else 10), f"app{i % 10}", "t", "c", group, 0))
            rows.append((start + 80000, start + 80100, "late", "t", "c", "neutral", 0))
            store.conn.executemany(
                "INSERT INTO spans (start_ts, end_ts, app, title, category, group_name, is_afk) VALUES (?,?,?,?,?,?,?)", rows
            )
            spans = store.query_timeline(start, start + 86400)
            self.assertEqual(spans[-1]["app"], "late")
            self.assertEqual(len(spans), 301)
            self.assertEqual((spans[0]["group"], spans[0]["merged"], spans[0]["app"]), ("work", 10, "app4"))
            self.assertEqual(spans[0]["duration"], 109)
            self.assertEqual(sum(s.get("merged", 1) for s in spans), 3001)
            few = store.query_timeline(start, start + 200)
            self.assertEqual(len(few), 10)
            self.assertNotIn("merged", few[0])


class TestTheme(TempDirCase):
    def _theme(self, dash, **colors):
        path = self.dir / "colors.toml"
        path.write_text("".join(f'{k} = "{v}"\n' for k, v in colors.items()))
        return dash.load_omarchy_theme(path)

    def test_neutral_differs_and_text_reads(self) -> None:
        dash = _load_dashboard()
        themes = {
            "green accent": dict(background="#091713", lighter_background="#122922", foreground="#e8e4d8", muted="#6c8c81",
                                 accent="#4ac79a", green="#4ac79a", red="#de6b66", yellow="#dfb868", blue="#69a4d9"),
            "light": dict(background="#eff1f5", lighter_background="#dce0e8", foreground="#4c4f69", muted="#acb0be",
                          accent="#1e66f5", green="#40a02b", red="#d20f39", yellow="#df8e1d", blue="#1e66f5"),
            "red accent": dict(background="#0e0c0d", lighter_background="#1a1618", foreground="#eae2d6", muted="#7d7168",
                               accent="#df4548", green="#62b587", red="#df4548", yellow="#d8ad5c", blue="#6b9bd2"),
        }
        parsed = {name: self._theme(dash, **colors) for name, colors in themes.items()}
        parsed["no theme file"] = dash.load_omarchy_theme(self.dir / "missing.toml")
        for name, theme in parsed.items():
            with self.subTest(name):
                for other in ("green", "red"):
                    self.assertGreaterEqual(dash._color_distance(theme["neutral"], theme[other]), 15)
                for key in ("muted", "accent-text", "green-text", "red-text", "yellow-text", "neutral-text"):
                    for back in (theme["bg"], theme["surface"]):
                        self.assertGreaterEqual(dash._contrast(theme[key], back), 4.5, (key, back))
                for key in ("green", "red"):
                    second = theme[f"{key}-2"]
                    self.assertGreaterEqual(dash._color_distance(theme[key], second), 15, key)
                    self.assertGreaterEqual(dash._contrast(second, theme["surface"]), 3, key)
                self.assertGreaterEqual(dash._contrast(theme["on-accent"], theme["accent"]), 4.5)
        self.assertEqual(parsed["green accent"]["neutral"], "#69a4d9")
        self.assertEqual(parsed["light"]["neutral"], "#1e66f5")


class TestServer(TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        self.dash = dash = _load_dashboard()
        db_path = self.dir / "a.db"
        for target, value in {
            "ensure_config": lambda: ensure_config(self.cfg_path, DEFAULTS),
            "save_config": lambda cfg: save_config(cfg, self.cfg_path),
            "config_lock": lambda: config_lock(self.cfg_path),
            "ActivityStore": lambda: ActivityStore(db_path),
        }.items():
            patcher = mock.patch.object(dash, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.db_path = db_path
        self.server = dash.DashboardServer(("127.0.0.1", 0))
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, method: str, path: str, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=10)
        try:
            conn.request(method, path, None if body is None else json.dumps(body), headers or {})
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    def edit(self, **edit):
        return self.request("POST", "/api/config", {"edit": edit})

    def config(self):
        return json.loads(self.cfg_path.read_text("utf-8"))

    def test_rule_edits_leave_the_other_rules_alone(self) -> None:
        cfg = ensure_config(self.cfg_path, DEFAULTS)
        # Elsewhere, after the page opened: one rule deleted, one added, one field changed.
        cfg["limits"] = [r for r in cfg["limits"] if r["id"] != "video-remind"]
        cfg["limits"].append({"id": "new", "name": "New", "mode": "timer", "pattern": "x"})
        cfg["limits"][0]["dailyMinutes"] = 99
        save_config(cfg, self.cfg_path)

        status, out = self.edit(list="limits", op="update", key="gaming-timer", set={"mode": "remind"})
        self.assertEqual(status, 200)
        rules = {r["id"]: r for r in self.config()["limits"]}
        self.assertEqual(set(rules), {"gaming-timer", "gaming-study-block", "social-timer", "new"})
        self.assertEqual((rules["gaming-timer"]["mode"], rules["gaming-timer"]["dailyMinutes"]), ("remind", 99))
        self.assertEqual(rules["gaming-timer"]["action"], "close", "a mode change keeps the action")
        self.assertEqual(out["config"]["limits"], self.config()["limits"])

        before = self.cfg_path.read_bytes()
        for op in ("update", "delete"):
            status, out = self.edit(list="limits", op=op, key="video-remind", was={"name": "Video Reminder"}, set={"enabled": False})
            self.assertEqual(status, 400)
            self.assertIn("'Video Reminder' was removed", out["error"])
        self.assertEqual(self.cfg_path.read_bytes(), before)

        self.assertEqual(self.edit(list="limits", op="delete", key="new")[0], 200)
        self.assertEqual(self.edit(list="limits", op="add", item={"id": "social-timer", "name": "Twice"})[0], 400)
        group = {"id": "g", "name": "G", "matchType": "group", "pattern": "games"}
        self.assertEqual(self.edit(list="limits", op="add", item=group)[0], 400)
        self.assertEqual(self.edit(list="limits", op="add", item={**group, "pattern": "Chill"})[0], 200)
        self.assertEqual(
            [r["id"] for r in self.config()["limits"]], ["gaming-timer", "gaming-study-block", "social-timer", "g"]
        )

    def test_keyword_and_category_edits(self) -> None:
        for word in ("calculus", "CS50"):
            self.assertEqual(self.edit(list="studyKeywords", op="add", item=word)[0], 200)
        self.assertEqual(self.edit(list="studyKeywords", op="add", item="cs50")[0], 400)
        self.assertEqual(self.edit(list="studyKeywords", op="delete", key="calculus")[0], 200)
        self.assertEqual(self.edit(list="studyKeywords", op="delete", key="calculus")[0], 400)
        self.assertEqual(self.config()["studyKeywords"], ["CS50"])

        # Two categories may share a name; "was" says which one.
        first = {"name": "Twin", "group": "work", "appRegex": "a"}
        second = {"name": "Twin", "group": "work", "appRegex": "b"}
        for item in (first, second):
            self.assertEqual(self.edit(list="categories", op="add", item=item)[0], 200)
        self.assertEqual(self.edit(list="categories", op="delete", key="Twin")[0], 400)
        self.assertEqual(self.edit(list="categories", op="delete", key="Twin", was=second)[0], 200)
        self.assertEqual([c for c in self.config()["categories"] if c["name"] == "Twin"], [first])
        self.assertEqual(self.edit(list="categories", op="add", item={"name": "Bad", "group": "x"})[0], 400)

    def test_group_rule_takes_an_activity(self) -> None:
        rule = {"name": "Games", "matchType": "group"}
        for i, pattern in enumerate(("playing", "Chilling", "studying|neutral")):
            self.assertEqual(self.edit(list="limits", op="add", item={**rule, "id": f"g{i}", "pattern": pattern})[0], 200, pattern)
        status, out = self.edit(list="limits", op="add", item={**rule, "id": "bad", "pattern": "gaming"})
        self.assertEqual(status, 400)
        self.assertIn("playing", out["error"])

    def test_category_activity(self) -> None:
        def saved(name):
            return next(c for c in self.config()["categories"] if c["name"] == name)

        item = {"name": "Mine", "group": "work", "appRegex": "a"}
        for bad in ("playing", "gaming", 3):
            self.assertEqual(self.edit(list="categories", op="add", item={**item, "activity": bad})[0], 400, bad)
        self.assertEqual(self.edit(list="categories", op="add", item={**item, "group": "neutral", "activity": "working"})[0], 400)
        self.assertEqual(self.edit(list="categories", op="add", item={**item, "group": "studying"})[0], 400)
        self.assertEqual(self.edit(list="categories", op="add", item={**item, "activity": "Studying"})[0], 200)
        self.assertEqual(saved("Mine")["activity"], "studying")

        def update(**fields):
            return self.edit(list="categories", op="update", key="Mine", set=fields)[0]

        self.assertEqual(update(priority=7), 200)
        self.assertEqual(saved("Mine"), {**item, "activity": "studying", "priority": 7}, "other edits keep the activity")
        self.assertEqual(update(activity="chilling"), 400)
        self.assertEqual(update(activity="working"), 200)
        self.assertEqual(saved("Mine")["activity"], "working")
        self.assertEqual(update(group="play"), 200)
        self.assertNotIn("activity", saved("Mine"), "an activity does not follow into another group")
        self.assertEqual(update(activity="playing"), 200)
        self.assertEqual(update(activity=None), 200)
        self.assertNotIn("activity", saved("Mine"))

        whole = self.config()
        whole["categories"][0]["activity"] = "chilling"
        self.assertEqual(self.request("POST", "/api/config", whole)[0], 400)

    def test_teach_takes_activities_and_groups(self) -> None:
        now = _dt.datetime.now().timestamp()
        start = max(core.local_day_bounds(now)[0], now - 600)
        with ActivityStore(self.db_path) as store:
            store.record_span(start, now, "brave", "Quiet evening zzz", "Uncategorized", "neutral", False)
        cases = [("studying", "work", "studying"), ("Chilling", "play", "chilling"), ("neutral", "neutral", None), ("focus", "work", None)]
        for label, group, activity in cases:
            status, out = self.request("POST", "/api/ml/teach", {"app": "brave", "title": "Quiet evening zzz", "label": label})
            self.assertEqual(status, 200, out)
            self.assertGreaterEqual(out["relabeled"], 1)
            _, seen = self.request("GET", "/api/overview?range=today")
            self.assertEqual(seen["topTitles"][0]["group"], group)
            if activity:
                self.assertEqual({seen[k][0]["activity"] for k in ("topTitles", "topApps", "timeline")}, {activity})
                self.assertEqual(out["ml"]["activityCounts"][activity], 1)
                self.assertGreater(seen["summary"]["activities"][activity], 0)
                self.assertEqual(seen["daily"][-1]["activities"], seen["summary"]["activities"])
        self.assertEqual(self.request("POST", "/api/ml/teach", {"app": "brave", "title": "x", "label": "gaming"})[0], 400)

    def test_sound_profiles(self) -> None:
        sound = self.dash.focusguard_sound
        listed = [
            {"id": "gentle", "name": "Gentle", "description": "", "custom": False},
            {"id": "mine", "name": "Mine", "description": "", "custom": True},
        ]
        with mock.patch.object(sound, "profiles", lambda: listed), mock.patch.object(
            sound, "current_output", lambda: {"id": "hp", "name": "Headphones"}
        ), mock.patch.object(sound, "play", return_value=True) as play:
            _, out = self.request("GET", "/api/sounds")
            self.assertEqual(out, {"profiles": listed, "events": sound.SOUNDS, "output": {"id": "hp", "name": "Headphones"}})

            self.assertEqual(self.request("POST", "/api/sound", {"name": "break", "volume": 30, "profile": "mine"})[1], {"ok": True})
            play.assert_called_once_with("break", 30, "mine")
            for bad in ({"name": "x"}, {"name": ["break"]}, {"name": "break", "volume": "9"}, {"name": "break", "profile": 1}, []):
                self.assertEqual(self.request("POST", "/api/sound", bad)[0], 400, bad)
            self.assertEqual(play.call_count, 1)

            def choose(**coach):
                return self.request("POST", "/api/config", {"changes": {"coach": coach}})[0]

            self.assertEqual(choose(soundProfile="mine"), 200)
            self.assertEqual(self.config()["coach"]["soundProfile"], "mine")
            for bad in ("gone", "../x", 5, None):
                self.assertEqual(choose(soundProfile=bad), 400, bad)
            listed.pop()  # Its folder was deleted: other settings still save, and the choice stays.
            self.assertEqual(choose(soundVolume=40), 200)
            coach = self.config()["coach"]
            self.assertEqual((coach["soundProfile"], coach["soundVolume"]), ("mine", 40))

            hp, speaker = {"name": "Headphones", "volume": 25}, {"name": "Speaker", "volume": 70}
            for output, saved in (("hp", {**hp, "volume": 90}), ("sp", speaker), ("hp", hp)):
                self.assertEqual(choose(soundVolumes={output: saved}), 200)
            self.assertEqual(self.config()["coach"]["soundVolumes"], {"hp": hp, "sp": speaker})
            for bad in ([], 5, None, {"hp": 5}, {"hp": {"volume": 5}}, {"hp": {**hp, "volume": 4}}, {"hp": {**hp, "volume": True}}):
                self.assertEqual(choose(soundVolumes=bad), 400, bad)
            self.assertEqual(self.config()["coach"]["soundVolumes"], {"hp": hp, "sp": speaker})

    def test_whole_lists_and_malformed_edits_are_refused(self) -> None:
        ensure_config(self.cfg_path, DEFAULTS)
        before = self.cfg_path.read_bytes()
        for body in (
            {"changes": {"limits": []}}, {"changes": []}, {"edit": None}, {"edit": {"list": "playBank", "op": "add"}},
            {"edit": {"list": "limits", "op": "move", "key": "gaming-timer"}},
            {"edit": {"list": "limits", "op": "update", "key": "gaming-timer"}},
            {"edit": {"list": "limits", "op": "update", "key": "gaming-timer", "set": {"id": "x"}}},
            {"edit": {"list": "limits", "op": "update", "key": "gaming-timer", "set": {"mode": "never"}}},
            {"edit": {"list": "limits", "op": "update", "key": "gaming-timer", "set": {"dailyMinutes": "9"}}},
        ):
            self.assertEqual(self.request("POST", "/api/config", body)[0], 400, body)
        self.assertEqual(self.cfg_path.read_bytes(), before)

    def test_parallel_edits_are_all_saved(self) -> None:
        ensure_config(self.cfg_path, DEFAULTS)
        words = [f"word{i}" for i in range(24)]
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            codes = list(pool.map(lambda w: self.edit(list="studyKeywords", op="add", item=w)[0], words))
        self.assertEqual(set(codes), {200})
        self.assertEqual(sorted(self.config()["studyKeywords"]), sorted(words))

    def test_model_settings_change_one_at_a_time(self) -> None:
        self.assertEqual(self.request("POST", "/api/ml/settings", {"enabled": False})[0], 200)
        self.assertEqual(self.request("POST", "/api/ml/settings", {"confidenceThreshold": 0.9})[0], 200)
        self.assertEqual(self.config()["ml"], {"enabled": False, "confidenceThreshold": 0.9})
        self.assertEqual(self.request("POST", "/api/ml/settings", {"confidenceThreshold": "high"})[0], 400)

    def test_edit_of_a_broken_config_keeps_the_original(self) -> None:
        self.cfg_path.write_text("{ my rules, one comma too many,, }")
        self.assertEqual(self.edit(list="studyKeywords", op="add", item="exam")[0], 200)
        kept = list(self.dir.glob("config.json.broken-*"))
        self.assertEqual([p.read_text() for p in kept], ["{ my rules, one comma too many,, }"])
        self.assertEqual(self.config()["studyKeywords"], ["exam"])

    def test_posts_from_other_origins_are_rejected(self) -> None:
        ensure_config(self.cfg_path, DEFAULTS)
        port = self.server.port
        body = {"edit": {"list": "studyKeywords", "op": "add", "item": "evil"}}
        for origin in ("https://evil.example", "null", f"http://127.0.0.1:{port + 1}", f"https://127.0.0.1:{port}", ""):
            self.assertEqual(self.request("POST", "/api/config", body, {"Origin": origin})[0], 403, origin)
        self.assertNotIn("evil", self.cfg_path.read_text())
        for origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
            self.assertEqual(self.request("POST", "/api/heartbeat", {}, {"Origin": origin})[0], 200, origin)
        self.assertEqual(self.request("POST", "/api/heartbeat", {})[0], 200)

    def test_timeline_shows_today_in_every_range(self) -> None:
        now = _dt.datetime.now().timestamp()
        day_start, _ = core.local_day_bounds(now)
        with ActivityStore(self.db_path) as store:
            store.conn.executemany(
                "INSERT INTO spans (start_ts, end_ts, app, title, category, group_name) VALUES (?,?,'old','t','c','work')",
                [(day_start - 200000 + i * 60, day_start - 200000 + i * 60 + 30) for i in range(1500)],
            )
            store.conn.execute(
                "INSERT INTO spans (start_ts, end_ts, app, title, category, group_name) VALUES (?,?,'today','t','c','work')",
                (day_start, now),
            )
            store.conn.commit()
        for name in ("today", "week", "month"):
            _, out = self.request("GET", f"/api/overview?range={name}")
            self.assertEqual([s["app"] for s in out["timeline"]], ["today"], name)


if __name__ == "__main__":
    unittest.main()
