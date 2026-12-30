"""Tests for the labels users add, rename, and remove: the rules, the model, stored time, and the command line."""

from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

PLUGIN_DIR = Path(__file__).resolve().parent.parent
BIN_DIR = PLUGIN_DIR / "bin"
if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))

import focusguard_core as core  # noqa: E402
from focusguard_core import (  # noqa: E402
    ACTIVITIES,
    ACTIVITY_SURE,
    ActivityStore,
    Classifier,
    edit_labels,
    ensure_config,
    labels,
    read_label,
    rule_matches,
    save_config,
    use_labels,
)
from focusguard_labels import MAX_PER_GROUP, Labels, clean_name  # noqa: E402
from focusguard_ml import PersonalClassifier  # noqa: E402

THESIS = {"id": "my-thesis-3f2a", "label": "Thesis", "group": "work"}


class LabelCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(use_labels, None)
        self.dir = Path(tmp.name)
        self.cfg: dict = {}

    def add(self, label, group="work"):
        return edit_labels(self.cfg, {"op": "add", "item": {"label": label, "group": group}})

    def change(self, op, key, **extra):
        return edit_labels(self.cfg, {"op": op, "key": key, **extra})

    def refused(self, words, op, key=None, **extra):
        before = json.dumps(self.cfg)
        with self.assertRaises(ValueError) as caught:
            edit_labels(self.cfg, {"op": op, "key": key, **extra})
        self.assertIn(words, str(caught.exception))
        self.assertEqual(json.dumps(self.cfg), before, "a refused edit changes nothing")


