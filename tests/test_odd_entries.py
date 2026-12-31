"""Entries in "limits" and "categories" that make no sense are skipped, and stay in the file as the user wrote them."""

from __future__ import annotations

import functools
import http.client
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

PLUGIN_DIR = Path(__file__).resolve().parent.parent
BIN_DIR = PLUGIN_DIR / "bin"
sys.path.insert(0, str(BIN_DIR))

import focusguard_core as core  # noqa: E402
import focusguard_sound  # noqa: E402

# The apps installed here must not change what the tests see, and nothing may make a sound.
os.environ["XDG_DATA_HOME"] = os.environ["XDG_DATA_DIRS"] = "/nonexistent"
focusguard_sound.shutil = mock.Mock(which=lambda _name: None)

NOT_OBJECTS = [None, "block", 5, True, ["x", None], 1.5]
WRONG_TYPES = [None, "oops", 5, True, {"id": "block"}]
BLOCK = {"id": "block", "name": "Quibbles", "enabled": True, "matchType": "app", "pattern": "^quib$", "mode": "block", "action": "close"}
SPARE = {**BLOCK, "id": "spare", "name": "Spare", "pattern": "^spare$"}
TIMER = {**BLOCK, "id": "t", "name": "Broken", "mode": "timer", "dailyMinutes": 0}
# Objects with a wrong value in them. None of these may close the window "quib".
BAD_LIMITS = [
    *({**TIMER, "dailyMinutes": value} for value in ("abc", "", None, [], {}, [5], False, float("nan"), float("inf"), -5)),
    *({**BLOCK, "id": "s", "schedule": value} for value in ("x", 5, [], {"days": 5}, {"days": ["Mon"]}, {"start": 9, "end": 17})),
    *({**BLOCK, "id": "p", "matchType": kind, "pattern": value}
      for kind in ("app", "title", "category", "group") for value in (None, 5, ["quib"], {"a": 1}, "(oops", "a{99999999999}")),
    {},
]
MINE = {"id": "mine", "name": "Focus > Quibbling", "group": "work", "priority": 90, "appRegex": "^quib$"}
BAD_CATEGORIES = [
    {}, {"name": ["x"], "group": "work", "appRegex": "^nothing$"}, {"name": "A", "group": ["work"], "appRegex": 5, "titleRegex": ["x"]},
    {"name": "B", "group": "work", "priority": "high", "appRegex": "(oops"}, {"name": "C", "priority": None}, {"name": "D", "priority": [1]},
]


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, BIN_DIR / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def mixed(odd, *good):
    """The good entries with the odd ones before, between, and after them."""
    return [*odd, good[0], *odd, *good[1:], *odd]


def as_text(value) -> str:
    return json.dumps(value, ensure_ascii=False)  # Unlike ==, tells 1 from True.


CONFIGS = [("limits", None, [MINE]), ("categories", [BLOCK], None), ("both", None, None), *((repr(v), v, v) for v in WRONG_TYPES)]


def with_every_file(test):
    """Run a test on each kind of odd config; good says whether the lists are lists, with good entries among the odd ones."""
    @functools.wraps(test)
    def run(self) -> None:
        for name, limits, categories in CONFIGS:
            with self.subTest(odd=name):
                self.write(limits, categories, default=name in ("limits", "categories", "both"))
                test(self, name in ("limits", "categories", "both"))
    return run


class OddCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(core.use_labels, None)
        self.dir = Path(tmp.name)
        self.path = self.dir / ".config/focusguard/config.json"
        self.path.parent.mkdir(parents=True)

    def write(self, limits=None, categories=None, default=True) -> None:
        """None stands for a list with odd entries, unless default is False."""
        self.wrote = {
            "limits": mixed([*NOT_OBJECTS, *BAD_LIMITS], BLOCK, SPARE) if default and limits is None else limits,
            "categories": mixed([*NOT_OBJECTS, *BAD_CATEGORIES], MINE) if default and categories is None else categories,
        }
        self.path.write_text(json.dumps({"schemaVersion": core.CONFIG_SCHEMA, "enforcementMode": "enforce", **self.wrote}))

    def saved(self):
        return json.loads(self.path.read_text("utf-8"))

    def assert_kept(self, **changed) -> None:
        """The file holds both lists as written, but for what was changed on purpose, and has no second copy."""
        saved = self.saved()
        for key, value in {**self.wrote, **changed}.items():
            self.assertEqual(as_text(saved[key]), as_text(value), key)
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["config.json"])


class TestCore(OddCase):
    @with_every_file
    def test_reading_the_config_leaves_the_file_alone(self, _good) -> None:
        before = self.path.read_bytes()
        core.ensure_config(self.path)
        self.assertEqual(self.path.read_bytes(), before)

    def test_an_old_config_is_brought_up_to_date_around_them(self) -> None:
        old = {"name": "Play > Quib", "group": "play"}
        self.path.write_text(json.dumps({"limits": [None, {**BLOCK, "matchType": "category", "pattern": "^Play > Quib$"}, 5], "categories": ["x", old]}))
        core.ensure_config(self.path)
        saved = self.saved()
        self.assertEqual((saved["limits"][0], saved["limits"][1]["pattern"], saved["limits"][2]), (None, "^Chill > Quib$", 5))
        self.assertEqual(saved["categories"], ["x", {**old, "name": "Chill > Quib"}])
        # Without a list to rename, the old words are the user's own.
        self.write([{**BLOCK, "matchType": "category", "pattern": "^Play > Quib$"}], "oops")
        core.ensure_config(self.path)
        self.assert_kept()

    def test_the_classifier_uses_the_good_ones(self) -> None:
        self.assertEqual(core.Classifier(mixed([*NOT_OBJECTS, *BAD_CATEGORIES], MINE)).classify("quib", "x"), (MINE["name"], "work"))
        for value in WRONG_TYPES:
            self.assertEqual(core.Classifier(value).classify("quib", "x"), ("Uncategorized", "neutral"))
        # A priority that is no number counts as none; the rest of the entry still works.
        self.assertEqual(core.Classifier([{**MINE, "priority": "high"}]).classify("quib", "x")[1], "work")


class TestChillBank(unittest.TestCase):
    def test_what_is_not_a_number_counts_as_the_default(self) -> None:
        keys = ("dailyMaxPlayMinutes", "dailyBasePlayMinutes", "earnMinutesPerWorkHour", "fixedDailyPlayMinutes")
        for mode in ("ratio", "fixed"):
            usual = core.PlayBank.compute(3600, 60, {"playBank": {"mode": mode}})
            for odd in ("a", None, [1], {}, float("nan"), float("inf"), 10**400):
                self.assertEqual(core.PlayBank.compute(3600, 60, {"playBank": {"mode": mode, **dict.fromkeys(keys, odd)}}), usual, odd)
        for odd in ("oops", [1], 5, None):
            self.assertEqual(core.PlayBank.compute(3600, 60, {"playBank": odd}), core.PlayBank.compute(3600, 60, {}))


