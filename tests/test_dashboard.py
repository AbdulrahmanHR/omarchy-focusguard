"""Tests for the Dashboard server and the core pieces it saves and reads through."""

from __future__ import annotations

import concurrent.futures
import contextlib
import datetime as _dt
import http.client
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
import unittest
from pathlib import Path
from unittest import mock

PLUGIN_DIR = Path(__file__).resolve().parent.parent
BIN_DIR = PLUGIN_DIR / "bin"
sys.path.insert(0, str(BIN_DIR))

import focusguard_core as core  # noqa: E402
import focusguard_labels  # noqa: E402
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


# Not today's activities: nothing in the Dashboard may count on particular ones.
OTHERS = {
    "drawing": "work", "reading": "work", "teaching": "work", "planning": "work", "coding": "work",
    "playing": "play", "resting": "play", "dancing": "play", "cooking": "neutral",
}


@contextlib.contextmanager
def fake_activities(activities, names=None):
    """Swap the built-in labels, in place: every module holds the same dicts."""
    aliases = {k: v for k, v in core.GROUP_ALIASES.items() if k not in core.ACTIVITIES}
    before = core.labels()
    try:
        with mock.patch.dict(core.ACTIVITIES, dict(activities), clear=True), mock.patch.dict(
            core.GROUP_ALIASES, {**aliases, **activities}, clear=True
        ), mock.patch.dict(core.ACTIVITY_LABELS, names or {}):
            core.use_labels(None)
            yield
    finally:
        focusguard_labels._in_use.labels = before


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

    def test_a_new_config_is_private_and_whole(self) -> None:
        path = self.dir / "focusguard" / "config.json"
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            modes = {cfg["enforcementMode"] for cfg in pool.map(lambda _: ensure_config(path, DEFAULTS), range(32))}
        self.assertEqual(modes, {json.loads(DEFAULTS.read_text())["enforcementMode"]})
        self.assertEqual(json.loads(path.read_text()), json.loads(DEFAULTS.read_text()))
        self.assertEqual((path.stat().st_mode & 0o777, path.parent.stat().st_mode & 0o777), (0o600, 0o700))
        self.assertEqual([p.name for p in path.parent.iterdir()], ["config.json"])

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
                self.assertGreaterEqual(dash._contrast(theme["on-accent"], theme["accent"]), 4.5)
        self.assertEqual(parsed["green accent"]["neutral"], "#6c8c81", "the theme's own gray, not a loud color")
        for name, theme in parsed.items():
            for other in (False, True):
                with self.subTest(name, other=other), fake_activities(OTHERS if other else core.ACTIVITIES):
                    out = dash.activity_list(theme)
                    self.assertEqual([g["label"] for g in out["groups"]], ["Focus", "Chill", "Not counted"])
                    listed = {a["id"]: a for a in out["activities"]}
                    self.assertEqual({k: a["group"] for k, a in listed.items()}, dict(core.ACTIVITIES))
                    for group in ("work", "play", "neutral"):
                        colors = [a["color"] for a in out["activities"] if a["group"] == group]
                        for i, color in enumerate(colors):
                            self.assertGreaterEqual(dash._contrast(color, theme["surface"]), 3, color)
                            for seen in colors[:i]:
                                # Every color sits beside its name; this only keeps neighbours from looking alike.
                                self.assertGreaterEqual(dash._color_distance(color, seen), 6, colors)

        entries = [{"id": f"my-x{g}-000{n}", "label": f"{g} {n}", "group": g} for g, n in
                   [("work", 1), ("work", 2), ("play", 1), ("play", 2), ("play", 3), ("neutral", 1), ("neutral", 2), ("neutral", 3)]]
        self.addCleanup(core.use_labels, None)
        core.use_labels({"activities": entries})
        for name, theme in parsed.items():
            for group in ("work", "play", "neutral"):
                colors = [a["color"] for a in dash.activity_list(theme)["activities"] if a["group"] == group]
                near = min(dash._color_distance(x, y) for i, x in enumerate(colors) for y in colors[:i])
                self.assertEqual((len(colors), near >= 6), (6, True), (name, group, near, colors))

    def test_labels_come_from_the_core_when_it_has_them(self) -> None:
        dash = _load_dashboard()
        with fake_activities({"deep_work": "work", "resting": "neutral"}, {"resting": "Having a rest"}):
            out = dash.activity_list(dash.load_omarchy_theme(self.dir / "missing.toml"))
        self.assertEqual([(a["label"], a["group"]) for a in out["activities"]], [("Deep work", "work"), ("Having a rest", "neutral")])


class TestAppNames(TempDirCase):
    def test_names_come_from_launchers_and_fall_back_to_a_clean_id(self) -> None:
        dash = _load_dashboard()
        mine, system = self.dir / "mine", self.dir / "system"
        for folder, name, text in (
            (mine, "code.desktop", "Name=My Editor"),
            (system, "code.desktop", "Name=Code"),
            (system, "com.maker.Tool.desktop", "Name=The Tool\nName[ar]=x\n[Desktop Action new]\nName=New Window"),
            (system, "games/puzzle.desktop", "Name=Puzzle\nStartupWMClass=Puzzle.x86_64"),
            (system, "a.desktop", "Name=One\nStartupWMClass=shared"),
            (system, "b.desktop", "Name=Two\nStartupWMClass=shared"),
            (system, "chat.desktop", "Name=Chat\nStartupWMClass=chrome-chat.example.com__-Default"),
            (system, "gone.desktop", "Name=Gone\nHidden=true"),
        ):
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("[Desktop Entry]\n" + text + "\n")
        names = dash.AppNames([mine, system, self.dir / "missing"])
        for app, wanted in {
            "code": "My Editor", "com.maker.tool": "The Tool", "Puzzle.x86_64": "Puzzle", "games-puzzle": "Puzzle",
            "shared": "Shared", "brave-chat.example.com__-Default": "Chat", "brave-www.example.com__-Default": "example.com",
            "gone": "Gone", "": "No window open", "BigGame.x86_64": "Big Game", "little puzzle 3.exe": "Little Puzzle 3",
            "net.maker.SomeApp": "Some App", "OFFICE": "OFFICE", "steam_app_1234": "Steam game", "brave-127.0.0.1__-Default": "Local page",
        }.items():
            self.assertEqual(names.label(app), wanted, app)


class TestWebFiles(unittest.TestCase):
    def test_no_outside_requests_and_no_markup_from_text(self) -> None:
        web = {p.name: p.read_text("utf-8") for p in (PLUGIN_DIR / "web").iterdir() if p.is_file()}
        for name, text in web.items():
            links = set(re.findall(r"https?://[^\s'\"]+", text)) - {"http://www.w3.org/2000/svg"}
            self.assertEqual(links, set(), name)
            self.assertNotRegex(text, r"@import|url\(\s*['\"]?//")
        for name in ("app.js", "guide.js"):
            self.assertNotRegex(web[name], r"\.innerHTML|\.outerHTML|insertAdjacentHTML|document\.write|window\.(confirm|alert|prompt)")
            for activity in core.ACTIVITIES:
                self.assertNotIn(f'"{activity}"', web[name], "activities come from the server")

    def test_the_page_gets_every_file_it_asks_for(self) -> None:
        dash = _load_dashboard()
        asked = re.findall(r'(?:src|href)="([\w.]+)"', (PLUGIN_DIR / "web/index.html").read_text("utf-8"))
        self.assertEqual({"/", *("/" + name for name in asked)}, {*dash.STATIC_ROUTES, "/icon.svg"})
        for name, _kind in dash.STATIC_ROUTES.values():
            self.assertTrue((PLUGIN_DIR / "web" / name).is_file(), name)

    def test_undo_puts_the_keyboard_back_on_what_was_labelled(self) -> None:
        app = (PLUGIN_DIR / "web/app.js").read_text("utf-8")
        teach = re.search(r"\n  async function teach\(.*?\n  \}\n", app, re.S).group(0)
        # Both messages an Undo ends in take its button away, so both must move the keyboard.
        self.assertEqual(len(re.findall(r"focusTarget\(target, true\)", teach)), 2)
        for row in ('el("li", { class: "app"', 'el("section", { class: "ask"', 'el("section", { class: "review"'):
            line = next(line for line in app.splitlines() if row in line)
            self.assertIn("data: { app: ", line, "found again when the label's own button is gone")

    def test_the_main_switch_says_what_the_popups_says(self) -> None:
        app = (PLUGIN_DIR / "web/app.js").read_text("utf-8")
        strings = json.loads((PLUGIN_DIR / "i18n/en.json").read_text("utf-8"))
        for name in ("turnOff", "turnOn"):
            self.assertIn(f'{name}: "{strings["power." + name]}"', app)
        page = (PLUGIN_DIR / "web/index.html").read_text("utf-8")
        self.assertIn('<input type="checkbox" role="switch" class="switch" id="power" aria-label="FocusGuard"', page)