class TestRules(LabelCase):
    def test_without_the_key_there_are_the_built_in_ones(self) -> None:
        for config in (None, {}, {"activities": []}):
            now = use_labels(config)
            self.assertEqual(now.visible, tuple(ACTIVITIES))
            self.assertEqual({a: now.resolve(a) for a in ACTIVITIES}, {a: a for a in ACTIVITIES})
            self.assertEqual((now.custom, now.removed()), ({}, []))
        self.assertNotIn("activities", core.load_default_config())

    def test_add_rename_remove_restore(self) -> None:
        act = self.add("  My   Thesis ")
        self.assertRegex(act, r"^my-my-thesis-[0-9a-f]{4}$")
        self.assertEqual(self.cfg["activities"], [{"id": act, "label": "My Thesis", "group": "work"}])
        self.assertEqual(labels().visible_in["work"], ("coding", "writing", "studying", "working", act))
        self.change("rename", act, label="Diploma")
        self.change("rename", "coding", label="Programming")
        self.assertEqual((labels().name(act), labels().name("coding")), ("Diploma", "Programming"))
        self.change("remove", act, into="coding")
        self.assertEqual(labels().removed(), [{"id": act, "label": "Diploma", "group": "work", "into": "coding", "builtin": False}])
        self.change("rename", "coding", label="")
        self.change("restore", act)
        self.assertEqual(self.cfg["activities"], [{"id": act, "label": "Diploma", "group": "work"}])
        self.change("remove", "errands", into=None)
        self.assertEqual(self.cfg["activities"][1], {"id": "errands", "removed": True, "into": None})
        self.change("restore", "errands")
        self.assertEqual(len(self.cfg["activities"]), 1, "only what differs from the built-in labels is kept")

    def test_names(self) -> None:
        for good in ("x", "أطروحة التخرج", "🧪", "👩‍💻 Kod", "İş yeri", "e" + "\u0301" * 1 + "tude", "a" * 18, "<b>&"):
            self.add(good)
            self.cfg.clear()
        for bad in ("", "   ", None, 5, "a" * 19, "a\nb", "a\x00b", "a\u202eb", "a\u2066b", "a\ud800", "\u200d", "\ufeffa b", ["x"], "\u3164", "\u2800 \u115f"):
            self.refused("name", "add", item={"label": bad, "group": "work"})
        for used in ("coding", "CODING", "Ｃoding", "gaming", "Focus", "chill", "neutral", "Leisure", "work", "not counted", "auto"):
            self.refused("Choose another name", "add", item={"label": used, "group": "play"})
        self.assertEqual(clean_name("e\u0301"), "é")
        for group in ("coding", None, "x", []):
            self.refused("group", "add", item={"label": "Fine", "group": group})
        self.refused("group", "add", item=None)
        self.refused("already a label", "rename", "coding", label="writing")
        self.refused("name", "rename", self.add("Mine"), label="")

    def test_a_name_is_free_again_once_its_label_is_removed_or_renamed(self) -> None:
        self.change("remove", "errands", into=None)
        mine = self.add("Errands", "work")
        self.assertEqual((read_label("errands"), read_label("Errands")), (mine, mine))
        self.refused("already a label", "restore", "errands")
        self.change("rename", "coding", label="Programming")
        other = self.add("Coding", "play")
        self.refused("already a label", "rename", "coding", label="")
        self.assertEqual(read_label("coding"), "coding", "the id of a visible label comes first")
        self.assertEqual(labels().named("CODING"), other)

    def test_room_and_the_last_label(self) -> None:
        mine = [self.add(f"L{n}", "work") for n in range(MAX_PER_GROUP - 4)]
        self.refused("Focus already has 6 labels", "add", item={"label": "More", "group": "work"})
        self.change("remove", mine[0], into="coding")
        more = self.add("More")
        self.refused("Remove one first", "restore", mine[0])
        for act in ("coding", "writing", "studying", mine[1], more):
            self.change("remove", act, into="working")
        self.refused("at least one", "remove", "working", into="coding")
        for act in ("messaging", "worship", "errands"):
            self.change("remove", act, into=None)
        self.assertEqual(labels().visible_in["neutral"], ())

    def test_where_the_time_of_a_removed_label_may_go(self) -> None:
        for into in (None, "coding", "playing", "gone", "work", "", 5, ["working"]):
            self.refused("Focus label" if into is None else "another label in Focus", "remove", "coding", into=into)
        self.change("remove", "writing", into="coding")
        self.refused("another label in Focus", "remove", "studying", into="writing")
        self.refused("already removed", "remove", "writing", into="working")
        self.refused("not removed", "restore", "coding")
        for op in ("rename", "remove", "restore"):
            self.refused("not there any more", op, "my-gone-0000", label="x")
        self.refused("can be added", "move", "coding")

    def test_removed_labels_are_followed_through_chains(self) -> None:
        self.change("remove", "writing", into="coding")
        self.change("remove", "coding", into="studying")
        self.assertEqual((labels().resolve("writing"), labels().resolve("coding")), ("studying", "studying"))
        self.change("restore", "coding")
        self.assertEqual(labels().resolve("writing"), "coding")
        # The group's own fallback can be removed too, and then what takes its place is one.
        self.change("remove", "working", into="coding")
        self.assertEqual((labels().default("work"), core.settled_activity(None, "work")), ("coding", "coding"))
        self.change("remove", "messaging", into="errands")
        self.change("remove", "errands", into=None)
        self.assertIsNone(labels().resolve("messaging"))
        self.assertEqual(read_label("messaging"), "neutral")

    def test_ids_are_never_used_again(self) -> None:
        with mock.patch.object(core.secrets, "token_hex", side_effect=["aaaa", "aaaa", "aaaa", "bbbb"]):
            first = self.add("Thesis")
            self.change("remove", first, into="working")
            second = self.add("Thesis")
        self.assertEqual((first, second), ("my-thesis-aaaa", "my-thesis-bbbb"))
        self.assertRegex(self.add("أطروحة"), r"^my--[0-9a-f]{4}$")

    def test_a_label_in_use_stays(self) -> None:
        mine = self.add("Thesis")
        self.cfg["limits"] = [
            {"id": "a", "name": "Fun", "matchType": "group", "pattern": "^gaming$", "enabled": False},
            {"id": "b", "name": "Both", "matchType": "group", "pattern": f"^(coding|{mine})$"},
            {"id": "c", "name": "All", "matchType": "group", "pattern": "chill"},
            {"id": "d", "name": "Old", "matchType": "group", "pattern": "chilling"},
            {"id": "e", "matchType": "group", "pattern": "(oops"}, {"matchType": "group", "pattern": 5}, "junk",
        ]
        self.cfg["categories"] = [
            {"name": "Mail", "group": "neutral", "activity": "messaging"}, None,
            {"id": "app-label:steam", "app": "Steam", "name": "Chill > Steam", "group": "play", "activity": "playing"},
        ]
        self.refused('is used by the limit "Fun". Change', "remove", "playing", into="browsing")
        self.refused('the limit "Both"', "remove", mine, into="working")
        self.refused('the limit "Both"', "remove", "coding", into="working")
        self.refused('the limit "Old"', "remove", "watching", into="playing")
        self.refused('the matching rule "Mail"', "remove", "messaging", into=None)
        self.change("rename", "playing", label="Games")
        self.change("remove", "studying", into="working")
        # An app labelled as a whole does not hold its label back, and keeps the raw one.
        del self.cfg["limits"][0]
        self.change("remove", "playing", into="browsing")
        self.assertEqual(self.cfg["categories"][2]["activity"], "playing")
        self.cfg["limits"] = [{"id": "app-label:x", "matchType": "group", "pattern": "coding"}]
        self.refused("used by a limit without a name. Change", "remove", "coding", into="working")


