#!/usr/bin/env python3
"""Write an invented FocusGuard config and history, for screenshots and trying things out.

    python3 tools/make_demo_data.py FOLDER [--now 2026-12-10T16:40] [--seed 7]

FOLDER gets config.json, activity.db, and applications/*.desktop (the plain names
the invented apps are shown under). A folder that already holds one of these is
left alone. Only the standard library is needed, and nothing outside FOLDER is
written or read, apart from this plugin's own files.

Everything in it is made up: a student who also writes a small map app. There
are four weeks of ordinary days and a "today" that stops at --now, in the middle
of a focus session. TODAY below is written out by hand, because the pictures show
it; the days before it are drawn from BLOCKS with a seeded random generator, so
the same --now and --seed always give the same days.

What each window counts as is not made up: FocusGuard's own classifier decides
it, taught with the labels in WINDOWS. The script stops if a window that should
be sorted does not come out as written here, so a change to the classifier
cannot quietly spoil the pictures.

Times are local. Set TZ to get the same clock times everywhere.
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "bin"))

from focusguard_coach import Coach  # noqa: E402
from focusguard_core import ActivityStore, Classifier  # noqa: E402
from focusguard_ml import PersonalClassifier  # noqa: E402

DEFAULT_NOW = "2026-12-10T16:40"
DAYS_BEFORE = 27
SESSION_MINUTES, BREAK_MINUTES = 50, 10

# Window class -> the name it is shown under. The classes are real ones, so that
# FocusGuard's rules for editors, browsers, and so on apply; the names are plain.
APPS = {
    "code": "Code Editor", "foot": "Terminal", "chromium": "Browser", "libreoffice-writer": "Writer",
    "evince": "Document Viewer", "mpv": "Video Player", "signal": "Chat", "thunderbird": "Mail",
    "lantern-keep": "Lantern Keep",
}
GAME = "lantern-keep"  # Labelled as a whole app, as a user would.

# (app, title, what it counts as, whether the user labelled it). None: nobody knows yet.
WINDOWS = {
    "editor": ("code", "route_planner.py - trail-map", "coding", False),
    "tiles": ("code", "tile_cache.py - trail-map", "coding", False),
    "tests": ("code", "test_routes.py - trail-map", "coding", False),
    "shell": ("foot", "~/projects/trail-map", "coding", False),
    "docs": ("chromium", "Shortest paths, library documentation", "coding", True),
    "lecture": ("chromium", "Graph algorithms, lecture 9", "studying", False),
    "exercises": ("chromium", "Linear algebra, exercise sheet 6", "studying", False),
    "chapter": ("evince", "Networks, chapter 4.pdf", "studying", False),
    "report": ("libreoffice-writer", "Field report, draft 2.odt", "writing", True),
    "outline": ("libreoffice-writer", "Field report, outline.odt", "writing", True),
    "board": ("chromium", "Project board, sprint 12", "working", True),
    "timesheet": ("chromium", "Timesheet, week 50", "working", True),
    "video": ("chromium", "Building a cabin by a lake, part 3", "watching", True),
    "series": ("mpv", "Harbour Lights, episode 5", "watching", False),
    "news": ("chromium", "Local news and weather", "browsing", True),
    "forum": ("chromium", "Show us your desk setup, forum", "browsing", True),
    "bikes": ("chromium", "Best gravel routes for winter", "browsing", True),
    "game": (GAME, "Lantern Keep", "playing", False),
    "chat": ("signal", "Study group", "messaging", False),
    "mail": ("thunderbird", "Inbox", "messaging", False),
    "prayer": ("chromium", "Prayer times today", "worship", True),
    "bank": ("chromium", "Pay the electricity bill", "errands", True),
    "groceries": ("chromium", "Groceries, shopping list", "errands", True),
    "question": ("chromium", "Paper lanterns, a short guide", None, False),
}

# Kinds of block: the windows someone goes back and forth between, with how often.
BLOCKS = {
    "code": {"editor": 6, "tests": 3, "tiles": 3, "shell": 3, "docs": 2},
    "study": {"lecture": 4, "exercises": 4, "chapter": 3},
    "write": {"report": 5, "outline": 1, "chapter": 1},
    "admin": {"board": 3, "timesheet": 1, "mail": 1},
    "watch": {"video": 2, "series": 3},
    "browse": {"news": 3, "forum": 3, "bikes": 2},
    "game": {"game": 1}, "talk": {"chat": 3, "mail": 2}, "errand": {"bank": 1, "groceries": 2}, "prayer": {"prayer": 1},
    "question": {"question": 1},
}
FOCUS = ("code", "study", "write", "admin")

# Today: (start, block). "away" is time without anybody there; "session" and
# "break" are a focus session and its break. The last one runs until --now.
TODAY = (
    ("08:47", "talk"), ("08:54", "browse"), ("09:06", "study"), ("09:58", "talk"),
    ("10:04", "session"), ("10:54", "break"), ("11:04", "code"), ("11:43", "browse"), ("11:52", "code"),
    ("12:16", "away"), ("12:58", "watch"), ("13:17", "prayer"), ("13:24", "write"), ("14:19", "errand"),
    ("14:28", "write"), ("14:43", "game"), ("15:07", "admin"), ("15:22", "question"), ("15:31", "browse"),
    ("15:39", "talk"), ("15:44", "study"), ("16:07", "away"), ("16:12", "session"),
)


def dashboard_module():
    """bin/focusguard-dashboard.py, whose name cannot be imported the usual way."""
    spec = importlib.util.spec_from_file_location("focusguard_dashboard", ROOT / "bin" / "focusguard-dashboard.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def make_config() -> dict:
    config = json.loads((ROOT / "default-config.json").read_text(encoding="utf-8"))
    config["studyKeywords"] = ["lecture", "exercise sheet"]
    config["coach"].update(focusMinutes=SESSION_MINUTES, breakMinutes=BREAK_MINUTES)
    common = {"enabled": True, "usePlayBank": False, "schedule": None}
    config["limits"] = [
        {**common, "id": "gaming", "name": "Gaming limit", "matchType": "category", "pattern": "^Chill > Gaming$",
         "mode": "timer", "dailyMinutes": 45, "usePlayBank": True, "action": "close"},
        {**common, "id": "watching", "name": "Watching limit", "matchType": "group", "pattern": "watching",
         "mode": "remind", "dailyMinutes": 40, "action": "notify"},
        {**common, "id": "browsing", "name": "Browsing limit", "matchType": "group", "pattern": "browsing",
         "mode": "remind", "dailyMinutes": 45, "action": "notify"},
        {**common, "id": "mornings", "name": "No games in the morning", "matchType": "category",
         "pattern": "^Chill > Gaming$", "mode": "block", "dailyMinutes": 0, "action": "close",
         "schedule": {"days": [1, 2, 3, 4, 5], "start": "08:00", "end": "13:00"}},
    ]
    dashboard_module()._set_app_label(config, GAME, "playing", True)
    return config


class Diary:
    """Writes blocks of window time, and remembers the focus sessions among them."""

    def __init__(self, store: ActivityStore, config: dict, model: PersonalClassifier, rng: random.Random) -> None:
        self.store, self.rng = store, rng
        classifier = Classifier(config["categories"], config["studyKeywords"])
        self.decided = {key: classifier.decide(app, title, ml_model=model, ml_config=config["ml"])
                        for key, (app, title, _, _) in WINDOWS.items()}
        wrong = [
            f"{WINDOWS[key][1]!r} should be {WINDOWS[key][2]}, but is {d['activity']} ({d['source']}, unsure: {d['unsure'] or d['activityUnsure']})"
            for key, d in self.decided.items() if d["activity"] != WINDOWS[key][2] or d["activityUnsure"]
        ]
        if wrong:
            raise SystemExit("These windows do not come out as written:\n  " + "\n  ".join(wrong))

    def span(self, start: float, end: float, key: str) -> None:
        app, title, _, _ = WINDOWS[key]
        d = self.decided[key]
        self.store.record_span(start, end, app, title, d["category"], d["group"], False, None, d["activity"])

    def away(self, start: float, end: float) -> None:
        self.store.record_span(start, end, "", "", "Uncategorized", "neutral", True)

    def block(self, start: float, end: float, kind: str, last: str = "") -> None:
        """Fill the time with the block's windows. `last` is the one it has to end on."""
        choices, at, before = BLOCKS[kind], start, ""
        while at < end:
            keys = [k for k in choices if k != before] or list(choices)
            key = self.rng.choices(keys, [choices[k] for k in keys])[0]
            until = min(end, at + self.rng.uniform(100, 760))
            if end - until < 90:
                until = end
            if until == end and last:
                key = last
            self.span(at, until, key)
            at, before = until, key

    def session(self, start: float, end: float, finished: bool, rested: bool = True, drift: float = 0.0) -> None:
        self.store.conn.execute(
            "INSERT INTO coach_sessions (start_ts, end_ts, goal_sec, focus_sec, drift_sec, finished, break_taken) VALUES (?,?,?,?,?,?,?)",
            (start, end, SESSION_MINUTES * 60, end - start - drift, drift, int(finished), int(rested) if finished else None),
        )
        if finished:
            self.prompt(end, "break", "followed" if rested else "ignored")

    def prompt(self, ts: float, kind: str, outcome: str) -> None:
        self.store.conn.execute("INSERT INTO coach_prompts (ts, kind, outcome) VALUES (?, ?, ?)", (ts, kind, outcome))