class TestIcon(unittest.TestCase):
    """The icon is drawn three times: assets/*.svg, Mark.qml, and web/app.js. They have to be the same drawing."""

    def setUp(self) -> None:
        self.files = {}
        for name in core.BAR_ICONS:
            paths = re.findall(r"<path ([^>]*)/>", (PLUGIN_DIR / f"assets/{name}.svg").read_text("utf-8"))
            self.files[name] = [dict(re.findall(r'([\w-]+)="([^"]*)"', path)) for path in paths]
        self.peak, self.water = (path["d"] for path in self.files["peak"])

    def test_both_icons_hold_the_same_mountain(self) -> None:
        self.assertEqual(self.files["peak"], [{"d": self.peak}, {"d": self.water, "opacity": "0.6"}])
        (badge,) = self.files["badge"]
        self.assertEqual(badge["fill-rule"], "evenodd")
        self.assertTrue(badge["d"].endswith("z" + self.peak + self.water))

    def test_the_bar_and_the_dashboard_draw_what_the_files_show(self) -> None:
        disc = self.files["badge"][0]["d"].removesuffix(self.peak + self.water)
        shapes = {"peak": self.peak, "water": self.water, "disc": disc}
        qml = (PLUGIN_DIR / "Mark.qml").read_text("utf-8")
        self.assertEqual(dict(re.findall(r'readonly property string (\w+): "([^"]*)"', qml)), shapes)
        inks = [dict(re.findall(r"^    (\w+): (.+)$", ink, re.M)) for ink in re.findall(r"^  Ink \{\n(.*?)^  \}", qml, re.M | re.S)]
        self.assertEqual(inks, [
            {"visible": 'root.icon !== "badge"', "path": "root.peak"},
            {"visible": 'root.icon !== "badge"', "path": "root.water", "opacity": "0.6"},
            {"visible": 'root.icon === "badge"', "path": "root.disc + root.peak + root.water"},
        ])
        app = (PLUGIN_DIR / "web/app.js").read_text("utf-8")
        self.assertEqual({k.lower(): d for k, d in re.findall(r'^  const (PEAK|WATER|DISC) = "([^"]*)";$', app, re.M)}, shapes)
        views = {n: re.search(r'viewBox="([^"]+)"', (PLUGIN_DIR / f"assets/{n}.svg").read_text("utf-8")).group(1) for n in core.BAR_ICONS}
        self.assertIn('  const MARK_VIEWS = { peak: "%(peak)s", badge: "%(badge)s" };\n' % views, app)
        self.assertIn('icon === "badge" ? Qt.rect(%s) : Qt.rect(%s)\n' % tuple(views[n].replace(" ", ", ") for n in ("badge", "peak")), qml)
        self.assertIn("  const MARKS = { peak: [{ d: PEAK }, { d: WATER, opacity: 0.6 }], badge: [{ d: DISC + PEAK + WATER }] };\n", app)

    def test_every_part_knows_the_same_icons(self) -> None:
        shared = (PLUGIN_DIR / "Shared.js").read_text("utf-8")
        self.assertEqual(json.loads(re.search(r"BAR_ICONS = (\[.*?\])", shared).group(1)), list(core.BAR_ICONS))
        self.assertEqual({p.stem for p in (PLUGIN_DIR / "assets").glob("*.svg")}, set(core.BAR_ICONS))

    def test_anything_else_means_the_first(self) -> None:
        self.assertEqual(json.loads(DEFAULTS.read_text("utf-8"))["barIcon"], "peak")
        for value, icon in (("peak", "peak"), ("badge", "badge"), ("Badge", "peak"), ("", "peak"), (None, "peak"), (1, "peak"), (["badge"], "peak"), ({}, "peak")):
            self.assertEqual(core.bar_icon({"barIcon": value}), icon)
        self.assertEqual(core.bar_icon({}), "peak")

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_the_bar_reads_the_file_the_same_way(self) -> None:
        script = (
            "const code = require('fs').readFileSync(process.argv[1], 'utf8').replace(/^\\.pragma.*$/m, '');"
            "const { barIconIn } = new Function(code + '; return { barIconIn };')();"
            "console.log(JSON.stringify(JSON.parse(process.argv[2]).map(barIconIn)));"
        )
        given = ['{"barIcon": "badge"}', '{"barIcon": "peak"}', '{"barIcon": ["badge"]}', '{"barIcon": "x"}', "{}", "[]", "null", "", "{"]
        done = subprocess.run(["node", "-e", script, str(PLUGIN_DIR / "Shared.js"), json.dumps(given)], capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), ["badge"] + ["peak"] * 8)


# Runs web/guide.js with stand-ins for what app.js lends it, and prints each topic as plain text.
GUIDE_AS_TEXT = r"""
const { cfg, limits, left } = JSON.parse(require("fs").readFileSync(0, "utf8"));
const text = (kids) => kids.flat(Infinity).filter((k) => k !== null && k !== undefined && k !== false).join("");
const el = (tag, attrs, ...kids) => text(kids) + (/^(p|h3|li|dt|dd|div)$/.test(tag) ? "\n" : "");
const plural = (n, one) => n + " " + one + (n === 1 ? "" : "s");
const duration = (s) => Math.round(s / 60) + "m";
const { guideTopics } = new Function(require("fs").readFileSync(process.argv[1], "utf8") + "; return { guideTopics };")();
const topics = guideTopics({
  el, swatch: () => "", disclosure: (title, ...kids) => title + "\n" + text(kids), duration, plural, cfg, limits, bankLeft: left,
  groupInfo: (id) => ({ label: "<" + id + ">", color: "" }), inGroup: (id) => cfg.labels.filter((a) => a.group === id),
  ruleSentence: () => "<what it does>", closesWindows: (r) => r.mode !== "remind" && r.action === "close" && cfg.enforcementMode !== "remind",
  warnings: cfg.warningsMinutes,
});
console.log(JSON.stringify(Object.fromEntries(topics.map((t) => [t.id, text(t.body()).replace(/\n+/g, "\n")]))));
"""