class TestDamagedConfig(LabelCase):
    def test_bad_entries_are_skipped_and_the_rest_is_used(self) -> None:
        for junk in ("x", 5, None, {"id": "coding"}, True):
            self.assertEqual(Labels(junk).visible, tuple(ACTIVITIES))
        now = Labels([
            None, 5, "coding", [], {}, {"id": None}, {"id": ["coding"], "label": "A"}, {"id": "coding", "label": 7},
            {"id": "my-a-0001", "label": "A"}, {"id": "my-b-0001", "label": "B", "group": "coding"},
            {"id": "my-c-0001", "label": "\u202e", "group": "work"}, {"id": "my-d-0001", "label": "D", "group": ["work"]},
            {"id": "play", "label": "P", "group": "work"}, {"id": "gaming", "label": "P", "group": "work"},
            {"id": "MY-E-0001", "label": "E", "group": "work"}, {"id": "errands", "removed": "yes"},
            {"id": "writing", "label": "Essays"}, {"id": "writing", "label": "Again"}, THESIS,
        ])
        self.assertEqual(now.visible, ("coding", "writing", "studying", "working", THESIS["id"], *list(ACTIVITIES)[4:]))
        self.assertEqual(now.custom, {"writing": "Essays", THESIS["id"]: "Thesis"})

    def test_an_entry_written_twice_can_still_be_restored(self) -> None:
        gone = {"id": "errands", "removed": True, "into": None}
        self.cfg = {"activities": [dict(gone), THESIS, dict(gone)]}
        self.change("restore", "errands")
        self.assertEqual((self.cfg["activities"], "errands" in labels().visible), ([THESIS], True))

    def test_half_an_emoji_does_not_stop_a_save(self) -> None:
        path = self.dir / "config.json"
        path.write_text('{"schemaVersion": 2, "activities": [{"id": "coding", "label": "\\ud83d"}]}')
        cfg = ensure_config(path)
        self.assertEqual(labels().name("coding"), "Coding")
        save_config(cfg, path)
        self.assertEqual(json.loads(path.read_text())["activities"], [{"id": "coding", "label": "\ud83d"}])

    def test_threads_do_not_change_each_others_labels(self) -> None:
        with ThreadPoolExecutor(1) as pool:
            use_labels({"activities": [THESIS]})
            pool.submit(use_labels, None).result()
        self.assertIn(THESIS["id"], labels().visible)

    def test_cycles_and_missing_targets_go_to_the_default(self) -> None:
        now = Labels([
            {"id": "coding", "removed": True, "into": "writing"}, {"id": "writing", "removed": True, "into": "coding"},
            {"id": "studying", "removed": True, "into": "studying"}, {"id": "playing", "removed": True, "into": "coding"},
            {"id": "watching", "removed": True}, {"id": "worship", "removed": True, "into": "my-gone-0001"},
            {"id": "errands", "removed": True, "into": ["x"]},
        ])
        self.assertEqual({a: now.resolve(a) for a in ("coding", "writing", "studying")}, dict.fromkeys(("coding", "writing", "studying"), "working"))
        self.assertEqual((now.resolve("playing"), now.resolve("watching")), ("browsing", "browsing"))
        self.assertEqual((now.resolve("worship"), now.resolve("errands"), now.resolve("messaging")), (None, None, "messaging"))
        # The default itself in a circle, with one label left.
        now = Labels([{"id": "working", "removed": True, "into": "coding"}, {"id": "coding", "removed": True, "into": "working"},
                      {"id": "writing", "removed": True, "into": "coding"}])
        self.assertEqual((now.default("work"), now.resolve("writing")), ("studying", "studying"))

    def test_a_group_never_ends_up_empty(self) -> None:
        now = Labels([{"id": a, "removed": True, "into": None} for a in ACTIVITIES])
        self.assertEqual(now.visible, ("working", "browsing"))
        self.assertEqual({now.resolve(a) for a in ACTIVITIES}, {"working", "browsing", None})

    def test_names_in_use_and_too_many_labels(self) -> None:
        many = [{"id": f"my-x-000{n}", "label": f"X{n}", "group": "work"} for n in range(4)]
        self.cfg = {"activities": [{"id": "coding", "label": "Focus"}, {"id": "writing", "label": "studying"}, *many,
                                   {"id": "my-y-0001", "label": "GAMING", "group": "play"}]}
        now = use_labels(self.cfg)
        self.assertEqual((now.name("coding"), now.name("writing")), ("Coding", "Writing"))
        self.assertEqual(now.visible_in["work"], ("coding", "writing", "studying", "working", "my-x-0000", "my-x-0001"))
        # What does not fit is not lost: it can be fixed and put back.
        self.assertEqual([r["id"] for r in now.removed()], ["my-x-0002", "my-x-0003", "my-y-0001"])
        self.change("rename", "my-y-0001", label="Chess")
        self.assertIn("my-y-0001", labels().visible)
        self.change("remove", "my-x-0000", into="coding")
        self.assertIn("my-x-0002", labels().visible)

    def test_a_damaged_file_is_left_alone(self) -> None:
        path = self.dir / "config.json"
        for value in ("junk", 5, {"a": 1}, [None, {"id": 5}, {"id": "coding", "removed": True, "into": "coding"}]):
            text = json.dumps({"schemaVersion": 2, "activities": value})
            path.write_text(text)
            ensure_config(path)
            self.assertEqual(path.read_text(), text)
            with ActivityStore(self.dir / "a.db") as store:
                store.record_span(1000, 2000, "code", "x", "C", "work", False, activity="coding")
                self.assertEqual(sum(store.query_summary(0, 5000)["activities"].values()), store.query_summary(0, 5000)["workSec"])
        # An edit keeps the entries it does not understand.
        cfg = {"activities": [None, {"id": 5}, {"id": "coding", "label": "Dev", "note": "mine"}]}
        edit_labels(cfg, {"op": "remove", "key": "coding", "into": "working"})
        self.assertEqual(cfg["activities"], [None, {"id": 5}, {"id": "coding", "label": "Dev", "note": "mine", "removed": True, "into": "working"}])