def write_past_day(diary: Diary, day: dt.date) -> None:
    """One ordinary day: work and study with chill between, quieter at the weekend."""
    rng = diary.rng
    weekend = day.weekday() >= 5
    at = dt.datetime.combine(day, dt.time(10 if weekend else 8, rng.randint(5, 55))).timestamp()
    stop = dt.datetime.combine(day, dt.time(22, rng.randint(0, 50))).timestamp()
    lunch = dt.datetime.combine(day, dt.time(12, rng.randint(10, 50))).timestamp()
    dinner = dt.datetime.combine(day, dt.time(18, rng.randint(0, 40))).timestamp()
    want_focus = rng.uniform(0.6, 2.4) if weekend else rng.uniform(2.9, 6.3)  # hours
    want_chill = rng.uniform(1.8, 3.6) if weekend else rng.uniform(0.7, 2.6)
    focus = chill = stretch = 0.0  # stretch: focus since the last pause
    had = {lunch: False, dinner: False}

    def put(kind: str, minutes: float) -> None:
        nonlocal at
        diary.block(at, at + minutes * 60, kind)
        at += minutes * 60

    put("talk", rng.uniform(4, 10))
    while at < stop:
        meal = next((m for m, done in had.items() if at >= m and not done), None)
        if meal is not None:
            had[meal] = True
            pause = rng.uniform(35, 60) * 60 if meal == lunch else rng.uniform(60, 110) * 60
            diary.away(at, at + pause)
            at += pause
            if rng.random() < 0.7:
                put("prayer", rng.uniform(4, 8))
            continue
        evening = dt.datetime.fromtimestamp(at).hour >= 19
        if stretch > 80 * 60:
            stretch = 0.0
            pause = rng.uniform(6, 16) * 60
            diary.away(at, at + pause)
            at += pause
        elif focus < want_focus * 3600 and rng.random() < (0.45 if evening or weekend else 0.72):
            kind = rng.choices(FOCUS, (5, 4, 3, 1.2))[0]
            if kind != "admin" and rng.random() < 0.42:
                finished = rng.random() < 0.72
                length = SESSION_MINUTES if finished else rng.uniform(14, 38)
                start = at
                drift = 0.0
                if rng.random() < 0.3:
                    put(kind, length * 0.6)
                    drift = rng.uniform(3, 7)
                    put("browse", drift)
                    diary.prompt(at - drift * 60 + 120, "drift", "followed" if drift < 5.5 else "ignored")
                    put(kind, length * 0.4)
                else:
                    put(kind, length)
                rested = rng.random() < 0.75
                diary.session(start, at, finished, rested, drift * 60)
                if finished and rested:
                    diary.away(at, at + BREAK_MINUTES * 60)
                    at += BREAK_MINUTES * 60
            else:
                length = rng.uniform(18, 26) if kind == "admin" else rng.uniform(22, 65)
                put(kind, length)
            focus += length * 60
            stretch += length * 60
        elif chill < want_chill * 3600:
            kind = rng.choices(("watch", "browse", "game"), (4, 4, 3 if evening or weekend else 0.6))[0]
            length = rng.uniform(8, 20) if kind == "browse" else rng.uniform(16, 42)
            put(kind, length)
            chill += length * 60
            if rng.random() < 0.3:
                diary.prompt(at, "nudge", "followed" if rng.random() < 0.6 else "ignored")
        else:
            pause = rng.uniform(20, 70) * 60
            diary.away(at, at + pause)
            at += pause
            if focus >= want_focus * 3600 and rng.random() < 0.2:
                break
        if rng.random() < 0.3:
            put(rng.choice(("talk", "talk", "errand")), rng.uniform(3, 9))
        if rng.random() < 0.12:
            diary.prompt(at, "stand", "followed" if rng.random() < 0.65 else "ignored")