class TestDaemon(OddCase):
    def setUp(self) -> None:
        super().setUp()
        self.mod = _load("focusguard_daemon_odd", "focusguard-daemon.py")
        self.sent: list = []
        for name, stub in {
            "_emit": self.sent.append, "_send_notification": mock.Mock(), "_send_reminder": mock.Mock(), "_play_sound": mock.Mock(),
            "_close_window": mock.Mock(return_value=True), "_cannot_show": lambda *_a: False, "_query_initial_title": lambda _a: "",
            "_query_active_window": lambda: ("quib", "Quibble 7", "aa", None), "_hypr_socket2_path": lambda: None,
            "gather": mock.Mock(return_value={}),
        }.items():
            patcher = mock.patch.object(self.mod, name, stub)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.dbs = 0

    def start(self):
        self.dbs += 1
        daemon = self.mod.FocusGuardDaemon(self.path, self.dir / f"{self.dbs}.db")
        self.addCleanup(daemon.store.close)
        self.addCleanup(daemon.selector.close)
        self.mod._close_window.reset_mock()
        self.sent.clear()
        daemon._update_history()
        daemon._apply_switch(time.time())
        self.show(daemon, "quib")
        return daemon

    def show(self, daemon, app: str) -> None:
        daemon.active_app, daemon.active_title, daemon.active_address = app, "Quibble 7", app
        daemon._refresh_classification()

    def errors(self):
        return [m["message"] for m in self.sent if m["event"] == "error"]

    @with_every_file
    def test_the_good_limit_works_and_the_others_never_close(self, good) -> None:
        daemon = self.start()
        self.assertEqual(daemon.active_group, "work" if good else "neutral")
        daemon._evaluate_limits()
        self.assertEqual(self.mod._close_window.call_count, int(good))
        self.show(daemon, "other")
        daemon._evaluate_limits()
        self.assertEqual(self.mod._close_window.call_count, int(good))

    def test_no_malformed_limit_closes_anything(self) -> None:
        for limit in (*NOT_OBJECTS, *BAD_LIMITS):
            with self.subTest(limit=limit):
                self.write([limit], [MINE])
                daemon = self.start()
                now = time.time()
                for later in (0, 1, 400, 800):
                    daemon._evaluate_limits(now + later)
                self.assertEqual(self.mod._close_window.call_count, 0)

    def test_numbers_written_as_text_and_a_bank_without_minutes_still_count(self) -> None:
        for limit in ({**TIMER, "dailyMinutes": "30"}, {**TIMER, "dailyMinutes": "30.5"}, {**TIMER, "dailyMinutes": None, "usePlayBank": True}):
            self.write([limit], [MINE])
            daemon = self.start()
            daemon._evaluate_limits()
            daemon._handle_command({"cmd": "snapshot"})
            self.assertEqual([r["id"] for r in self.sent[-1]["limits"]], ["t"])
            self.assertGreater(self.sent[-1]["limits"][0]["remainingSec"], 0)
        # Without a bank, nothing says how long that last one may run.
        daemon.config["playBank"]["enabled"] = False
        daemon._evaluate_limits(time.time() + 900)
        self.assertEqual(self.mod._close_window.call_count, 0)
        # A block needs no minutes, so a mistake there does not switch it off.
        self.write([{**BLOCK, "dailyMinutes": "abc"}], [MINE])
        daemon = self.start()
        daemon._handle_command({"cmd": "snapshot"})
        daemon._evaluate_limits()
        self.assertEqual((self.sent[-1]["event"], self.mod._close_window.call_count), ("snapshot", 1))

    @with_every_file
    def test_each_command_works_and_keeps_the_file(self, _good) -> None:
        commands = [
            {"cmd": "ping"}, {"cmd": "snapshot"}, {"cmd": "snapshot", "range": "week"}, {"cmd": "reload"}, {"cmd": "input", "idle": False},
            {"cmd": "override", "group": "play"}, {"cmd": "override", "group": "auto"}, {"cmd": "snooze", "ruleId": "block", "minutes": 5},
            {"cmd": "app_override", "app": "quib", "group": "focus", "minutes": 5}, {"cmd": "set_enforcement", "mode": "remind"},
            {"cmd": "set_enforcement", "mode": "enforce"}, {"cmd": "power", "on": False}, {"cmd": "power", "on": True},
            {"cmd": "session", "action": "start", "focus": 25, "break": 5}, {"cmd": "session", "action": "stop"},
        ]
        daemon = self.start()
        for command in commands:
            daemon._handle_command(command)
            self.assertEqual(self.errors(), [], command)
            self.assert_kept()
        self.assertEqual((self.saved()["coach"]["focusMinutes"], self.saved()["enforcementMode"]), (25, "enforce"))

    def test_rule_commands_change_the_right_one(self) -> None:
        self.write()
        daemon = self.start()
        at = [i for i, r in enumerate(self.wrote["limits"]) if r == BLOCK][0]
        limits = list(self.wrote["limits"])
        daemon._handle_command({"cmd": "toggle_rule", "ruleId": "block", "enabled": False})
        limits[at] = {**BLOCK, "enabled": False}
        self.assert_kept(limits=limits)
        daemon._handle_command({"cmd": "set_rule_mode", "ruleId": "block", "mode": "remind"})
        limits[at] = {**limits[at], "mode": "remind"}
        self.assert_kept(limits=limits)
        daemon._handle_command({"cmd": "add_rule", "app": "blorp"})
        added = self.saved()["limits"][-1]
        self.assertEqual(added["pattern"], "^blorp$")
        limits.append(added)
        self.assert_kept(limits=limits)
        daemon._handle_command({"cmd": "delete_rule", "ruleId": "block"})
        del limits[at]
        self.assert_kept(limits=limits)
        self.assertEqual(self.errors(), [])
        for cmd in ("toggle_rule", "delete_rule"):
            daemon._handle_command({"cmd": cmd, "ruleId": "None-such"})
            self.assertIn("Rule not found", self.errors()[-1])
        self.assert_kept(limits=limits)

    def test_rule_commands_refuse_when_there_is_no_list(self) -> None:
        for value in WRONG_TYPES:
            self.write(value, value, default=False)
            daemon = self.start()
            for command in ({"cmd": "add_rule", "app": "blorp"}, {"cmd": "toggle_rule", "ruleId": "block"},
                            {"cmd": "set_rule_mode", "ruleId": "block", "mode": "timer"}, {"cmd": "delete_rule", "ruleId": "block"}):
                with self.subTest(whole=value, command=command):
                    self.sent.clear()
                    daemon._handle_command(command)
                    self.assertEqual(len(self.errors()), 1)
                    self.assert_kept()

    @with_every_file
    def test_changed_labels_after_a_restart(self, _good) -> None:
        daemon = self.start()
        daemon.config["activities"] = [{"id": "watching", "removed": True, "into": "playing"}]
        daemon._warn_again_after_labels(None)