class TestLimits(LabelCase):
    def hits(self, pattern, activity, group):
        return rule_matches({"matchType": "group", "pattern": pattern}, "", "", "", group, activity)

    def test_a_removed_label_counts_in_the_limit_of_the_one_that_took_its_place(self) -> None:
        self.assertFalse(self.hits("browsing", "watching", "play"))
        self.change("remove", "watching", into="browsing")
        for pattern in ("browsing", "^(playing|browsing)$"):
            self.assertTrue(self.hits(pattern, "watching", "play"))
        self.assertFalse(self.hits("playing", "watching", "play"))
        self.assertFalse(self.hits("browsing", None, "play"), "only the group is known")
        # Written by hand for a removed label, a limit neither grows nor stops.
        self.assertTrue(self.hits("watching", "watching", "play"))
        self.assertFalse(self.hits("watching", "browsing", "play"))

    def test_the_words_in_a_label_do_not_make_a_limit_match(self) -> None:
        for name, group in (("Homework", "neutral"), ("Play date", "work"), ("Focus group", "play")):
            act = self.add(name, group)
            for pattern in ("work|play|focus", "(play|chill)", "work|zzz", "date|group|my"):
                rule = {"matchType": "group", "pattern": pattern}
                self.assertEqual(self.hits(pattern, act, group), rule_matches(rule, "", "", "", group, None), (name, pattern))
            for pattern in (act, f"^{act}$", f"^(coding|{act})$", act.replace("-", "\\-")):
                self.assertTrue(self.hits(pattern, act, group), pattern)