def write_today(diary: Diary, config: dict, now: dt.datetime) -> None:
    starts = [dt.datetime.combine(now.date(), dt.time.fromisoformat(t)).timestamp() for t, _ in TODAY]
    if starts[-1] >= now.timestamp():
        raise SystemExit(f"--now has to be after {TODAY[-1][0]}.")
    for (_, kind), start, end in zip(TODAY, starts, [*starts[1:], now.timestamp()]):
        running = end == now.timestamp()
        if kind in ("away", "break"):
            diary.away(start, end)
        elif kind == "session":
            diary.block(start, end, "code", last="editor")
            if running:
                go_on(diary.store, config, start, end)
            else:
                diary.session(start, end, finished=True)
        else:
            diary.block(start, end, kind)


def go_on(store: ActivityStore, config: dict, start: float, now: float) -> None:
    """Leave a focus session running, the way the daemon does when it is stopped."""
    coach = Coach(store.conn, config["coach"], start)
    coach.observe(start, "work", False)
    coach.start(start)
    coach.observe(now, "work", False)
    coach.save(now)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--now", type=dt.datetime.fromisoformat, default=DEFAULT_NOW, help=f"when today stops (default: {DEFAULT_NOW})")
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()

    folder: Path = args.folder
    for name in ("config.json", "activity.db", "applications"):
        if (folder / name).exists():
            parser.error(f"{folder / name} is already there. Give an empty folder.")
    (folder / "applications").mkdir(parents=True)
    for app, name in APPS.items():
        kind = "Game;" if app == GAME else "Utility;"
        (folder / "applications" / f"{app}.desktop").write_text(
            f"[Desktop Entry]\nType=Application\nName={name}\nExec=true\nStartupWMClass={app}\nCategories={kind}\n", encoding="utf-8")

    config = make_config()
    (folder / "config.json").write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    store = ActivityStore(folder / "activity.db")
    model = PersonalClassifier(store.conn)
    model.learn_app(GAME, "playing")
    first_day = args.now.date() - dt.timedelta(days=DAYS_BEFORE)
    labelled = [w for w in WINDOWS.values() if w[3]]
    for n, (app, title, activity, _) in enumerate(labelled):
        when = dt.datetime.combine(first_day + dt.timedelta(days=n), dt.time(20, 15))
        model.train_example(app, title, activity, when.hour, when.weekday(), ts=when.timestamp())

    diary = Diary(store, config, model, random.Random(args.seed))
    for n in range(DAYS_BEFORE):
        write_past_day(diary, first_day + dt.timedelta(days=n))
    write_today(diary, config, args.now)
    # As the daemon leaves it, so it does not go over this history again.
    store.conn.execute("PRAGMA user_version = 5")
    store.conn.commit()

    day_start = dt.datetime.combine(args.now.date(), dt.time.min).timestamp()
    today = store.query_summary(day_start, args.now.timestamp())
    store.close()
    print(json.dumps({"now": args.now.isoformat(), **today}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