# Runs the commands one after the other in one process, as starting Python for each takes a while.
RUN_COMMANDS = """
import contextlib, importlib.machinery, importlib.util, io, json, sys, traceback
loader = importlib.machinery.SourceFileLoader("focusguard_cli", sys.argv[1])
cli = importlib.util.module_from_spec(importlib.util.spec_from_loader("focusguard_cli", loader))
loader.exec_module(cli)
done = []
for args in json.loads(sys.argv[2]):
    out, sys.argv = io.StringIO(), ["focusguard", *args]
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            code = cli.main()
        except SystemExit as exc:
            code = exc.code
        except Exception:
            traceback.print_exc()
            code = "crashed"
    done.append((code, out.getvalue(), cli.CONFIG_PATH.read_text("utf-8")))
print(json.dumps(done))
"""


class TestCommandLine(OddCase):
    def run_cli(self, *commands):
        """What each command returned and printed; the file must hold both lists as written after each one."""
        env = {"HOME": str(self.dir), "PATH": "/nonexistent", "PYTHONIOENCODING": "utf-8", "XDG_DATA_DIRS": "/nonexistent",
               **{f"XDG_{k}_HOME": str(self.dir / d) for k, d in (("CONFIG", ".config"), ("DATA", ".local/share"), ("CACHE", ".cache"))}}
        done = subprocess.run([sys.executable, "-B", "-c", RUN_COMMANDS, str(BIN_DIR / "focusguard"), json.dumps(commands)],
                              capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        results = json.loads(done.stdout)
        for args, (code, out, saved) in zip(commands, results, strict=True):
            self.assertEqual(code, 1 if args[0] == "sound" else 0, (args, out))  # No player is to be found.
            for key, value in self.wrote.items():
                self.assertEqual(as_text(json.loads(saved)[key]), as_text(value), (args, key))
        self.assert_kept()
        return [out for _code, out, _saved in results]

    @with_every_file
    def test_every_command(self, good) -> None:
        listed, matched, *_ = self.run_cli(
            ("rules", "list"), ("test-match", "quib", "Quibble 7"), ("stats",), ("stats", "--json"), ("labels",), ("config-path",), ("ml", "stats"),
            ("ml", "teach", "blorp", "Quibble 8", "coding"), ("export", "--format", "csv", "--out", str(self.dir / "out.csv")),
            ("sound", "nudge"), ("clear", "--today"), ("clear", "--history"),
        )
        self.assertIn("Quibbles" if good else "No limit rules", listed)
        self.assertEqual(MINE["name"] in matched, good)

    @with_every_file
    def test_commands_that_save(self, _good) -> None:
        self.run_cli(
            ("labels", "add", "Zorbing", "--group", "chill"), ("labels", "rename", "Zorbing", "Blorping"), ("labels", "remove", "Blorping"),
            ("labels", "restore", "Blorping"), ("clear", "--model"), ("clear", "--all"),
        )
        self.assertEqual(self.saved()["activities"][0]["label"], "Blorping")

    def test_forgetting_labelled_apps_keeps_the_rest(self) -> None:
        label = {"id": "app-label:blorp", "name": "Blorp", "group": "work"}
        self.write(categories=[None, label, 5, MINE])
        self.wrote["categories"] = [None, 5, MINE]
        self.run_cli(("clear", "--model"))


class TestDashboard(OddCase):
    def setUp(self) -> None:
        super().setUp()
        self.dash = dash = _load("focusguard_dashboard_odd", "focusguard-dashboard.py")
        for target, value in {
            "ensure_config": lambda: core.ensure_config(self.path), "save_config": lambda cfg: core.save_config(cfg, self.path),
            "config_lock": lambda: core.config_lock(self.path), "ActivityStore": lambda: core.ActivityStore(self.dir / "a.db"),
            "app_names": lambda fresh=False: names,
        }.items():
            patcher = mock.patch.object(dash, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        names = dash.AppNames([])
        with core.ActivityStore(self.dir / "a.db") as store:
            now = time.time()
            store.record_span(now - 60, now - 1, "quib", "Quibble 7", "Uncategorized", "neutral", False)
        self.server = dash.DashboardServer(("127.0.0.1", 0))
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, method: str, path: str, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=10)
        try:
            conn.request(method, path, None if body is None else json.dumps(body))
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, json.loads(raw) if "json" in resp.getheader("Content-Type") else raw
        finally:
            conn.close()

    def post(self, path: str, body, status=200):
        got, out = self.request("POST", path, body)
        self.assertEqual(got, status, (path, body, out))
        return out

    def edit(self, status=200, **edit):
        return self.post("/api/config", {"edit": edit}, status)

    @with_every_file
    def test_every_get(self, _good) -> None:
        paths = ["/api/health", "/api/theme", "/api/activities", "/api/apps", "/api/insights", "/api/coach", "/api/sounds", "/api/config",
                 *(f"/api/overview?range={r}" for r in ("today", "week", "month")), *(f"/api/export?format={f}" for f in ("csv", "aw-json"))]
        for path in paths:
            status, out = self.request("GET", path)
            self.assertEqual(status, 200, (path, out))
        self.assert_kept()

    @with_every_file
    def test_saving_settings_and_labels(self, _good) -> None:
        for changes in ({"snoozeMinutes": 7}, {"playBank": {"mode": "fixed"}}, {"coach": {"focusMinutes": 25}}, {"warningsMinutes": [3]}):
            self.post("/api/config", {"changes": changes})
            self.assert_kept()
        self.post("/api/ml/settings", {"enabled": True})
        act = self.edit(list="activities", op="add", item={"label": "Zorbing", "group": "play"})["activity"]["id"]
        self.edit(list="activities", op="rename", key=act, label="Blorping")
        self.edit(list="activities", op="remove", key=act, into="playing")
        self.edit(list="activities", op="restore", key=act)
        self.edit(list="studyKeywords", op="add", item="quibble")
        self.edit(list="studyKeywords", op="delete", key="quibble")
        self.post("/api/ml/test", {"app": "quib", "title": "Quibble 7"})
        undo = self.post("/api/ml/teach", {"app": "quib", "title": "Quibble 7", "label": "coding"})["undo"]
        self.post("/api/ml/teach", {"app": "quib", "title": "Quibble 7", "label": "auto", "undo": undo})
        self.post("/api/ml/reset", {})
        for target in ("today", "history", "model", "all"):
            self.post("/api/data/clear", {"target": target})
        self.assert_kept()
        self.assertEqual((self.saved()["snoozeMinutes"], self.saved()["activities"][0]["label"]), (7, "Blorping"))

    def test_editing_a_limit_or_a_category_hits_the_right_one(self) -> None:
        for key, good, change in (("limits", BLOCK, {"enabled": False}), ("categories", MINE, {"priority": 3})):
            self.write()
            items = list(self.wrote[key])
            at = next(i for i, item in enumerate(items) if item == good)
            self.edit(list=key, op="update", key=good["id"], was=good, set=change)
            items[at] = {**good, **change}
            self.assert_kept(**{key: items})
            new = {**good, "id": "5", "name": "5"}  # The odd 5 and "block" are not taken for a rule.
            self.edit(list=key, op="add", item=new)
            items.append(new)
            self.assert_kept(**{key: items})
            self.edit(list=key, op="delete", key="5", was=new)
            items.pop()
            self.assert_kept(**{key: items})
            self.edit(list=key, op="delete", key=good["id"], was=items[at])
            del items[at]
            self.assert_kept(**{key: items})
            for op in ("update", "delete"):
                self.edit(400, list=key, op=op, key="None", was=None, set=change)
            self.assert_kept(**{key: items})

    def test_a_malformed_limit_can_be_fixed(self) -> None:
        self.write([None, {**TIMER, "dailyMinutes": "abc"}, 5], [MINE])
        self.edit(list="limits", op="update", key="t", set={"dailyMinutes": 30})
        self.assert_kept(limits=[None, {**TIMER, "dailyMinutes": 30}, 5])

    def test_the_page_is_told_which_limits_are_skipped(self) -> None:
        bad = [{**TIMER, "dailyMinutes": "abc"}, {**TIMER, "dailyMinutes": -5}, {**TIMER, "schedule": "evenings", "dailyMinutes": 5},
               {**TIMER, "schedule": {"days": ["mon"]}, "dailyMinutes": 5}]
        bank = {**TIMER, "id": "bank", "dailyMinutes": None, "usePlayBank": True}
        good = {**TIMER, "dailyMinutes": 30}  # The same id as the bad ones: only the place tells them apart.
        self.write([None, bad[0], good, "x", *bad[1:], bank, {**good, "id": "fine"}], [MINE])
        out = self.request("GET", "/api/config?with=skipped")[1]
        self.assertEqual(out["skippedLimits"], [1, 4, 5, 6])
        self.assertEqual(as_text(out["config"]), as_text(self.request("GET", "/api/config")[1]), "the plain answer is as before")
        # Every answer to a save says it anew, whatever was saved.
        self.assertEqual(self.post("/api/config", {"changes": {"playBank": {"enabled": False}}})["skippedLimits"], [1, 4, 5, 6, 7])
        self.assertEqual(self.edit(list="limits", op="update", key="t", was=bad[0], set={"dailyMinutes": 30})["skippedLimits"], [4, 5, 6, 7])
        out = self.edit(list="limits", op="delete", key="fine")
        self.assertNotIn("skippedLimits", out["config"])
        self.assertNotIn("skipped", self.path.read_text("utf-8"))
        self.assert_kept(limits=[None, good, good, "x", *bad[1:], bank])
        self.write("oops", [MINE])
        self.assertEqual(self.request("GET", "/api/config?with=skipped")[1]["skippedLimits"], [])

    def test_edits_are_refused_when_there_is_no_list(self) -> None:
        for value in WRONG_TYPES:
            self.write(value, value, default=False)
            for key, good in (("limits", SPARE), ("categories", MINE)):
                with self.subTest(whole=value, key=key):
                    self.assertIn("is not a list", self.edit(400, list=key, op="add", item=good)["error"])
                    self.edit(400, list=key, op="delete", key="block")
            self.assertIn("is not a list", self.post("/api/ml/teach", {"app": "quib", "label": "coding", "scope": "app"}, 400)["error"])
            self.post("/api/ml/teach", {"app": "quib", "label": "auto", "scope": "app"})
            self.assert_kept()

    def test_labelling_a_whole_app(self) -> None:
        self.write()
        out = self.post("/api/ml/teach", {"app": "Blorp", "label": "coding", "scope": "app"})
        rule = self.saved()["categories"][-1]
        self.assertEqual(rule["id"], "app-label:blorp")
        self.assert_kept(categories=[*self.wrote["categories"], rule])
        self.assertEqual({a["app"]: a["label"] for a in self.request("GET", "/api/apps")[1]["apps"]}["Blorp"], "coding")
        self.post("/api/ml/teach", {"app": "Blorp", "label": "auto", "scope": "app", "undo": out["undo"]})
        self.assert_kept()
        self.post("/api/ml/teach", {"app": "Blorp", "label": "coding", "scope": "app"})
        self.post("/api/ml/teach", {"app": "Blorp", "label": "auto", "scope": "app"})
        self.assert_kept()

    def test_undo_after_the_list_was_broken_by_hand(self) -> None:
        self.write([], [])
        self.post("/api/ml/teach", {"app": "Blorp", "label": "coding", "scope": "app"})
        undo = self.post("/api/ml/teach", {"app": "Blorp", "label": "auto", "scope": "app"})["undo"]
        self.write("oops", "oops")
        self.assertIn("is not a list", self.post("/api/ml/teach", {"app": "Blorp", "label": "coding", "scope": "app", "undo": undo}, 400)["error"])
        self.assert_kept()

    @with_every_file
    def test_a_whole_config_may_not_lose_or_add_odd_entries(self, good) -> None:
        whole = self.request("GET", "/api/config")[1]
        self.post("/api/config", {**whole, "snoozeMinutes": 9})
        self.assert_kept()
        for key in ("limits", "categories"):
            if core.odd_entries(self.wrote, key) == "[]":
                continue
            self.assertIn(key, self.post("/api/config", {**whole, key: []}, 400)["error"])
            self.post("/api/config", {**whole, key: [*whole[key], "new"] if good else ["new"]}, 400)
        self.assert_kept()


class TestWebPage(unittest.TestCase):
    def test_the_page_reads_both_lists_through_entries(self) -> None:
        app = (PLUGIN_DIR / "web/app.js").read_text("utf-8")
        self.assertEqual(re.findall(r"(?:cfg|config)\??\.(?:limits|categories)\b(?!\.indexOf\()", app), [], "only a place may be looked up in the raw list")
        self.assertGreaterEqual(len(re.findall(r'entries\((?:cfg|state\.config), "(?:limits|categories)"\)', app)), 4)


if __name__ == "__main__":
    unittest.main()