class TestModel(LabelCase):
    def setUp(self) -> None:
        super().setUp()
        self.store = ActivityStore(self.dir / "a.db")
        self.addCleanup(self.store.close)
        self.model = PersonalClassifier(self.store.conn)

    def test_more_labels_do_not_make_the_others_less_sure(self) -> None:
        cases = [(app, title, group, hint) for app in ("code", "steam", "zathura", "brave-browser", "libreoffice-writer")
                 for title in ("docker kubernetes", "essay draft", "invoice", "Zzyzx", "lecture notes")
                 for group in ("work", "play", "neutral") for hint in (None, "coding", "watching")]

        def judge():
            return [self.model.activity(app, title, group, hint, 2.0) for app, title, group, hint in cases]

        before = judge()
        for name, group in (("A1", "work"), ("A2", "work"), ("B1", "play"), ("B2", "play"), ("B3", "play"), ("C1", "neutral")):
            self.add(name, group)
        self.assertEqual(judge(), before)
        # A category that names a user's label is as clear as one that names a built-in one.
        mine = labels().visible_in["work"][-1]
        self.assertEqual(self.model.activity("foo", "Zzyzx", "work", mine, 2.0)[1], self.model.activity("foo", "Zzyzx", "work", "coding", 2.0)[1])

    def test_learns_a_users_label_and_keeps_it_through_removal(self) -> None:
        mine = self.add("Thesis")
        for n in range(3):
            self.model.train_example("brave-browser", f"Quasar redshift survey {n}", mine)
        clf = Classifier([], [])

        def guess():
            d = clf.decide("brave-browser", "Quasar redshift catalogue", ml_model=self.model)
            return core.shown_activity(d["activity"], d["group"]), d["activityUnsure"], d["activityGuessed"]

        self.assertEqual(guess(), (mine, False, True))
        self.assertEqual(self.model.stats()["activityCounts"][mine], 3)
        self.assertEqual(self.model.activity("brave-browser", "docker kubernetes", "work")[0], "coding")
        self.change("remove", mine, into="writing")
        self.assertEqual(guess()[0], "writing")
        counts = self.model.stats()["activityCounts"]
        self.assertEqual((counts["writing"], mine in counts), (3, False))
        self.assertEqual(PersonalClassifier(self.store.conn).stats()["activityCounts"], counts, "the same when read again")
        self.change("restore", mine)
        self.assertEqual(guess()[0], mine)

    def test_labels_that_count_as_one_are_no_rivals(self) -> None:
        self.assertLess(self.model.activity("brave-browser", "docker invoice", "work")[1], ACTIVITY_SURE)
        self.change("remove", "coding", into="working")
        self.assertGreater(self.model.activity("brave-browser", "docker invoice", "work")[1], ACTIVITY_SURE)
        self.change("remove", "writing", into="working")
        self.change("remove", "studying", into="working")
        act, sure = self.model.activity("foo", "Zzyzx", "work")
        self.assertEqual((labels().resolve(act), sure), ("working", 0.9999), "never 1, which means the user said so")

    def test_hints_that_mean_nothing_are_skipped(self) -> None:
        self.store.conn.execute("INSERT INTO app_hints VALUES ('zz', 'my-gone-0001'), ('game', 'playing')")
        self.store.conn.commit()
        model = PersonalClassifier(self.store.conn)
        self.assertEqual((model.app_activity("zz"), model.app_activity("game")), (None, "playing"))
        model.judge("zz", "x")
        mine = self.add("Thesis")
        self.assertFalse(model.learn_app("zz", mine), "the system only knows the built-in ones")