class TestGuide(unittest.TestCase):
    def setUp(self) -> None:
        self.guide = (PLUGIN_DIR / "web/guide.js").read_text("utf-8")
        self.app = (PLUGIN_DIR / "web/app.js").read_text("utf-8")
        self.page = (PLUGIN_DIR / "web/index.html").read_text("utf-8")
        self.topics = re.findall(r'^      id: "(\w+)", name: "', self.guide, re.M)
        self.sections = dict(re.findall(r'^    \["(\w+)", "([^"]+)", \w+Settings\],', self.app, re.M))
        self.views = dict(re.findall(r'data-view="(\w+)">([^<]+)<', self.page))

    def test_every_page_has_a_topic_and_every_link_leads_somewhere(self) -> None:
        self.assertGreater(len(self.sections), 5)
        about = dict(re.findall(r'(\w+): "(\w+)"', re.search(r"const TOPIC_OF = \{(.*?)\};", self.app, re.S).group(1)))
        self.assertEqual(set(about), ({*self.views} - {"settings"}) | set(self.sections))
        self.assertLessEqual(set(about.values()), set(self.topics))
        places = {**self.views, **{"settings/" + key: name for key, name in self.sections.items()}}
        links = re.findall(r'\bopen\("([^"]+)", "([^"]+)"\)', self.guide)
        self.assertGreater(len(links), len(self.topics))
        for name, target in links:
            self.assertEqual(places.get(target), name)
        for target in re.findall(r'\btopic\("[^"]+", "([^"]+)"\)', self.guide):
            self.assertIn(target, self.topics)

    def test_it_uses_the_names_that_are_on_the_screen(self) -> None:
        screen = self.app + self.page + "".join((PLUGIN_DIR / name).read_text("utf-8") for name in ("i18n/en.json", "bin/focusguard-daemon.py"))
        words = "\n".join(line for line in self.guide.splitlines() if not line.lstrip().startswith("//"))
        # Not the ones put together from a variable; those are given to reminder().
        names = {n for n in re.findall(r"\*([A-Z][^*\n]+)\*", words)} | set(re.findall(r'reminder\("([^"]+)"', words)) | {"my guess"}
        self.assertGreater(len(names), 30)
        for name in names:
            self.assertRegex(screen, r'[">. ]' + re.escape(name) + r'["<]', name)

    def test_its_commands_exist(self) -> None:
        service = (PLUGIN_DIR / "Service.qml").read_text("utf-8")
        commands = re.findall(r"omarchy-shell focusguard (\w+)", self.guide)
        self.assertGreater(len(commands), 2)
        for command in commands:
            self.assertIn(f"function {command}(", service)

    def read(self, left=None, **changes):
        cfg = {**json.loads(DEFAULTS.read_text("utf-8")), "enforcementMode": "enforce"}
        for key, value in changes.items():
            cfg[key] = {**cfg[key], **value} if isinstance(value, dict) else value
        cfg["labels"] = [{"label": "<my label>", "group": "play"}]
        given = {"cfg": cfg, "limits": [r for r in cfg["limits"] if r["enabled"]], "left": left}
        done = subprocess.run(["node", "-e", GUIDE_AS_TEXT, str(PLUGIN_DIR / "web/guide.js")], input=json.dumps(given), capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        out = json.loads(done.stdout)
        self.assertEqual(list(out), self.topics)
        for name, text in out.items():
            self.assertNotRegex(text, r"undefined|NaN|\[object|null|[*`]", name)
        return out

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_its_numbers_are_the_users(self) -> None:
        out = self.read(
            left=1260, afkTimeoutSeconds=100, minDwellSeconds=7, warningsMinutes=[12, 3], limitRepeatMinutes=60, presence={"maxWatchMinutes": 90},
            playBank={"earnMinutesPerWorkHour": 30, "dailyBasePlayMinutes": 25, "dailyMaxPlayMinutes": 80}, ml={"confidenceThreshold": 0.61},
            coach={"focusMinutes": 35, "breakMinutes": 8, "driftMinutes": 4, "driftAgainMinutes": 15, "nudgeEnabled": False, "standMinutes": 75},
        )
        for topic, wanted in {
            "today": ["After 1 minute 40 seconds without", "for up to 1 hour 30 minutes", "less than 7 seconds"],
            "guesses": ["at least 61% sure"],
            "bank": ["25mevery day", "+60m", "=80mbecause a day never gives more", "−30m", "=50m", "every 2 minutes of focus", "more than 1 hour 20 minutes", "have 21m left"],
            "limits": ["12 minutes left", "3 minutes left", "again every hour if", "such as <my label>"],
            "sessions": ["35 minutes means", "a break of 8 minutes", "After 4 minutes of chill", "once every 15 minutes", "something useful\nOff.", "After 1 hour 15 minutes without"],
        }.items():
            for text in wanted:
                self.assertIn(text, out[topic])

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_it_is_true_with_things_switched_off(self) -> None:
        usual = self.read()
        self.assertIn("Gaming Limit can do that now", usual["start"])
        self.assertIn("Not now. Only remind me is on", self.read(enforcementMode="remind")["start"])
        self.assertIn("an empty bank can close a window", usual["bank"])
        self.assertNotIn("Right now", usual["bank"], "nothing counted yet")

        remind = self.read(enforcementMode="remind")
        self.assertIn("Not now.", remind["start"])
        self.assertIn("Used upA reminder. Nothing closes.", remind["limits"])
        self.assertNotIn("can close a window", remind["bank"])

        # Without a warning ahead there are five minutes to save, as CLOSE_GRACE_SECONDS in the daemon.
        silent = self.read(warningsMinutes=[])["limits"]
        self.assertIn("5 minutes laterThe window closes.", silent)
        self.assertNotIn("minutes left", silent)
        self.assertIn("CLOSE_GRACE_SECONDS = 300.0", (BIN_DIR / "focusguard-daemon.py").read_text("utf-8"))

        bare = self.read(limits=[], playBank={"enabled": False}, ml={"enabled": False}, minDwellSeconds=0, presence={"detectWatching": False}, privacy={"redactPrivateWindows": False})
        self.assertIn("No limit is on.", bare["limits"])
        self.assertIn("The chill bank is off.", bare["bank"])
        self.assertNotIn("earns", bare["start"])
        self.assertNotIn("spend", bare["today"])
        self.assertIn("Every window is saved", bare["today"])
        self.assertNotIn("% sure", bare["guesses"])
        self.assertIn("only corrects the past", bare["labels"])
        self.assertIn("Their titles are saved like all others", bare["data"])

        self.assertIn("60mevery day", self.read(playBank={"mode": "fixed"})["bank"])
        self.assertIn("no chill time at all", self.read(playBank={"dailyMaxPlayMinutes": 0})["bank"])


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
        dash._app_names = dash.AppNames([])  # Not the launchers of whoever runs the tests.
        patcher = mock.patch.object(dash, "app_names", lambda fresh=False: dash._app_names)
        patcher.start()
        self.addCleanup(patcher.stop)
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
        status, out = self.edit(list="limits", op="add", item={**rule, "id": "bad", "pattern": "gardening"})
        self.assertEqual(status, 400)
        self.assertIn("playing", out["error"])

    def test_category_activity(self) -> None:
        def saved(name):
            return next(c for c in self.config()["categories"] if c["name"] == name)

        item = {"name": "Mine", "group": "work", "appRegex": "a"}
        for bad in ("playing", "gardening", 3):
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
        cases = [("studying", "work", "studying"), ("Watching", "play", "watching"), ("gaming", "play", "playing"), ("worship", "neutral", "worship"), ("neutral", "neutral", None), ("focus", "work", None)]
        for label, group, activity in cases:
            status, out = self.request("POST", "/api/ml/teach", {"app": "brave", "title": "Quiet evening zzz", "label": label})
            self.assertEqual(status, 200, out)
            self.assertGreaterEqual(out["relabeled"], 1)
            _, seen = self.request("GET", "/api/overview?range=today")
            page = seen["apps"][0]["pages"][0]
            self.assertEqual((page["group"], page["taught"]), (group, True))
            if activity:
                self.assertEqual({page["activity"], seen["apps"][0]["activity"], seen["timeline"][0]["activity"]}, {activity})
                self.assertEqual(out["ml"]["activityCounts"][activity], 1)
                self.assertGreater(seen["summary"]["activities"][activity], 0)
                self.assertEqual(seen["daily"][-1]["activities"], seen["summary"]["activities"])
        self.assertEqual(self.request("POST", "/api/ml/teach", {"app": "brave", "title": "x", "label": "gardening"})[0], 400)

    def record(self, *spans) -> None:
        """Spans of (app, title, seconds), not sorted yet, one after the other up to now."""
        now = _dt.datetime.now().timestamp()
        with ActivityStore(self.db_path) as store:
            end = now
            for app, title, seconds in spans:
                store.conn.execute(
                    "INSERT INTO spans (start_ts, end_ts, app, title, category, group_name) VALUES (?,?,?,?,'Uncategorized','neutral')",
                    (end - seconds, end, app, title),
                )
                end -= seconds
            store.conn.commit()

    def teach(self, **body):
        return self.request("POST", "/api/ml/teach", body)

    def labels(self):
        with ActivityStore(self.db_path) as store:
            return {(r[0], r[1]): (r[2], r[3]) for r in store.conn.execute("SELECT app, title, group_name, activity FROM spans")}

    def test_label_a_whole_app(self) -> None:
        self.record(("Game.x86_64", "Level one", 20), ("Game.x86_64", "Level two", 10), ("Game.x86_64", "Homework notes", 5), ("other", "Level one", 5))
        self.assertEqual(self.teach(app="Game.x86_64", title="Homework notes", label="studying")[0], 200)
        status, out = self.teach(app="Game.x86_64", label="playing", scope="app")
        self.assertEqual((status, out["previous"], out["keptPages"]), (200, None, 1), out)
        labels = self.labels()
        self.assertEqual(labels[("Game.x86_64", "Level one")][0], "play")
        self.assertEqual(labels[("Game.x86_64", "Level two")][0], "play")
        self.assertEqual(labels[("Game.x86_64", "Homework notes")][0], "work", "a page labelled on its own keeps its label")
        self.assertEqual(labels[("other", "Level one")][0], "neutral")
        rules = [c for c in self.config()["categories"] if str(c.get("id")).startswith("app-label:")]
        self.assertEqual([(r["name"], r["group"], r["activity"], r["appRegex"]) for r in rules],
                         [("Chill > Gaming", "play", "playing", r"(?i)^Game\.x86_64$")], "a game joins the games, limits included")

        # New windows of the app follow it, and a second label replaces the first.
        self.assertEqual(self.request("POST", "/api/ml/test", {"app": "Game.x86_64", "title": "Level nine"})[1]["group"], "play")
        self.assertEqual(self.teach(app="game.x86_64", label="neutral", scope="app")[1]["previous"], "playing")
        self.assertEqual(sum(str(c.get("id")).startswith("app-label:") for c in self.config()["categories"]), 1)
        _, seen = self.request("GET", "/api/overview?range=today")
        game = next(a for a in seen["apps"] if a["app"] == "Game.x86_64")
        self.assertEqual((game["name"], game["taught"], game["browser"]), ("Game", True, False))
        self.assertEqual({a["app"]: a["label"] for a in self.request("GET", "/api/apps")[1]["apps"]}, {"Game.x86_64": "neutral", "other": None})

        self.assertEqual(self.teach(app="Game.x86_64", label="auto", scope="app")[1]["previous"], "neutral")
        self.assertFalse(any(str(c.get("id")).startswith("app-label:") for c in self.config()["categories"]))
        self.assertNotEqual(self.labels()[("Game.x86_64", "Level one")][0], "play")

    def test_whole_app_labels_are_refused_where_they_make_no_sense(self) -> None:
        for body in (
            {"app": "brave-browser", "label": "playing"}, {"app": "", "title": "x", "label": "playing"},
            {"app": "game", "label": "gardening"}, {"app": "game", "label": "playing", "scope": "all"},
        ):
            self.assertEqual(self.teach(**{"scope": "app", **body})[0], 400, body)
        # One site in its own window is an app like any other.
        self.assertEqual(self.teach(app="brave-chat.example.com__-Default", label="messaging", scope="app")[0], 200)

    def test_a_page_label_covers_its_counters_and_can_be_taken_back(self) -> None:
        self.record(("brave-browser", "Zzyzx page", 20), ("brave-browser", "(3) Zzyzx page", 10))
        _, seen = self.request("GET", "/api/overview?range=today")
        app = seen["apps"][0]
        self.assertEqual((app["browser"], app["pageCount"], app["pages"][0]["unsortedSec"]), (True, 1, 30))
        self.assertIsNone(self.teach(app="brave-browser", title="Zzyzx page", label="playing")[1]["previous"])
        self.assertEqual({v[0] for v in self.labels().values()}, {"play"})
        self.assertEqual(self.teach(app="brave-browser", title="(3) Zzyzx page", label="working")[1]["previous"], "playing")
        self.assertEqual({v[0] for v in self.labels().values()}, {"work"})
        status, out = self.teach(app="brave-browser", title="Zzyzx page", label="auto")
        self.assertEqual((status, out["previous"], out["ml"]["totalExamples"]), (200, "working", 0))
        self.assertEqual({v[0] for v in self.labels().values()}, {"neutral"})

    def spans(self):
        with ActivityStore(self.db_path) as store:
            return [tuple(r) for r in store.conn.execute("SELECT * FROM spans ORDER BY id")]

    def examples(self):
        with ActivityStore(self.db_path) as store:
            self.dash._make_ml(store)
            return [tuple(r) for r in store.conn.execute("SELECT * FROM ml_examples ORDER BY id")]

    def history(self) -> None:
        """Spans as different versions and choices left them, which deciding again would change."""
        now = _dt.datetime.now().timestamp()
        rows = []
        for n, (app, title) in enumerate((app, title) for app in ("brave-browser", "Game.x86_64", "editor", "steam", "mpv") for title in (
            "Algebra lecture", "(2) Algebra lecture", "Funny videos", "Zzyzx", "", core.PRIVATE_WINDOW_TITLE,
        )):
            for days, (category, group, override, activity) in enumerate((
                ("Uncategorized", "neutral", None, None), ("Focus > AI Learned", "work", None, "working"),
                ("Chill > AI Learned", "play", "play", "browsing"), ("Focus Session", "work", None, "studying"),
            )):
                start = now - days * 86400 - n * 20 - 20
                rows.append((start, start + 15, app, title, category, group, 0, override, activity))
        with ActivityStore(self.db_path) as store:
            store.conn.executemany(
                "INSERT INTO spans (start_ts, end_ts, app, title, category, group_name, is_afk, override_group, activity)"
                " VALUES (?,?,?,?,?,?,?,?,?)", rows)
            store.conn.commit()

    def test_undo_puts_back_exactly_what_a_label_changed(self) -> None:
        self.history()
        # Labels from before, one for a page and one for an app.
        self.teach(app="editor", title="Algebra lecture", label="writing")
        self.teach(app="mpv", label="watching", scope="app")
        changed = 0
        for app in ("brave-browser", "Game.x86_64", "editor", "steam", "mpv"):
            targets = [{"title": t} for t in ("Algebra lecture", "Funny videos", "Zzyzx")]
            if app != "brave-browser":
                targets.append({"scope": "app"})
            for target in targets:
                for label in ("playing", "studying", "errands", "neutral", "auto"):
                    before = self.spans(), self.examples(), sorted(map(repr, self.config()["categories"]))
                    status, out = self.teach(app=app, label=label, **target)
                    self.assertEqual(status, 200)
                    changed += before[0] != self.spans()
                    if out["undo"] is None:
                        self.assertEqual(before[0], self.spans())
                        continue
                    status, _ = self.teach(app=app, label=out["previous"] or "auto", undo=out["undo"], **target)
                    self.assertEqual(status, 200)
                    after = self.spans(), self.examples(), sorted(map(repr, self.config()["categories"]))
                    self.assertEqual(before, after, (app, target, label))
        self.assertGreater(changed, 40)

    def test_undo_leaves_what_changed_since(self) -> None:
        self.record(("brave-browser", "Zzyzx page", 20), ("brave-browser", "Zzyzx page", 10))
        out = self.teach(app="brave-browser", title="Zzyzx page", label="playing")[1]
        with ActivityStore(self.db_path) as store:
            store.conn.execute("UPDATE spans SET group_name = 'work', activity = 'coding' WHERE id = 1")
            store.conn.commit()
        self.teach(app="brave-browser", title="Zzyzx page", label="auto", undo=out["undo"])
        self.assertEqual([row[6] for row in self.spans()], ["work", "neutral"])
        # An app labelled again since keeps the later label.
        out = self.teach(app="editor", label="coding", scope="app")[1]
        self.teach(app="editor", label="writing", scope="app")
        self.teach(app="editor", label="auto", scope="app", undo=out["undo"])
        self.assertEqual(self.dash.app_label(self.config(), "editor"), "writing")

    def test_undo_after_a_restart_only_takes_the_label_back(self) -> None:
        self.record(("brave-browser", "Zzyzx page", 20), ("editor", "main", 20))
        self.teach(app="brave-browser", title="Zzyzx page", label="playing")
        self.teach(app="editor", label="coding", scope="app")
        before = self.spans()
        self.assertEqual(self.teach(app="brave-browser", title="Zzyzx page", label="auto", undo="gone")[0], 200)
        self.assertEqual(self.teach(app="editor", label="errands", scope="app", undo="gone")[0], 200)
        self.assertEqual(self.spans(), before)
        self.assertEqual(self.examples(), [])
        self.assertEqual(self.dash.app_label(self.config(), "editor"), "errands")

    def test_only_the_latest_labels_can_be_undone(self) -> None:
        tokens = [self.server.remember_undo({"spans": [n], "added": [], "removed": []}) for n in range(self.dash.MAX_UNDO + 3)]
        self.assertIsNone(self.server.take_undo(tokens[2]))
        self.assertEqual(self.server.take_undo(tokens[3])["spans"], [3])
        self.assertIsNone(self.server.take_undo(tokens[3]), "once")
        self.assertIsNone(self.server.remember_undo({"spans": [], "added": [], "removed": []}))

    def test_the_dashboard_is_never_a_question(self) -> None:
        own = "brave-127.0.0.1__-Default"
        self.record((own, "FocusGuard Dashboard", 900), ("brave-browser", "FocusGuard Dashboard - Brave", 900),
                    ("brave-browser", "Algebra lecture homework", 900), ("Game.x86_64", "Zzyzx", 900), ("tool", "Zzyzx", 900))
        _, seen = self.request("GET", "/api/overview?range=week")
        apps = {a["app"]: a for a in seen["apps"]}
        self.assertEqual((apps[own]["name"], apps[own]["unsortedSec"], apps[own]["guess"]), ("FocusGuard Dashboard", 0, None))
        self.assertEqual({p["title"]: (p["unsortedSec"], p["guess"]) for p in apps["brave-browser"]["pages"]},
                         {"FocusGuard Dashboard - Brave": (0, None), "Algebra lecture homework": (900, "studying")})
        self.assertEqual((apps["Game.x86_64"]["guess"], apps["tool"]["guess"]), ("playing", None))
        # Nothing says which kind of chill this is, so the guess stops at the group.
        with mock.patch.object(self.dash.PersonalClassifier, "judge", return_value={
            "group": "play", "confidence": 0.6, "probs": {}, "taught": False, "because": [],
        }):
            _, seen = self.request("GET", "/api/overview?range=week")
            self.assertEqual(next(a["guess"] for a in seen["apps"] if a["app"] == "tool"), "play")
        _, insights = self.request("GET", "/api/insights?days=7")
        asked = {(q["app"], q["title"]) for q in insights["reviewQueue"]}
        self.assertIn(("tool", "Zzyzx"), asked)
        self.assertFalse([t for _, t in asked if "FocusGuard" in t])

    def test_chill_bank_and_warnings_take_only_sensible_numbers(self) -> None:
        def save(**changes):
            return self.request("POST", "/api/config", {"changes": changes})[0]

        good = {"playBank": {"earnMinutesPerWorkHour": 25, "mode": "fixed"}, "warningsMinutes": [10, 2.5], "snoozeMinutes": 10}
        self.assertEqual(save(**good), 200)
        cfg = self.config()
        self.assertEqual((cfg["playBank"]["earnMinutesPerWorkHour"], cfg["playBank"]["dailyBasePlayMinutes"]), (25, 15))
        for bad in (
            {"playBank": {"earnMinutesPerWorkHour": "20"}}, {"playBank": {"dailyBasePlayMinutes": None}}, {"playBank": {"dailyMaxPlayMinutes": -1}},
            {"playBank": {"fixedDailyPlayMinutes": 721}}, {"playBank": {"dailyMaxPlayMinutes": True}}, {"playBank": {"dailyMaxPlayMinutes": float("nan")}},
            {"playBank": {"enabled": "yes"}}, {"playBank": {"mode": "free"}}, {"playBank": {"mode": []}}, {"playBank": []},
            {"warningsMinutes": "5"}, {"warningsMinutes": ["5"]}, {"warningsMinutes": [-1]}, {"warningsMinutes": [1] * 11},
            {"snoozeMinutes": "5"}, {"snoozeMinutes": 0}, {"enforcementMode": "never"}, {"enforcementMode": None},
        ):
            self.assertEqual(save(**bad), 400, bad)
            self.assertEqual(self.request("POST", "/api/config", {**cfg, **bad})[0], 400, bad)
        self.assertEqual(self.config(), cfg)

    def test_the_main_switch_is_saved_and_takes_only_true_or_false(self) -> None:
        def enabled():
            return self.request("GET", "/api/config")[1]["enabled"]

        self.assertIs(enabled(), True)
        cfg = self.config()
        del cfg["enabled"]
        save_config(cfg, self.cfg_path)
        self.assertIs(enabled(), True, "a missing setting means on")
        for on in (False, True):
            status, body = self.request("POST", "/api/config", {"changes": {"enabled": on}})
            self.assertEqual((status, body["config"]["enabled"], self.config()["enabled"], enabled()), (200, on, on, on))
        before = self.config()
        for bad in ("false", "", 0, 1, None, [], {}):
            self.assertEqual(self.request("POST", "/api/config", {"changes": {"enabled": bad}})[0], 400, bad)
        self.assertEqual(self.config(), before)

    def test_the_icon_is_the_one_that_was_chosen(self) -> None:
        def shown():
            conn = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=10)
            try:
                conn.request("GET", "/icon.svg?again")
                resp = conn.getresponse()
                self.assertEqual((resp.status, resp.getheader("Content-Type"), resp.getheader("Cache-Control")), (200, "image/svg+xml", "no-cache"))
                return resp.read()
            finally:
                conn.close()

        files = {name: (PLUGIN_DIR / f"assets/{name}.svg").read_bytes() for name in core.BAR_ICONS}
        self.assertEqual(shown(), files["peak"])
        for name in ("badge", "peak", "badge"):
            status, body = self.request("POST", "/api/config", {"changes": {"barIcon": name}})
            self.assertEqual((status, body["config"]["barIcon"], self.config()["barIcon"]), (200, name, name))
            self.assertEqual(shown(), files[name])
        for bad in ("Badge", "../peak", "", None, 1, ["badge"], {}):
            self.assertEqual(self.request("POST", "/api/config", {"changes": {"barIcon": bad}})[0], 400, bad)
        self.assertEqual(self.config()["barIcon"], "badge")

        # Written by hand: shown as the first one, and left as it is when something else is saved.
        save_config({**self.config(), "barIcon": "../badge"}, self.cfg_path)
        self.assertEqual(shown(), files["peak"])
        self.assertEqual(self.request("POST", "/api/config", {"changes": {"snoozeMinutes": 7}})[0], 200)
        self.assertEqual(self.config()["barIcon"], "../badge")

    def test_notification_settings(self) -> None:
        def save(**changes):
            return self.request("POST", "/api/config", {"changes": changes})[0]

        self.assertEqual(save(limitRepeatMinutes=0, warningsMinutes=[15, 3]), 200)
        self.assertEqual(save(coach={"driftEnabled": False, "driftMinutes": 30, "driftAgainMinutes": 5}), 200)
        cfg = self.config()
        self.assertEqual((cfg["limitRepeatMinutes"], cfg["warningsMinutes"], cfg["coach"]["driftEnabled"], cfg["coach"]["driftMinutes"]),
                         (0, [15, 3], False, 30))
        self.assertEqual(cfg["coach"]["nudgeMinutes"], 30, "the rest stays")
        nan, inf = float("nan"), float("inf")
        for bad in (*({"limitRepeatMinutes": v} for v in (-1, 1441, 2.5, "10", True, None, nan, inf, [])),
                    *({"coach": {"driftMinutes": v}} for v in (0, 31, 2.5, "2", True, None, nan, inf)),
                    *({"coach": {"driftAgainMinutes": v}} for v in (4, 61, True, None)), {"coach": {"driftEnabled": 1}}):
            self.assertEqual(save(**bad), 400, bad)
        self.assertEqual(self.config(), cfg)
        # Written by hand: extra times stay until a warning is changed, and a broken repeat does not stop other saves.
        save_config({**cfg, "warningsMinutes": [20, 7, 2.5], "limitRepeatMinutes": "x"}, self.cfg_path)
        self.assertEqual(save(minDwellSeconds=2), 200)
        self.assertEqual((self.config()["warningsMinutes"], self.config()["limitRepeatMinutes"]), ([20, 7, 2.5], 10))

    def test_clear_command_forgets_whole_apps_too(self) -> None:
        loader = importlib.machinery.SourceFileLoader("focusguard_cli_for_dashboard", str(BIN_DIR / "focusguard"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        cli = importlib.util.module_from_spec(spec)
        loader.exec_module(cli)
        for name in ("ensure_config", "save_config", "config_lock", "ActivityStore"):
            patcher = mock.patch.object(cli, name, getattr(self.dash, name))
            patcher.start()
            self.addCleanup(patcher.stop)
        for option, left in (("--today", 1), ("--history", 1), ("--model", 0), ("--all", 0)):
            self.teach(app="editor", label="coding", scope="app")
            with contextlib.redirect_stdout(io.StringIO()):
                args = cli.build_parser().parse_args(["clear", option])
                self.assertEqual(args.func(args), 0)
            labelled = [c for c in self.config()["categories"] if str(c.get("id")).startswith("app-label:")]
            self.assertEqual(len(labelled), left, option)

    def test_a_labelled_app_keeps_the_limits_that_fit(self) -> None:
        def name_after(app, label):
            self.assertEqual(self.teach(app=app, label=label, scope="app")[0], 200)
            return next(c["name"] for c in self.config()["categories"] if c.get("id") == "app-label:" + app.lower())

        self.assertEqual(name_after("steam", "playing"), "Chill > Gaming")
        self.assertEqual(name_after("mpv", "watching"), "Chill > Video")
        self.assertEqual(name_after("steam", "browsing"), "Chill > Steam", "no longer a game, so no longer a gaming limit")
        self.assertEqual(name_after("mpv", "studying"), "Focus > Mpv")
        # Two apps with one name must not share one activity.
        self.assertEqual(name_after("steam_app_1", "browsing"), "Chill > Steam game")
        self.assertEqual(name_after("steam_app_2", "watching"), "Chill > Steam game (steam_app_2)")
        for app, activity in (("steam_app_1", "browsing"), ("steam_app_2", "watching"), ("steam", "browsing")):
            self.assertEqual(self.request("POST", "/api/ml/test", {"app": app, "title": "Zzyzx"})[1]["activity"], activity, app)

    def test_a_labelled_app_outlives_its_history(self) -> None:
        self.record(("My.Tool", "Main", 20))
        self.teach(app="My.Tool", label="coding", scope="app")
        self.request("POST", "/api/data/clear", {"target": "history"})
        _, out = self.request("GET", "/api/apps")
        self.assertEqual([(a["app"], a["label"]) for a in out["apps"]], [("My.Tool", "coding")])

    def test_a_label_given_while_guessing_is_off_can_be_taken_back(self) -> None:
        self.record(("brave-browser", "Zzyzx page", 20))
        self.request("POST", "/api/ml/settings", {"enabled": False})
        self.teach(app="brave-browser", title="Zzyzx page", label="playing")
        self.assertEqual({v[0] for v in self.labels().values()}, {"play"})
        self.teach(app="brave-browser", title="Zzyzx page", label="auto")
        self.assertEqual({v[0] for v in self.labels().values()}, {"neutral"})

    def test_forgetting_the_labels_forgets_whole_apps_too(self) -> None:
        for target in ("model", "all"):
            self.teach(app="game", label="playing", scope="app")
            self.teach(app="brave-browser", title="A page", label="working")
            before = [c for c in self.config()["categories"] if not str(c.get("id")).startswith("app-label:")]
            status, out = self.request("POST", "/api/data/clear", {"target": target})
            self.assertEqual((status, out["ml"]["totalExamples"]), (200, 0))
            self.assertEqual(self.config()["categories"], before)

    def test_every_activity_can_be_chosen(self) -> None:
        _, out = self.request("GET", "/api/activities")
        self.assertEqual([a["id"] for a in out["activities"]], list(core.ACTIVITIES))
        self.record(("editor", "Zzyzx", 20))
        for activity, group in core.ACTIVITIES.items():
            self.assertEqual(self.teach(app="editor", label=activity, scope="app")[0], 200, activity)
            self.assertEqual(self.request("GET", "/api/apps")[1]["apps"][0]["label"], activity)
            self.assertEqual(self.labels()[("editor", "Zzyzx")], (group, activity))
            _, seen = self.request("GET", "/api/overview?range=today")
            self.assertEqual({k for k, v in seen["summary"]["activities"].items() if v}, {activity})
        status, out = self.edit(list="categories", op="add", item={"name": "C", "group": "play", "activity": "coding"})
        self.assertEqual(status, 400)
        self.assertIn("playing or watching or browsing", out["error"])

    def activities(self):
        return self.request("GET", "/api/activities")[1]

    def label_edit(self, op, **edit):
        return self.edit(list="activities", op=op, **edit)

    def test_labels_are_added_renamed_removed_and_restored(self) -> None:
        self.addCleanup(core.use_labels, None)
        before = self.activities()
        self.assertEqual((before["removed"], before["labelRules"]), ([], {"maxPerGroup": 6, "maxName": 18}))
        self.assertEqual({(a["builtin"], a["renamed"]) for a in before["activities"]}, {(True, False)})

        status, out = self.label_edit("add", item={"label": "أطروحة 🧪", "group": "work"})
        mine = out["activity"]["id"]
        self.assertEqual((status, out["ok"]), (200, True))
        self.assertEqual(out["config"]["activities"], [{"id": mine, "label": "أطروحة 🧪", "group": "work"}])
        status, out = self.label_edit("rename", key="coding", label="Programming")
        self.assertEqual((status, "activity" in out), (200, False))
        self.assertEqual(self.label_edit("remove", key="errands", into=None)[0], 200)
        now = self.activities()
        work = [a for a in now["activities"] if a["group"] == "work"]
        self.assertEqual([a["id"] for a in work], ["coding", "writing", "studying", "working", mine])
        self.assertEqual((work[0]["label"], work[0]["builtin"], work[0]["renamed"]), ("Programming", True, True))
        self.assertEqual((work[4]["label"], work[4]["builtin"], work[4]["renamed"], work[4]["aliases"]), ("أطروحة 🧪", False, False, []))
        self.assertEqual(now["removed"], [{"id": "errands", "label": "Errands", "group": "neutral", "into": None, "builtin": True}])
        old = {a["id"]: a["color"] for a in before["activities"]}
        self.assertEqual({a["color"] for a in now["activities"] if a["id"] in old and a["color"] != old[a["id"]]}, set())
        self.assertEqual(len({a["color"] for a in work}), 5)

        self.assertEqual(self.label_edit("restore", key="errands")[0], 200)
        self.assertEqual(self.label_edit("rename", key="coding", label="")[0], 200)
        self.assertEqual([a["label"] for a in self.activities()["activities"] if a["builtin"]], [a["label"] for a in before["activities"]])

    def test_label_edits_that_make_no_sense_are_refused(self) -> None:
        ensure_config(self.cfg_path, DEFAULTS)
        before = self.cfg_path.read_bytes()
        for edit in (
            {"op": "add"}, {"op": "add", "item": {"label": "Focus", "group": "work"}}, {"op": "add", "item": {"label": "x", "group": "gaming"}},
            {"op": "add", "item": {"label": "a\ud800", "group": "work"}}, {"op": "rename", "key": "coding", "label": "Writing"},
            {"op": "remove", "key": "coding"}, {"op": "remove", "key": "coding", "into": "playing"}, {"op": "remove", "key": ["x"]},
            {"op": "restore", "key": "coding"}, {"op": "delete", "key": "coding"}, {"op": "update", "key": "coding", "set": {}},
        ):
            status, out = self.label_edit(edit.pop("op"), **edit)
            self.assertEqual((status, out["ok"]), (400, False), edit)
            self.assertRegex(out["error"], r"^\S.*\.$")
        self.assertEqual(self.request("POST", "/api/config", {"changes": {"activities": []}})[0], 400)
        self.assertEqual(self.cfg_path.read_bytes(), before)

    def test_a_label_of_your_own_can_be_taught_and_limited(self) -> None:
        self.addCleanup(core.use_labels, None)
        mine = self.label_edit("add", item={"label": "Chess", "group": "play"})[1]["activity"]["id"]
        self.record(("brave-browser", "Zzyzx page", 90), ("editor", "Zzyzx", 80))
        self.assertEqual(self.teach(app="brave-browser", title="Zzyzx page", label=mine)[0], 200)
        self.assertEqual(self.teach(app="editor", label=mine, scope="app")[0], 200)
        self.assertEqual(set(self.labels().values()), {("play", mine)})
        _, seen = self.request("GET", "/api/overview?range=today")
        self.assertEqual(seen["summary"]["activities"][mine], 170)
        self.teach(app="editor", label="auto", scope="app")

        rule = {"id": "c", "name": "Chess limit", "matchType": "group", "pattern": mine, "mode": "remind"}
        self.assertEqual(self.edit(list="limits", op="add", item=rule)[0], 200)
        self.assertEqual(self.edit(list="categories", op="add", item={"name": "Boards", "group": "play", "activity": mine})[0], 200)
        self.assertEqual(self.edit(list="categories", op="add", item={"name": "B", "group": "work", "activity": mine})[0], 400)
        error = self.label_edit("remove", key=mine, into="browsing")[1]["error"]
        self.assertIn('the limit "Chess limit", the matching rule "Boards"', error)
        self.edit(list="limits", op="delete", key="c")
        self.edit(list="categories", op="delete", key="Boards")

        self.assertEqual(self.label_edit("remove", key=mine, into="browsing")[0], 200)
        _, out = self.teach(app="brave-browser", title="Zzyzx page", label="playing")
        self.assertEqual(out["previous"], mine, "the raw label, to undo with")
        self.assertEqual(self.teach(app="brave-browser", title="Zzyzx page", undo=out["undo"], label="browsing")[0], 200)
        _, seen = self.request("GET", "/api/overview?range=today")
        self.assertNotIn(mine, json.dumps(seen))
        self.assertEqual(self.request("POST", "/api/ml/test", {"app": "brave-browser", "title": "Zzyzx page"})[1]["activity"], "browsing")
        self.assertEqual(self.edit(list="limits", op="add", item=rule)[0], 400, "a limit needs a label that is there")
        self.label_edit("restore", key=mine)
        self.assertEqual(self.request("POST", "/api/ml/test", {"app": "brave-browser", "title": "Zzyzx page"})[1]["activity"], mine)

    def test_an_app_keeps_its_label_while_it_is_removed(self) -> None:
        self.addCleanup(core.use_labels, None)
        mine = self.label_edit("add", item={"label": "Chess", "group": "play"})[1]["activity"]["id"]
        self.record(("editor", "Zzyzx", 80), ("mailer", "Inbox", 70))

        def rule(app):
            return next((c for c in self.config()["categories"] if c.get("id") == f"app-label:{app}"), {})

        def shown():
            """The label of each app in Settings, on Today, and as decided again."""
            apps = self.request("GET", "/api/apps")[1]["apps"]
            today = self.request("GET", "/api/overview")[1]["apps"]
            return [(a["label"], next(t["activity"] for t in today if t["app"] == a["app"]),
                     self.request("POST", "/api/ml/test", {"app": a["app"], "title": "New"})[1]["activity"])
                    for a in sorted(apps, key=lambda a: a["app"])]

        self.teach(app="editor", label=mine, scope="app")
        self.teach(app="mailer", label="messaging", scope="app")
        before = shown()
        self.assertEqual(before, [(mine,) * 3, ("messaging",) * 3])
        self.assertEqual(self.label_edit("remove", key=mine, into="browsing")[0], 200)
        self.assertEqual(self.label_edit("remove", key="messaging", into=None)[0], 200)
        self.assertEqual((rule("editor")["activity"], rule("mailer")["activity"]), (mine, "messaging"))
        self.assertEqual(shown(), [("browsing",) * 3, ("neutral", None, None)])

        # It can still be edited, deleted and brought back, and labelled again.
        edit = {"list": "categories", "key": "app-label:editor"}
        stored = rule("editor")
        self.assertEqual(self.edit(op="update", set={"priority": 900, "activity": mine}, **edit)[0], 200)
        self.assertEqual(rule("editor"), {**stored, "priority": 900})
        self.assertEqual(self.edit(op="delete", **edit)[0], 200)
        self.assertEqual(self.edit(list="categories", op="add", item=stored)[0], 200)
        self.assertEqual(rule("editor"), stored)
        _, out = self.teach(app="editor", label="coding", scope="app")
        self.assertEqual((out["previous"], rule("editor")["activity"]), (mine, "coding"))
        self.assertEqual(self.teach(app="editor", label=mine, scope="app", undo=out["undo"])[0], 200)
        self.assertEqual(rule("editor"), stored, "undo brings the raw label back")
        self.assertEqual(shown()[0], ("browsing",) * 3)
        self.label_edit("restore", key=mine)
        self.assertEqual(shown()[0], before[0])
        self.label_edit("remove", key=mine, into="browsing")
        # Also from a server that was started again and does not know the token.
        for app, was in (("editor", mine), ("mailer", "messaging")):
            _, out = self.teach(app=app, label="coding", scope="app")
            self.assertEqual(self.teach(app=app, label=out["previous"], scope="app", undo="gone")[0], 200)
            self.assertEqual(rule(app)["activity"], was)

        self.label_edit("restore", key=mine)
        self.label_edit("restore", key="messaging")
        # Without the token only the label went back, so past time is still Coding.
        self.assertEqual([(a[0], a[2]) for a in shown()], [(a[0], a[2]) for a in before])

    def test_a_rule_that_names_a_removed_label_by_hand_can_still_be_edited(self) -> None:
        self.addCleanup(core.use_labels, None)
        self.label_edit("remove", key="writing", into="coding")
        cfg = self.config()
        cfg["categories"].append({"name": "Hand", "group": "work", "appRegex": "x", "activity": "writing"})
        save_config(cfg, self.cfg_path)
        self.assertEqual(self.edit(list="categories", op="update", key="Hand", set={"appRegex": "y"})[0], 200)
        self.assertEqual(self.config()["categories"][-1]["activity"], "writing")
        item = {"name": "New", "group": "work", "appRegex": "x", "activity": "writing"}
        self.assertEqual(self.edit(list="categories", op="add", item=item)[0], 400)

    def test_a_damaged_label_list_is_no_trouble(self) -> None:
        self.addCleanup(core.use_labels, None)
        ids = [a["id"] for a in self.activities()["activities"]]
        for junk in ("x", [None, {"id": 3}, {"id": "coding", "removed": True, "into": "coding"}]):
            cfg = {**ensure_config(self.cfg_path, DEFAULTS), "activities": junk}
            save_config(cfg, self.cfg_path)
            text = self.cfg_path.read_bytes()
            self.assertIn(len(self.activities()["activities"]), (len(ids), len(ids) - 1))
            for path in ("/api/overview", "/api/insights", "/api/apps", "/api/config"):
                self.assertEqual(self.request("GET", path)[0], 200)
            self.assertEqual(self.cfg_path.read_bytes(), text)
            self.assertEqual(self.request("POST", "/api/config", {"changes": {"minDwellSeconds": 2}})[0], 200)
            self.assertEqual(self.config()["activities"], junk)

    def test_away_settings(self) -> None:
        def save(**changes):
            return self.request("POST", "/api/config", {"changes": changes})[0]

        self.assertEqual(save(presence={"maxWatchMinutes": 0}), 200)
        self.assertEqual(save(presence={"detectWatching": False}, afkTimeoutSeconds=300), 200)
        cfg = self.config()
        self.assertEqual((cfg["presence"]["maxWatchMinutes"], cfg["presence"]["detectWatching"], cfg["afkTimeoutSeconds"]), (0, False, 300))
        for bad in (
            {"presence": {"detectWatching": 1}}, {"presence": {"maxWatchMinutes": 601}}, {"presence": {"maxWatchMinutes": -1}},
            {"presence": {"maxWatchMinutes": True}}, {"presence": {"maxWatchMinutes": 1.5}}, {"presence": []}, {"presence": None},
            {"afkTimeoutSeconds": 29}, {"afkTimeoutSeconds": 3601}, {"afkTimeoutSeconds": "180"}, {"afkTimeoutSeconds": True},
        ):
            self.assertEqual(save(**bad), 400, bad)
        self.assertEqual(self.config(), cfg)
        # A value written by hand does not stop other settings from being saved.
        save_config({**cfg, "afkTimeoutSeconds": 5}, self.cfg_path)
        self.assertEqual(save(minDwellSeconds=2), 200)

    def test_patterns_that_do_not_work_are_refused(self) -> None:
        self.assertEqual(self.edit(list="categories", op="add", item={"name": "C", "group": "work", "appRegex": "(oops"})[0], 400)
        self.assertEqual(self.edit(list="limits", op="add", item={"id": "r", "name": "R", "matchType": "app", "pattern": "[a"})[0], 400)
        self.assertEqual(self.edit(list="limits", op="update", key="gaming-timer", set={"pattern": "(oops"})[0], 400)
        self.assertEqual(self.edit(list="limits", op="update", key="gaming-timer", set={"matchType": "group"})[0], 400, "its pattern is no group")
        self.assertEqual(self.edit(list="limits", op="update", key="gaming-timer", set={"matchType": "group", "pattern": "playing"})[0], 200)

    def test_overview_of_an_earlier_day(self) -> None:
        noon = _dt.datetime.combine(_dt.date.today() - _dt.timedelta(days=1), _dt.time(12)).timestamp()
        with ActivityStore(self.db_path) as store:
            store.record_span(noon, noon + 1200, "editor", "main", "Focus > Coding", "work", False, activity="working")
            store.record_span(noon + 1200, noon + 1500, "", "", "Uncategorized", "neutral", True)
        date = _dt.date.fromtimestamp(noon).isoformat()
        _, out = self.request("GET", f"/api/overview?range=today&date={date}")
        self.assertEqual((out["date"], out["firstDate"], out["summary"]["workSec"], out["summary"]["afkSec"]), (date, date, 1200, 300))
        self.assertEqual(out["streaks"]["longestFocusMin"], 20)
        self.assertEqual([(a["name"], a["seconds"], a["pageCount"]) for a in out["apps"]], [("Editor", 1200, 1)])
        self.assertEqual(out["timeline"][0]["name"], "Editor")
        _, now = self.request("GET", "/api/overview?range=today")
        self.assertEqual((now["apps"], now["streaks"]["longestFocusMin"], now["firstDate"]), ([], 0.0, date))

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

    def raw(self, data: bytes) -> bytes:
        """Everything the server says to these bytes on one connection."""
        with socket.create_connection(("127.0.0.1", self.server.port), timeout=2) as conn:
            out = b""
            with contextlib.suppress(OSError):  # It may hang up first.
                conn.sendall(data)
                conn.shutdown(socket.SHUT_WR)
            with contextlib.suppress(ConnectionResetError):
                while part := conn.recv(65536):
                    out += part
            return out

    def test_a_refused_body_is_never_read_as_a_request(self) -> None:
        """A site whose name leads to 127.0.0.1 could hide a request that looks local in the body of its own."""
        ensure_config(self.cfg_path, DEFAULTS)
        body = b'{"edit": {"list": "studyKeywords", "op": "add", "item": "evil"}}'
        hidden = b"POST /api/config HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nContent-Length: %d\r\n\r\n" % (self.server.port, len(body)) + body
        here = b"127.0.0.1:%d" % self.server.port
        for name, host, extra in (
            ("foreign host", b"evil.example:%d" % self.server.port, b"Content-Length: %d" % len(hidden)),
            ("too large", here, b"Content-Length: 99999999"),
            ("bad length", here, b"Content-Length: many"),
            ("negative length", here, b"Content-Length: -1"),
            ("chunked", here, b"Transfer-Encoding: chunked"),
        ):
            for path in (b"/api/config", b"/api/heartbeat"):
                with self.subTest(name, path=path):
                    out = self.raw(b"POST %s HTTP/1.1\r\nHost: %s\r\n%s\r\n\r\n" % (path, host, extra) + hidden)
                    self.assertEqual(out.count(b"HTTP/1.1 "), 1, out)
                    self.assertNotIn("evil", self.cfg_path.read_text())

    def test_requests_name_this_server(self) -> None:
        for host in (b"", b"Host:\r\n", b"Host: evil.example\r\n", b"Host: 127.0.0.1.evil.example\r\n"):
            self.assertIn(b" 403 ", self.raw(b"GET /api/health HTTP/1.1\r\n" + host + b"\r\n").split(b"\r\n")[0], host)

    def test_only_this_user_is_answered(self) -> None:
        with socket.create_connection(("127.0.0.1", self.server.port), timeout=2) as conn:
            self.assertEqual(self.dash._socket_owner(conn.getsockname(), conn.getpeername()), os.getuid())
        self.assertEqual(self.request("GET", "/api/health"), (200, {"ok": True}))
        self.assertTrue(self.dash._health_check(self.server.port))
        for owner in (os.getuid() + 1, None):
            with mock.patch.object(self.dash, "_socket_owner", return_value=owner):
                self.assertEqual(self.raw(b"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"), b"")

    def open_connections(self, count: int) -> list:
        conns = [socket.create_connection(("127.0.0.1", self.server.port), timeout=5) for _ in range(count)]
        for conn in conns:
            self.addCleanup(conn.close)
        return conns

    def wait_until(self, check) -> None:
        until = time.monotonic() + 5
        while not check():
            self.assertLess(time.monotonic(), until, "waited too long")
            time.sleep(0.005)

    def test_only_so_many_connections_get_a_thread(self) -> None:
        most = self.dash.MAX_CONNECTIONS
        conns = self.open_connections(most)
        self.wait_until(lambda: len(self.server._open) == most)
        threads = threading.active_count()
        for extra in self.open_connections(20):
            with contextlib.suppress(ConnectionResetError):
                self.assertEqual(extra.recv(100), b"", "one too many is closed at once")
        self.assertEqual((len(self.server._open), threading.active_count()), (most, threads))
        for conn in conns:
            conn.close()
        self.wait_until(lambda: not self.server._open)
        self.assertEqual(self.request("GET", "/api/health")[0], 200)

    def test_a_connection_cannot_be_kept_open(self) -> None:
        """Neither by silence nor by sending a byte now and then, in the head or in the body."""
        with mock.patch.object(self.dash, "CONNECTION_SEC", 0.4):
            began = time.monotonic()
            silent, head, body = conns = self.open_connections(3)
            head.sendall(b"GET /api/health HTTP/1.1\r\nX: ")
            body.sendall(b"POST /api/heartbeat HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 1000\r\n\r\n")
            self.wait_until(lambda: len(self.server._open) == 3)
            while self.server._open:
                self.assertLess(time.monotonic() - began, 4)
                for conn in (head, body):
                    with contextlib.suppress(OSError):
                        conn.sendall(b"1")
                time.sleep(0.02)
        self.assertGreaterEqual(time.monotonic() - began, 0.4)
        self.assertEqual(self.request("GET", "/api/health")[0], 200)

    def test_one_answer_per_connection(self) -> None:
        ask = b"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
        out = self.raw(ask + ask)
        self.assertEqual(out.count(b"HTTP/1.1 "), 1)
        self.assertIn(b"Connection: close", out)

    def download(self, query: str):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=10)
        self.addCleanup(conn.close)
        conn.request("GET", f"/api/export?range=all&{query}")
        resp = conn.getresponse()
        return resp.status, resp.read()

    def fill(self, count: int) -> None:
        with ActivityStore(self.db_path) as store:
            store.conn.executemany(
                "INSERT INTO spans (start_ts, end_ts, app, title, category, group_name) VALUES (?, ?, 'code', ?, 'Work > Coding', 'work')",
                ((i * 10.0, i * 10.0 + 9, f"File {i} قرآن " + "x" * 200) for i in range(count)),
            )
            store.conn.commit()

    def test_a_download_is_whole_and_never_held_in_memory(self) -> None:
        ensure_config(self.cfg_path, DEFAULTS)
        self.fill(20000)
        before = set(self.dir.iterdir())
        for fmt in ("csv", "aw-json"):
            with self.subTest(fmt):
                largest = []
                send = self.dash.DashboardRequestHandler._send_head

                def head(handler, *args, **kwargs):
                    largest.append(tracemalloc.get_traced_memory()[1])
                    send(handler, *args, **kwargs)

                tracemalloc.start()
                try:
                    with mock.patch.object(self.dash.DashboardRequestHandler, "_send_head", head):
                        status, data = self.download(f"format={fmt}")
                finally:
                    tracemalloc.stop()
                self.assertEqual(status, 200)
                self.assertLess(largest[0], 2_000_000)
                self.assertGreater(len(data), 5_000_000)
                with ActivityStore(self.db_path) as store:
                    saved = (store.export_csv if fmt == "csv" else store.export_aw_json)(0, 1e10, self.dir / "o").read_bytes()
                (self.dir / "o").unlink()
                if fmt == "csv":
                    self.assertEqual(data, saved)
                else:  # Made at another moment, which it names.
                    drop = lambda raw: [line for line in raw.splitlines() if b'"created"' not in line]
                    self.assertEqual(drop(data), drop(saved))
        self.assertLessEqual(set(self.dir.iterdir()), before | {self.cfg_path}, "nothing is left behind")

    def test_a_download_that_is_too_large_says_so(self) -> None:
        ensure_config(self.cfg_path, DEFAULTS)
        self.fill(50)
        with mock.patch.object(core, "MAX_EXPORT_BYTES", 1000):
            for fmt in ("csv", "aw-json"):
                status, out = self.request("GET", f"/api/export?range=all&format={fmt}")
                self.assertEqual(status, 400)
                self.assertIn("Choose a shorter time", out["error"])
        self.assertEqual(self.download("format=csv")[0], 200)

    def test_one_export_at_a_time(self) -> None:
        ensure_config(self.cfg_path, DEFAULTS)
        with mock.patch.object(self.dash, "EXPORT_WAIT_SEC", 0.01), self.server.export_lock:
            self.assertEqual(self.request("GET", "/api/export")[0], 503)
        self.assertEqual(self.download("format=csv")[0], 200)

    def test_slow_reads_end_with_their_connection(self) -> None:
        ensure_config(self.cfg_path, DEFAULTS)
        self.fill(1000)
        for path in ("/api/overview?range=month", "/api/insights", "/api/coach", "/api/apps"):
            with self.subTest(path), mock.patch.object(self.dash, "CONNECTION_SEC", 0.3), mock.patch.object(
                self.dash, "ActivityStore", side_effect=lambda: self.slow_store()
            ):
                conn = self.open_connections(1)[0]
                began = time.monotonic()
                conn.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
                with contextlib.suppress(ConnectionResetError):
                    while conn.recv(65536):
                        pass
                self.wait_until(lambda: not self.server._open)
                self.assertLess(time.monotonic() - began, 3)
        self.assertEqual(self.request("GET", "/api/overview")[0], 200)

    def slow_store(self):
        """A history whose first question never ends by itself."""
        store = ActivityStore(self.db_path)
        real = store.conn

        class Endless:
            def __getattr__(self, name):
                return getattr(real, name)

            def execute(self, *args):
                real.execute("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT COUNT(*) FROM n").fetchone()

        store._conn = Endless()
        return store

    def test_few_requests_work_on_the_history_at_once(self) -> None:
        ensure_config(self.cfg_path, DEFAULTS)
        for _ in range(self.dash.MAX_WORKING):
            self.assertTrue(self.server.turns.acquire(blocking=False))
        with mock.patch.object(self.dash, "TURN_WAIT_SEC", 0.01):
            for ask in (("GET", "/api/insights"), ("GET", "/api/overview"), ("POST", "/api/ml/teach", {"app": "x", "label": "work"})):
                status, out = self.request(*ask)
                self.assertEqual((status, out["error"]), (503, "FocusGuard is busy. Try again in a moment."))
            self.assertEqual(self.request("POST", "/api/heartbeat", {})[0], 200)
        for _ in range(self.dash.MAX_WORKING):
            self.server.turns.release()
        with concurrent.futures.ThreadPoolExecutor(10) as pool:
            asked = list(pool.map(lambda p: self.request("GET", p)[0], ["/api/overview", "/api/insights", "/api/coach", "/api/apps"] * 3))
        self.assertEqual(asked, [200] * 12)

    def test_an_error_halfway_is_not_written_into_the_answer(self) -> None:
        ensure_config(self.cfg_path, DEFAULTS)
        self.fill(5000)
        with mock.patch.object(self.server, "touch", side_effect=[None, None, OSError(5, "disk")]):
            out = self.raw(b"GET /api/export?range=all HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        self.assertEqual(out.count(b"HTTP/1.1 "), 1)
        self.assertLess(len(out), 200_000)

    def test_many_titles_keep_the_totals_right(self) -> None:
        now = _dt.datetime.now().timestamp()
        with ActivityStore(self.db_path) as store:
            for i in range(30):
                store.record_span(now - 100 - i * 10, now - 91 - i * 10 + i / 100, "app", "page " + "abcdefghijklmnopqrstuvwxyzABCDEF"[i] * 5, "Uncategorized", "neutral", False)
            whole = self.dash._query_apps(store, None, {}, 0, now)[0]
            with mock.patch.object(self.dash, "MAX_PAGES", 10):
                some = self.dash._query_apps(store, None, {}, 0, now)[0]
        self.assertEqual((some["seconds"], some["unsortedSec"]), (whole["seconds"], whole["unsortedSec"]))
        self.assertEqual(some["pages"], whole["pages"][:10])

    def test_a_download_nobody_reads_ends(self) -> None:
        ensure_config(self.cfg_path, DEFAULTS)
        self.fill(60000)
        with mock.patch.object(self.dash, "EXPORT_SEC", 1.5):
            conn = self.open_connections(1)[0]
            conn.sendall(b"GET /api/export?range=all HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            self.wait_until(lambda: self.server.export_lock.locked())
            self.wait_until(lambda: not self.server._open)
        self.assertFalse(self.server.export_lock.locked())

    def test_a_server_of_someone_else_is_not_opened(self) -> None:
        with mock.patch.object(self.server, "verify_request", return_value=True), mock.patch.object(
            self.dash, "_socket_owner", return_value=os.getuid() + 1
        ):
            self.assertFalse(self.dash._health_check(self.server.port))

    def test_a_proxy_is_not_asked_for_the_local_server(self) -> None:
        with mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:1", "no_proxy": ""}):
            self.assertTrue(self.dash._health_check(self.server.port))

    def test_other_sites_cannot_show_the_pages(self) -> None:
        head = self.raw(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n").split(b"\r\n\r\n")[0]
        self.assertIn(b"frame-ancestors 'none'", head)
        self.assertIn(b"Cross-Origin-Resource-Policy: same-origin", head)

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