class TestStoredTime(LabelCase):
    def setUp(self) -> None:
        super().setUp()
        self.store = ActivityStore(self.dir / "a.db")
        self.addCleanup(self.store.close)

    def spend(self, start, seconds, app, group, activity):
        self.store.record_span(start, start + seconds, app, app + " title", "C", group, False, activity=activity)

    def seen(self):
        data = self.store.query_summary(0, 9000)["activities"]
        return {k: v for k, v in data.items() if v}

    def test_remove_and_restore_keep_past_time(self) -> None:
        mine = self.add("Thesis")
        self.spend(0, 100, "a", "work", mine)
        self.spend(200, 90, "a", "work", "coding")
        self.spend(400, 150, "a", "work", "studying")
        self.spend(600, 40, "b", "neutral", "errands")
        raw = [tuple(r) for r in self.store.conn.execute("SELECT * FROM spans")]
        whole = self.seen()
        self.assertEqual(whole, {mine: 100, "coding": 90, "studying": 150, "errands": 40})
        self.assertEqual(self.store.query_top_apps(0, 9000)[0]["activity"], "studying")

        self.change("remove", mine, into="coding")
        self.change("remove", "errands", into=None)
        self.assertEqual(self.seen(), {"coding": 190, "studying": 150})
        summary = self.store.query_summary(0, 9000)
        self.assertEqual((summary["neutralSec"], summary["workSec"]), (40, 340), "a group's total never changes")
        self.assertNotIn(mine, summary["activities"])
        top = self.store.query_top_apps(0, 9000)
        self.assertEqual([(a["activity"], a["seconds"]) for a in top], [("coding", 340), (None, 40)], "added up before the longest is chosen")
        self.assertEqual([(t["activity"], t["seconds"]) for t in self.store.query_top_titles(0, 9000)], [("coding", 190), ("studying", 150), (None, 40)])
        self.assertEqual(len(self.store.query_top_titles(0, 9000, limit=2)), 2)
        self.assertEqual([s["activity"] for s in self.store.query_timeline(0, 9000)], ["coding", "coding", "studying", None])
        self.assertEqual(self.store.query_daily_series(1, 9000)[0]["activities"].get(mine), None)
        self.assertEqual([tuple(r) for r in self.store.conn.execute("SELECT * FROM spans")], raw, "history is not rewritten")

        self.change("restore", mine)
        self.change("restore", "errands")
        self.assertEqual(self.seen(), whole)

    def test_a_label_that_is_gone_from_the_file_counts_as_the_default(self) -> None:
        mine = self.add("Thesis")
        self.spend(0, 100, "a", "work", mine)
        use_labels(None)
        self.assertEqual(self.seen(), {"working": 100})
        self.assertEqual(self.store.query_timeline(0, 9000)[0]["activity"], "working")

    def test_names_in_files(self) -> None:
        for n, name in enumerate(("أطروحة", "🧪 Lab", "İş, \"yeri\"")):
            self.spend(n * 200, 100, "a", "play", self.add(name, "play"))
        self.change("rename", "coding", label="Kod")
        self.spend(700, 100, "a", "work", "coding")
        self.spend(900, 100, "a", "work", "writing")
        with self.store.export_csv(0, 9000, self.dir / "o.csv").open(encoding="utf-8", newline="") as fh:
            self.assertEqual([r["activity"] for r in csv.DictReader(fh)], ["أطروحة", "🧪 Lab", "İş, \"yeri\"", "Kod", "writing"])

    def test_the_review_queue_shows_visible_labels(self) -> None:
        self.change("remove", "writing", into="working")
        now = time.time()
        self.store.record_span(now - 500, now, "brave-browser", "essay draft", "Uncategorized", "work", False, activity="writing")
        model = PersonalClassifier(self.store.conn)
        queue = self.store.query_insights(1, now, model, {"confidenceThreshold": 0.72}, Classifier([], []))["reviewQueue"]
        self.assertEqual({q["activity"] for q in queue}, {"working"})
        self.assertNotIn("writing", {q["predictedActivity"] for q in queue})


class TestCommandLine(LabelCase):
    def run_cli(self, *args, code=0):
        env = {**os.environ, "HOME": str(self.dir), "PYTHONIOENCODING": "utf-8"}
        done = subprocess.run([sys.executable, "-B", str(BIN_DIR / "focusguard"), *args], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(done.returncode, code, done.stderr)
        return done.stdout if code == 0 else done.stderr

    def saved(self):
        return json.loads((self.dir / ".config/focusguard/config.json").read_text("utf-8")).get("activities")

    def test_manage_labels_and_use_one(self) -> None:
        self.assertEqual(len(self.run_cli("labels").splitlines()), 10)
        self.assertIsNone(self.saved())
        self.assertIn("Added أطروحة 🧪 [Focus]", self.run_cli("labels", "add", "أطروحة 🧪", "--group", "focus"))
        act = self.saved()[0]["id"]
        self.assertIn("Learned: [Focus]", self.run_cli("ml", "teach", "brave-browser", "Quasar survey", "أطروحة 🧪"))
        self.assertIn("activity: أطروحة 🧪", self.run_cli("test-match", "brave-browser", "Quasar survey"))
        with ActivityStore(self.dir / ".local/share/focusguard/activity.db") as store:
            use_labels({"activities": self.saved()})
            now = time.time()
            store.record_span(now - 700, now, "x", "y", "C", "work", False, activity=act)
        self.assertRegex(self.run_cli("stats", "--range", "week"), "أطروحة 🧪 +\\[Focus  \\] 11m 40s")
        self.assertEqual(json.loads(self.run_cli("stats", "--range", "week", "--json"))["summary"]["activities"][act], 700)
        out = self.dir / "out.csv"
        self.run_cli("export", "--format", "csv", "--range", "week", "--out", str(out))
        self.assertIn(",أطروحة 🧪,", out.read_text("utf-8"))

        self.run_cli("labels", "rename", "أطروحة 🧪", "Thesis")
        self.assertIn("counts as Working", self.run_cli("labels", "remove", "thesis"))
        self.assertIn(f"[removed] Thesis              {act}  (counts as Working)", self.run_cli("labels"))
        self.assertIn("Put back Thesis", self.run_cli("labels", "restore", "THESIS"))
        self.run_cli("labels", "remove", act, "--into", "Coding")
        listed = json.loads(self.run_cli("labels", "--json"))
        self.assertEqual(listed["removed"], [{"id": act, "label": "Thesis", "group": "work", "into": "coding", "builtin": False}])
        self.assertIn("has no label", self.run_cli("labels", "remove", "errands"))
        self.assertIn("activity: Coding", self.run_cli("test-match", "x", "y", "--override", act))

    def test_refusals_are_plain_and_change_nothing(self) -> None:
        self.run_cli("labels", "rename", "coding", "Programming")
        before = self.saved()
        for args, words in (
            (("labels", "add", "Writing", "--group", "chill"), "already a label"),
            (("labels", "rename", "nope", "x"), 'no label called "nope"'),
            (("labels", "remove", "working"), "Choose the Focus label"),
            (("labels", "remove", "writing", "--into", "gaming"), "another label in Focus"),
        ):
            self.assertIn(words, self.run_cli(*args, code=1))
        # What the user sees comes before an id: this Coding is not the renamed one.
        self.run_cli("labels", "add", "Coding", "--group", "focus")
        self.assertIn("Learned: [Focus]", self.run_cli("ml", "teach", "zxqv", "Quasar", "Coding"))
        self.assertIn("activity: Coding", self.run_cli("test-match", "zxqv", "Quasar"))
        self.assertIn("Removed Coding.", self.run_cli("labels", "remove", "coding", "--into", "Working"))
        self.assertNotIn("removed", self.saved()[0])
        self.assertIn("Put back Coding", self.run_cli("labels", "restore", "Coding"))
        self.assertIn("focusguard labels restore coding", self.run_cli("labels", "remove", "Programming", "--into", "Working"))
        self.assertIn("Put back Programming", self.run_cli("labels", "restore", "coding"))
        before = self.saved()
        self.assertIn("choose from Programming, Writing", self.run_cli("ml", "teach", "a", "b", "nope", code=2))
        self.assertEqual(self.saved(), before)
        save_config({"schemaVersion": 2, "activities": "junk"}, self.dir / ".config/focusguard/config.json")
        self.assertEqual(len(self.run_cli("labels").splitlines()), 10)


if __name__ == "__main__":
    unittest.main()
