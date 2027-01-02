"""Core library for FocusGuard (io.github.abdulrahmanhr.focusguard).

Pure Python 3 standard library implementation providing:
- Configuration loading/saving with automatic default bootstrap
- SQLite (WAL) activity span storage, merging, querying, and exports
- Regex-based ActivityWatch-style window classifier
- Chill Bank calculation (ratio and fixed modes)
- Schedule evaluation (including overnight windows)
- Limit evaluation with exact next-wakeup computation for zero-polling sleep
"""

from __future__ import annotations

import contextlib
import csv
import datetime as _dt
import fcntl
import json
import math
import os
import re
import secrets
import socket
import sqlite3
import stat
import tempfile
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple, Union


CONFIG_DIR = Path.home() / ".config" / "focusguard"
CONFIG_PATH = CONFIG_DIR / "config.json"
DATA_DIR = Path.home() / ".local" / "share" / "focusguard"
DB_PATH = DATA_DIR / "activity.db"
EXPORTS_DIR = DATA_DIR / "exports"
MAX_TITLE = 1000  # Characters. A page can make its title as long as it likes.
MAX_EXPORT_BYTES = 512 * 1024 * 1024  # Many years of history.
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "default-config.json"

VALID_GROUPS = ("work", "play", "neutral")
from focusguard_coach import KINDS as COACH_KINDS, SCHEMA as COACH_SCHEMA  # noqa: E402

from focusguard_labels import (  # noqa: E402
    ACTIVITIES, ACTIVITY_ALIASES, ACTIVITY_LABELS, DEFAULT_ACTIVITY, MAX_PER_GROUP, RESERVED_NAMES, clean_name, labels, name_key,
    use_labels,
)

# From 1.6.0 there were four activities. "chilling" was split up, and
# "working" also covered what is now coding and writing.
LEGACY_ACTIVITIES = {"chilling": ("watching", "browsing")}
FORMER_WORKING = ("coding", "writing", "working")
GROUP_ALIASES = {
    "focus": "work", "productivity": "work", "chill": "play", "leisure": "play", **ACTIVITIES,
    **{alias: ACTIVITIES[name] for alias, name in ACTIVITY_ALIASES.items()},
    **{old: ACTIVITIES[new[0]] for old, new in LEGACY_ACTIVITIES.items()},
}
CONFIG_SCHEMA = 2

# Category prefixes used before 1.6.0, and what they are called now.
LEGACY_CATEGORY_PREFIXES = (("Productivity > ", "Focus > "), ("Play > ", "Chill > "), ("Leisure > ", "Chill > "))
VALID_ENFORCEMENT_MODES = ("enforce", "remind")
BAR_ICONS = ("peak", "badge")  # FocusGuard's own icon, as assets/<name>.svg.
VALID_RULE_MODES = ("remind", "timer", "block")
VALID_MATCH_TYPES = ("app", "title", "category", "group")
VALID_ACTIONS = ("notify", "close")
PRIVATE_WINDOW_TITLE = "Private Window"

_PRIVATE_WINDOW_RE = re.compile(
    r"(?i)(\(incognito\)|(?:[-—–]\s*)incognito\b|\bprivate browsing\b|\binprivate\b|\bprivate window\b|\btor browser\b"
    r"|\bbrave \(private\b)"
)


_PRIVATE_CAPABLE_APP_RE = re.compile(r"(?i)brave|chrom|edge|vivaldi|opera|firefox|librewolf|zen|mullvad|^browser$")
_NEW_PRIVATE_TAB_RE = re.compile(r"(?i)^new (?:private|incognito|inprivate) (?:tab|window)"
    r"(?:\s+[-—–]\s+(?:brave|google chrome|chromium|vivaldi|opera|microsoft\W*edge|mozilla firefox|mullvad browser)[^-—–]*)?\s*$"
)


def opens_private_window(app: str, title: str) -> bool:
    """Return True for a new-tab title that only a private browser window shows."""
    return bool(_PRIVATE_CAPABLE_APP_RE.search(app or "") and _NEW_PRIVATE_TAB_RE.search(title or ""))


def is_private_window(app: str, title: str) -> bool:
    """Return True if the window appears to be a private/incognito browser window."""
    return bool(
        opens_private_window(app, title)
        or _PRIVATE_WINDOW_RE.search(title or "")
        or _PRIVATE_WINDOW_RE.search(app or "")
    )


def redact_title_if_private(
    app: str,
    title: str,
    config: Optional[Dict[str, Any]],
) -> Tuple[str, bool]:
    """Redact title to PRIVATE_WINDOW_TITLE when private-window redaction is enabled, and keep others to MAX_TITLE."""
    priv = (config or {}).get("privacy")
    redact_enabled = True if not isinstance(priv, dict) else bool(priv.get("redactPrivateWindows", True))
    if redact_enabled and is_private_window(app, title):
        return PRIVATE_WINDOW_TITLE, True
    return title[:MAX_TITLE], False


def normalize_group(group: Optional[str]) -> Optional[str]:
    """Normalize a group name or alias (e.g. 'productivity' -> 'work')."""
    if group is None:
        return None
    norm = str(group).strip().lower()
    norm = GROUP_ALIASES.get(norm) or labels().group.get(norm, norm)
    return norm if norm in VALID_GROUPS else None


def normalize_activity(name: Any) -> Optional[str]:
    """Return a known activity id, removed or not, or None (also for plain groups and names no longer used)."""
    norm = str(name or "").strip().lower()
    norm = ACTIVITY_ALIASES.get(norm, norm)
    return norm if norm in labels().group else None


def settled_activity(name: Any, group: str) -> Optional[str]:
    """The visible activity stored time counts toward, for any name ever stored with that group."""
    now = labels()
    act = normalize_activity(name) or LEGACY_ACTIVITIES.get(str(name or ""), (None,))[0]
    return now.resolve(act) if act is not None and now.group.get(act) == group else now.default(group)


def shown_activity(name: Any, group: str) -> Optional[str]:
    """The visible activity to show for a stored or guessed one; None stays None."""
    return settled_activity(name, group) if name else None


def read_label(text: Any) -> Optional[str]:
    """What the user means by a word: a label by its id, alias, or name, or else a group.

    A removed label means whatever its time counts as now.
    """
    now, act = labels(), normalize_activity(text)
    if act not in now.visible:
        act = now.named(text) or now.resolve(act)
    return act or normalize_group(text)


def local_day_bounds(now_ts: Optional[float] = None) -> Tuple[float, float]:
    """Return (start_ts, end_ts) for the local calendar day containing now_ts."""
    dt = _dt.datetime.fromtimestamp(now_ts if now_ts is not None else _dt.datetime.now().timestamp())
    start = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + _dt.timedelta(days=1)
    return start.timestamp(), end.timestamp()


def range_bounds(range_name: str, now_ts: Optional[float] = None) -> Tuple[float, float]:
    """Return (start_ts, end_ts) for 'today', 'week' (last 7 days), or 'all'."""
    now = now_ts if now_ts is not None else _dt.datetime.now().timestamp()
    day_start, day_end = local_day_bounds(now)
    if range_name == "today":
        return day_start, max(now, day_start)
    if range_name in ("week", "7d"):
        dt_start = _dt.datetime.fromtimestamp(day_start) - _dt.timedelta(days=6)
        return dt_start.timestamp(), max(now, day_start)
    if range_name == "all":
        return 0.0, max(now, day_end)
    raise ValueError(f"Unsupported range: {range_name}")


def load_default_config(default_config_path: Optional[Path] = None) -> Dict[str, Any]:
    path = Path(default_config_path) if default_config_path else DEFAULT_CONFIG_PATH
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def rename_legacy_categories(config: Dict[str, Any]) -> bool:
    """Rename pre-1.6.0 category names, and the rules that match them, in place."""
    categories = config.get("categories")
    limits = config.get("limits")
    changed = False
    for entry in categories if isinstance(categories, list) else []:
        name = entry.get("name") if isinstance(entry, dict) else None
        for old, new in LEGACY_CATEGORY_PREFIXES:
            if isinstance(name, str) and name.startswith(old):
                entry["name"] = new + name[len(old):]
                changed = True
    # Rules follow the rename once. Afterwards the old words can only mean a
    # category the user named that way, so rules are left alone.
    migrating = changed
    if not migrating and "categories" in config:
        return False
    for rule in limits if isinstance(limits, list) else []:
        if not isinstance(rule, dict) or rule.get("matchType", "category") != "category":
            continue
        pattern = rule.get("pattern")
        if not isinstance(pattern, str):
            continue
        renamed = pattern
        for old, new in LEGACY_CATEGORY_PREFIXES:
            if renamed.startswith("^" + old):
                renamed = "^" + new + renamed[len(old) + 1:]
            if migrating:
                # Keep the old word too: it may name a category that was not renamed.
                word, new_word = old.split(" ")[0], new.split(" ")[0]
                renamed = re.sub(
                    r"(?:(?<!\w)|(?<=\\b)|(?<=\\A))" + word + r"(?!\w)",
                    lambda _m, text=f"(?:{new_word}|{word})": text,
                    renamed,
                    flags=re.IGNORECASE,
                )
        if renamed != pattern:
            rule["pattern"] = renamed
            changed = True
    return changed


def activity_in_name(category: Any, choices: Iterable[str]) -> Optional[str]:
    """The first activity, among choices, that a category's own name speaks of."""
    allowed, name = set(choices), str(category or "").split(">")[-1]
    return next((a for a, words in _CATEGORY_ACTIVITY if a in allowed and words.search(name)), None)


def update_legacy_activities(config: Dict[str, Any]) -> bool:
    """Bring a config from when there were four activities up to date, in place.

    Done once per config, because "working" is still a name but means less now.
    """
    try:
        if not config or int(config.get("schemaVersion") or 1) >= CONFIG_SCHEMA:
            return False
    except (TypeError, ValueError):
        pass
    categories, limits = config.get("categories"), config.get("limits")
    successors = {"working": FORMER_WORKING, **LEGACY_ACTIVITIES}
    for entry in categories if isinstance(categories, list) else []:
        old = str(entry.get("activity") or "").strip().lower() if isinstance(entry, dict) else ""
        if old in successors:
            # The category's name may say which one; without the field, the window does.
            named = activity_in_name(entry.get("name"), successors[old])
            if named is None:
                del entry["activity"]
            else:
                entry["activity"] = named
    for rule in limits if isinstance(limits, list) else []:
        if not isinstance(rule, dict) or rule.get("matchType") != "group" or not isinstance(rule.get("pattern"), str):
            continue
        for old, new in successors.items():
            rule["pattern"] = re.sub(
                rf"(?:(?<!\w)|(?<=\\b)|(?<=\\A)){old}(?!\w)", lambda _m, names=new: f"(?:{'|'.join(names)})", rule["pattern"], flags=re.IGNORECASE
            )
    config["schemaVersion"] = CONFIG_SCHEMA
    return True


PRESENCE_DEFAULTS = {"detectWatching": True, "maxWatchMinutes": 120}  # 0 minutes: no maximum


def clean_presence(raw: Any) -> Dict[str, Any]:
    """Return presence settings with anything missing or out of range corrected."""
    out = dict(PRESENCE_DEFAULTS)
    if isinstance(raw, dict):
        if isinstance(raw.get("detectWatching"), bool):
            out["detectWatching"] = raw["detectWatching"]
        minutes = raw.get("maxWatchMinutes")
        if isinstance(minutes, (int, float)) and not isinstance(minutes, bool) and minutes == minutes:
            out["maxWatchMinutes"] = math.ceil(max(0, min(1440, minutes)))  # part of a minute must not become 0
    return out


def clean_afk_timeout(raw: Any) -> int:
    """Seconds without input before looking whether the user left; 180 if it is not a number."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw != raw or raw <= 0:
        return 180
    return int(max(10, min(3600, raw)))


DEFAULT_WARNINGS_MINUTES = (5, 1)
DEFAULT_LIMIT_REPEAT_MINUTES = 10  # 0: once a day


def clean_warnings(raw: Any) -> List[float]:
    """Minutes before a limit runs out at which it warns, longest first.

    Not done in ensure_config(), so what the user wrote in the file stays there.
    """
    if not isinstance(raw, (list, tuple)):
        return list(DEFAULT_WARNINGS_MINUTES)
    numbers = [m for m in raw if isinstance(m, (int, float)) and not isinstance(m, bool) and m <= 1440]
    good = sorted({float(m) for m in numbers if m > 0}, reverse=True)
    return good if good or len(numbers) == len(raw) else list(DEFAULT_WARNINGS_MINUTES)


def clean_limit_repeat(raw: Any) -> int:
    """Minutes until a used-up limit that only reminds does so again; 0 is once a day."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not (raw == 0 or 1 <= raw <= 1440):
        return DEFAULT_LIMIT_REPEAT_MINUTES
    return int(raw)


CHECKED_LISTS = ("categories", "limits")


def objects_in(entries: Any) -> List[Dict[str, Any]]:
    """The entries of "limits" or "categories" that are objects; none if it is not even a list.

    Anything else was written by hand and is skipped, but it stays in the config
    and in the file: change the list itself, never save what this returns.
    """
    return [entry for entry in entries if isinstance(entry, dict)] if isinstance(entries, list) else []


def odd_entries(config: Any, key: str) -> str:
    """What objects_in() skips in this list, as text, to tell whether a save would lose or add any."""
    entries = config.get(key, []) if isinstance(config, dict) else []
    return json.dumps([e for e in entries if not isinstance(e, dict)] if isinstance(entries, list) else {"not a list": entries})


def own_list(config: Dict[str, Any], key: str) -> List[Any]:
    """The config's own list, to change. ValueError if the user wrote something else there, which is not ours to replace."""
    entries = config.setdefault(key, [])
    if not isinstance(entries, list):
        raise ValueError(f"'{key}' in config.json is not a list, so nothing was saved. Correct it in the file first.")
    return entries


def _limit_works(rule: Dict[str, Any], bank_on: bool) -> bool:
    """Whether a limit's minutes and schedule can be used. Read as zero minutes, a mistake would close windows."""
    minutes = rule.get("dailyMinutes", 0)
    needs_no_minutes = rule.get("mode") == "block" or minutes is None and bank_on and bool(rule.get("usePlayBank", False))
    try:
        if not needs_no_minutes and (isinstance(minutes, bool) or not 0 <= float(minutes) < math.inf):
            return False
        is_in_schedule(rule.get("schedule"), _dt.datetime.now())
    except (AttributeError, TypeError, ValueError, OverflowError):
        return False
    return isinstance(rule.get("schedule"), (dict, type(None)))


def good_limits(config: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The limits that can be applied, on or off: the config's own objects, without the ones that have a mistake in them."""
    bank = config.get("playBank")
    bank_on = not isinstance(bank, dict) or bool(bank.get("enabled", True))
    return [rule for rule in objects_in(config.get("limits")) if _limit_works(rule, bank_on)]


def skipped_limits(config: Dict[str, Any]) -> List[int]:
    """Where in the config's list the limits are that have a mistake in them, so the Dashboard can say so."""
    good = {id(rule) for rule in good_limits(config)}
    return [i for i, rule in enumerate(config["limits"]) if id(rule) not in good and isinstance(rule, dict)] if isinstance(config.get("limits"), list) else []


def bar_icon(config: Dict[str, Any]) -> str:
    """The icon the user chose. Anything else in the file stays there and means the first one."""
    name = config.get("barIcon")
    return name if name in BAR_ICONS else BAR_ICONS[0]


def category_priority(category: Dict[str, Any]) -> int:
    try:
        return int(category.get("priority") or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def ensure_config(
    config_path: Optional[Path] = None,
    default_config_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Ensure config file exists (copying default-config.json if missing) and return parsed dict.

    One that is there but cannot be read gives the defaults, with limits that
    only remind: they are not the user's, so they must not close anything.
    """
    cfg_path = Path(config_path) if config_path else CONFIG_PATH
    def_path = Path(default_config_path) if default_config_path else DEFAULT_CONFIG_PATH

    if not cfg_path.exists():
        with config_lock(cfg_path):  # Another process may be starting for the first time too.
            if not cfg_path.exists():
                save_config(load_default_config(def_path), cfg_path)

    defaults = load_default_config(def_path)
    try:
        with cfg_path.open("r", encoding="utf-8") as fh:
            user_cfg = json.load(fh)
    except (OSError, ValueError):  # Unreadable: defaults in memory; save_config keeps the file.
        user_cfg = None
    if not isinstance(user_cfg, dict):
        user_cfg, defaults["enforcementMode"] = {}, "remind"

    renamed = rename_legacy_categories(user_cfg)
    if update_legacy_activities(user_cfg) or renamed:
        try:
            with config_lock(cfg_path):
                # Someone may have saved a change since it was read above.
                with cfg_path.open("r", encoding="utf-8") as fh:
                    latest = json.load(fh)
                if isinstance(latest, dict):
                    user_cfg = latest
                    renamed = rename_legacy_categories(user_cfg)
                    if update_legacy_activities(user_cfg) or renamed:
                        save_config(user_cfg, cfg_path)
        except (OSError, ValueError):
            pass  # Read-only config: the new names still apply in memory.

    merged = dict(defaults)
    merged.setdefault("minDwellSeconds", 3)
    merged.update(user_cfg)
    # Kept as written, so that a save puts back what the user has there. Read them with objects_in() or good_limits().
    for key in CHECKED_LISTS:
        merged.setdefault(key, [])
    if isinstance(defaults.get("playBank"), dict):
        pb = dict(defaults["playBank"])
        if isinstance(user_cfg.get("playBank"), dict):
            pb.update(user_cfg["playBank"])
        merged["playBank"] = pb
    if isinstance(defaults.get("ml"), dict):
        ml_cfg = dict(defaults["ml"])
        if isinstance(user_cfg.get("ml"), dict):
            ml_cfg.update(user_cfg["ml"])
        merged["ml"] = ml_cfg
    if isinstance(defaults.get("coach"), dict):
        coach_cfg = dict(defaults["coach"])
        if isinstance(user_cfg.get("coach"), dict):
            coach_cfg.update(user_cfg["coach"])
        merged["coach"] = coach_cfg
    if isinstance(defaults.get("privacy"), dict):
        priv_cfg = dict(defaults["privacy"])
        if isinstance(user_cfg.get("privacy"), dict):
            priv_cfg.update(user_cfg["privacy"])
        merged["privacy"] = priv_cfg
    merged["presence"] = clean_presence(merged.get("presence"))
    merged["afkTimeoutSeconds"] = clean_afk_timeout(merged.get("afkTimeoutSeconds"))
    merged["limitRepeatMinutes"] = clean_limit_repeat(merged.get("limitRepeatMinutes"))
    use_labels(merged)
    return merged


_locks_held = threading.local()


@contextlib.contextmanager
def config_lock(config_path: Optional[Path] = None) -> Iterator[None]:
    """Hold off other FocusGuard processes and threads while a config is loaded, changed, and saved.

    Locks the config directory, so no lock file is left behind. A thread that
    already holds it may take it again.
    """
    cfg_path = Path(config_path) if config_path else CONFIG_PATH
    folder = cfg_path.parent
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    held = _locks_held.__dict__.setdefault("folders", set())
    if folder in held:
        yield
        return
    fd = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        held.add(folder)
        yield
    finally:
        held.discard(folder)
        os.close(fd)


def _keep_broken_config(path: Path) -> None:
    """Give a config that cannot be parsed a second name, so replacing it loses nothing."""
    try:
        raw = path.read_bytes()
        if not raw.strip() or isinstance(json.loads(raw.decode("utf-8")), dict):
            return
    except FileNotFoundError:
        return
    except (OSError, ValueError):
        pass
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    for attempt in range(100):
        aside = path.with_name(f"{path.name}.broken-{stamp}" + (f"-{attempt}" if attempt else ""))
        try:
            # A link, not a rename: the config is never missing in between.
            os.link(path, aside)
            return
        except FileExistsError:
            continue
        except OSError:  # Filesystem without hard links.
            if not aside.exists():
                os.rename(path, aside)
                return
    raise OSError(f"Could not keep a copy of the unreadable {path}")


def save_config(config: Dict[str, Any], config_path: Optional[Path] = None) -> None:
    """Atomically write configuration JSON to disk.

    Follows a symlinked config, keeps the file's mode, and sets aside a file
    that could not be parsed instead of overwriting it.
    """
    cfg_path = Path(config_path) if config_path else CONFIG_PATH
    cfg_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = cfg_path.resolve()
    text = json.dumps(config, indent=2, ensure_ascii=False) + "\n"
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:  # Half an emoji, written by hand: keep it as it was.
        text = json.dumps(config, indent=2) + "\n"
    try:
        mode = stat.S_IMODE(target.stat().st_mode)
    except FileNotFoundError:
        mode = 0o600
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            os.fchmod(fh.fileno(), mode)
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        _keep_broken_config(target)
        os.replace(tmp_name, target)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp_name)
        raise


def _parse_hhmm(value: str) -> int:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid HH:MM time: {value!r}")
    hour = int(parts[0])
    minute = int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Out of range HH:MM time: {value!r}")
    return hour * 60 + minute


def is_in_schedule(schedule: Optional[Dict[str, Any]], dt: _dt.datetime) -> bool:
    """Return True if dt falls within schedule.

    schedule is None (always active) or:
      {"days": [1..7], "start": "HH:MM", "end": "HH:MM"}
    ISO weekday: 1=Monday .. 7=Sunday.
    Supports overnight schedules where start > end (e.g. 22:00 to 06:00).
    """
    if not schedule:
        return True

    days = schedule.get("days")
    if days is None:
        days_set = {1, 2, 3, 4, 5, 6, 7}
    else:
        days_set = {int(d) for d in days}

    start_str = schedule.get("start")
    end_str = schedule.get("end")
    if not start_str or not end_str:
        return dt.isoweekday() in days_set

    try:
        start_min = _parse_hhmm(start_str)
        end_min = _parse_hhmm(end_str)
    except ValueError:
        return False

    cur_min = dt.hour * 60 + dt.minute
    weekday = dt.isoweekday()

    if start_min == end_min:
        return weekday in days_set
    if start_min < end_min:
        return (weekday in days_set) and (start_min <= cur_min < end_min)

    # Overnight window: e.g. 22:00 -> 06:00
    if cur_min >= start_min:
        return weekday in days_set
    if cur_min < end_min:
        prev_weekday = 7 if weekday == 1 else weekday - 1
        return prev_weekday in days_set
    return False


def _compile_regex(pattern: Any, flags: int = 0) -> Optional[re.Pattern[str]]:
    if not pattern or not isinstance(pattern, str):
        return None
    try:
        return re.compile(pattern, flags)
    except (re.error, OverflowError, RecursionError):
        return None


def group_names(group: Optional[str]) -> Tuple[str, ...]:
    """Every name a group goes by: the current one and the ones used before."""
    norm = normalize_group(group) or "neutral"
    return (norm, *(a for a in ("focus", "productivity", "chill", "leisure") if GROUP_ALIASES[a] == norm))


def group_rule_matches(pattern: Any, group: Optional[str], activities: Iterable[str]) -> bool:
    """Whether a "group" rule's pattern means this group, or any of these activity ids."""
    plain = str(pattern).strip().removeprefix("^").removesuffix("$")
    wanted = normalize_activity(plain)
    if wanted is not None:
        return wanted in activities
    if plain.lower() in LEGACY_ACTIVITIES:
        return any(a in LEGACY_ACTIVITIES[plain.lower()] for a in activities)
    named = normalize_group(plain)
    if named is not None:
        return named == normalize_group(group)
    regex = _compile_regex(pattern, re.IGNORECASE)
    if regex is None:
        return False
    # The id of a user's label has parts of its name in it, so it only counts
    # where it is written out: "work|play" must not catch my-homework-1a2b.
    written = str(pattern).replace("\\", "").lower()
    names = (*group_names(group), *(a for a in activities if a in ACTIVITIES or a in written))
    return any(regex.search(name) for name in names)


def rule_matches(
    rule: Dict[str, Any],
    app: str,
    title: str,
    category: str,
    group: Optional[str] = None,
    activity: Optional[str] = None,
) -> bool:
    """Return True if the given limit rule matches the window.

    A "group" rule takes a name (focus, chill, neutral, an activity such as
    playing, or an older name) or a regex over those names. A removed activity
    also counts as the one that took its place.
    """
    pattern = rule.get("pattern") or ""
    if not pattern:
        return False
    if activity in LEGACY_ACTIVITIES:
        activity = LEGACY_ACTIVITIES[activity][0]
    match_type = rule.get("matchType", "category")
    if match_type == "group":
        if normalize_group(group) is None:
            return False
        return group_rule_matches(pattern, group, [a for a in (activity, labels().resolve(activity)) if a])
    if match_type == "app":
        target = app or ""
    elif match_type == "title":
        target = title or ""
    elif match_type == "category":
        target = category or ""
    else:
        return False

    regex = _compile_regex(pattern, re.IGNORECASE)
    if regex is None:
        return False
    return regex.search(target) is not None


def label_users(config: Dict[str, Any], act: str) -> List[str]:
    """The limits and category rules that name this activity, by the names the user sees.

    An app labelled as a whole is no reason to keep a label: like past time, it
    counts as the label that takes this one's place, until this one is back.
    """
    group, users = labels().group.get(act), []
    for rule in objects_in(config.get("limits")):
        if rule.get("matchType") == "group" and isinstance(rule.get("pattern"), str) and rule["pattern"]:
            if group_rule_matches(rule["pattern"], group, (act,)) and not group_rule_matches(rule["pattern"], group, ()):
                users.append(f'the limit "{rule["name"]}"' if rule.get("name") else "a limit without a name")
    for category in objects_in(config.get("categories")):
        if not str(category.get("id") or "").startswith(APP_LABEL_ID):
            if normalize_activity(category.get("activity")) == act:
                users.append(f'the matching rule "{category["name"]}"' if category.get("name") else "a matching rule without a name")
    return users


def edit_labels(config: Dict[str, Any], edit: Dict[str, Any]) -> Optional[str]:
    """Add, rename, remove, or restore one label in a freshly loaded config; return a new one's id.

    edit is {"op", ...} with "item" (label, group) to add, or "key" (the id) and
    "label" to rename or "into" to remove. ValueError says what stands in the way.
    """
    now = use_labels(config)
    entries = list(config["activities"]) if isinstance(config.get("activities"), list) else []
    op, act = edit.get("op"), edit.get("key")
    group_words = {"work": "Focus", "play": "Chill", "neutral": "Not counted"}

    def free_name(raw: Any, own: Optional[str] = None) -> str:
        name = clean_name(raw)
        if name_key(name) in RESERVED_NAMES:
            raise ValueError(f'"{name}" already means something else in FocusGuard. Choose another name.')
        if now.named(name) not in (None, own):
            raise ValueError(f'There is already a label called "{name}". Choose another name.')
        return name

    def check_room(group: str) -> None:
        if len(now.visible_in[group]) >= MAX_PER_GROUP:
            raise ValueError(f"{group_words[group]} already has {MAX_PER_GROUP} labels. Remove one first.")

    if op == "add":
        item = edit.get("item")
        group = item.get("group") if isinstance(item, dict) else None
        if group not in VALID_GROUPS:
            raise ValueError("Choose a group for the label: work, play, or neutral.")
        name = free_name(item.get("label"))
        check_room(group)
        ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
        slug = re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-")
        used = {str(entry.get("id")) for entry in entries if isinstance(entry, dict)}
        act = next(new for new in iter(lambda: f"my-{slug}-{secrets.token_hex(2)}", "") if new not in used)
        config["activities"] = [*entries, {"id": act, "label": name, "group": group}]
        use_labels(config)
        return act

    if op not in ("rename", "remove", "restore"):
        raise ValueError("A label can be added, renamed, removed, or restored.")
    if not isinstance(act, str) or act not in now.group:
        raise ValueError("This label is not there any more, so nothing was changed.")
    group, name = now.group[act], now.name(act)
    old = now.entries.get(act)
    entry: Dict[str, Any] = dict(old or {"id": act})
    if op == "rename":
        wanted = edit.get("label")
        if act in ACTIVITIES and str(wanted or "").strip() in ("", ACTIVITY_LABELS.get(act)):
            if not now.is_removed(act):
                free_name(ACTIVITY_LABELS.get(act), act)
            entry.pop("label", None)
        else:
            entry["label"] = free_name(wanted, act)
    elif op == "remove":
        if now.is_removed(act):
            raise ValueError(f'"{name}" is already removed.')
        if group in DEFAULT_ACTIVITY and len(now.visible_in[group]) == 1:
            raise ValueError(f'"{name}" is the last label in {group_words[group]}, and it needs at least one.')
        users = label_users(config, act)
        if users:
            more = f" and {len(users) - 3} more" if len(users) > 3 else ""
            raise ValueError(f'"{name}" is used by {", ".join(users[:3])}{more}. Change that first, then remove the label.')
        into = edit.get("into")
        if into is None and group in DEFAULT_ACTIVITY:
            raise ValueError(f'Choose the {group_words[group]} label that the time of "{name}" counts as from now on.')
        if into is not None and (into == act or into not in now.visible_in[group]):
            raise ValueError(f'The time of "{name}" can only count as another label in {group_words[group]}.')
        entry.update(removed=True, into=into)
    else:
        if not now.is_removed(act):
            raise ValueError(f'"{name}" is not removed.')
        if name_key(name) in RESERVED_NAMES or now.named(name) is not None:
            raise ValueError(f'There is already a label called "{name}". Rename one of them first.')
        check_room(group)
        entry.pop("removed", None)
        entry.pop("into", None)
    # Written twice by hand, the second one must not take over.
    entries = [e for e in entries if e is old or not (isinstance(e, dict) and e.get("id") == act)]
    at = next((i for i, e in enumerate(entries) if e is old), len(entries))
    # Only what differs from the built-in labels is kept.
    entries[at:at + 1] = [] if act in ACTIVITIES and set(entry) == {"id"} else [entry]
    config["activities"] = entries
    use_labels(config)
    return None


# How much a matching title rule adds to the model's own evidence. A firm rule
# decides alone, but two clear words against it win; an ambiguous one only leans.
TITLE_RULE_STRENGTH = 2.0
AMBIGUOUS_RULE_STRENGTH = 0.6
AI_CATEGORY_SUFFIX = " > AI Learned"
# A category with this in front of its id is one app the user labelled as a whole.
APP_LABEL_ID = "app-label:"


def ai_category_for_group(group: str) -> str:
    """Return canonical AI Learned category name for a normalized group."""
    norm = normalize_group(group) or "neutral"
    if norm == "work":
        return "Focus > AI Learned"
    if norm == "play":
        return "Chill > AI Learned"
    return "Neutral > AI Learned"


_BROWSER_APP_RE = re.compile(
    r"(?i)(firefox|brave|chromium|chrome|zen|vivaldi|librewolf|edge|helium|epiphany|qutebrowser|waterfox|opera)"
)
_AMBIGUOUS_CATEGORIES = frozenset({"Chill > Video", "Chill > Social", "Uncategorized"})


# Words in a category's name that say which activity it is.
_CATEGORY_ACTIVITY = (
    ("studying", re.compile(r"(?i)stud|research|reading|notes|course|school")),
    ("coding", re.compile(r"(?i)\bcod(e|ing)|program|develop|software")),
    ("writing", re.compile(r"(?i)writ|document|thesis")),
    ("working", re.compile(r"(?i)work|office|project|admin|meeting|design")),
    ("playing", re.compile(r"(?i)gam(e|es|ing)\b|\bplay(ing|station)?\b")),
    ("browsing", re.compile(r"(?i)social|news|forum|shop|brows")),
    ("watching", re.compile(r"(?i)video|music|media|player|playlist|sport|series|film|movie|stream")),
    ("messaging", re.compile(r"(?i)communicat|messag|chat|mail")),
    ("worship", re.compile(r"(?i)worship|pray|relig|quran|bible|faith")),
    ("errands", re.compile(r"(?i)errand|bank|bills|personal")),
)
# How much a category adds to the model's own evidence: when it names its
# activity, and when the activity is only read from the category's name.
CATEGORY_ACTIVITY_STRENGTH = 2.0
CATEGORY_NAME_STRENGTH = 1.0
ACTIVITY_SURE = 0.65
# A document open in a code editor is being written, not coded.
_DOCUMENT_FILE_RE = re.compile(r"(?i)[\w)\]]\.(tex|bib|typ|docx?|odt|rtf)\b")


class Classifier:
    """ActivityWatch-style prioritized regex classifier with compiled pattern cache and ML fallback."""

    def __init__(
        self,
        categories: Iterable[Dict[str, Any]],
        study_keywords: Optional[Iterable[str]] = None,
    ) -> None:
        self._study_keywords: List[str] = [
            kw.strip().lower()
            for kw in (study_keywords or [])
            if isinstance(kw, str) and kw.strip()
        ]
        sorted_cats = sorted(objects_in(categories), key=category_priority, reverse=True)
        # Category -> its activity, and whether the category names it itself.
        self._category_activity: Dict[str, Tuple[Optional[str], bool]] = {}
        # Whole apps the user labelled in the Dashboard: app -> (category, group, activity).
        self._app_labels: Dict[str, Tuple[str, str, Optional[str]]] = {}
        self._rules: List[
            Tuple[str, str, Optional[re.Pattern[str]], Optional[re.Pattern[str]], bool, bool]
        ] = []
        for cat in sorted_cats:
            name = str(cat.get("name") or "Uncategorized")
            group = normalize_group(cat.get("group")) or "neutral"
            guess = activity_in_name(name, (a for a, parent in ACTIVITIES.items() if parent == group))
            named = normalize_activity(cat.get("activity"))
            if str(cat.get("id") or "").startswith(APP_LABEL_ID):
                self._app_labels[str(cat["id"]).removeprefix(APP_LABEL_ID)] = (name, group, named)
            self._category_activity[name] = (named or guess, named is not None)
            app_re = _compile_regex(cat.get("appRegex"))
            title_re = _compile_regex(cat.get("titleRegex"))
            match_all = bool(cat.get("matchAll", False))
            ambiguous = bool(cat.get("ambiguous", False))
            if app_re is None and title_re is None:
                continue
            self._rules.append((name, group, app_re, title_re, match_all, ambiguous))

    def decide(
        self,
        app: str,
        title: str,
        override_group: Optional[str] = None,
        ml_model: Any = None,
        ml_config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Decide what a window counts as (see _decide_group) and which activity it is.

        override_group may be a group or an activity. activityUnsure means the
        group may be clear, but not which of its activities this is. Neutral
        time needs no activity, so there it is None instead of a weak guess.
        """
        label = self._app_labels.get((app or "").strip().lower()) if override_group is None else None
        use_model = ml_model is not None and not (isinstance(ml_config, dict) and ml_config.get("enabled") is False)
        if label is not None and title != PRIVATE_WINDOW_TITLE and not (use_model and ml_model.has_user_label(app, title)):
            # The user said what this app is, so neither a word nor a guess changes it.
            category, group, activity = label
            return {
                "category": category, "group": group, "source": "rule", "mlGroup": None, "confidence": 0.0, "because": [],
                "unsure": False, "activity": activity, "activityUnsure": False, "activityGuessed": False,
            }
        out = self._decide_group(app, title, override_group, ml_model, ml_config)
        group = out["group"]
        # activityGuessed: only the model says so, which is too little to close a window.
        out["activity"], out["activityUnsure"], out["activityGuessed"] = None, False, False
        if group not in VALID_GROUPS or out["source"] in ("privacy", "default"):
            return out
        chosen = normalize_activity(override_group)
        if chosen is not None:
            out["activity"] = chosen
            return out
        if out["source"] == "keyword":
            out["activity"] = "studying"
            return out
        hint, named = self._category_activity.get(out["category"], (None, False))
        if hint is not None and labels().group.get(hint) != group:
            hint = None
        if ml_model is None or (isinstance(ml_config, dict) and ml_config.get("enabled") is False):
            out["activity"] = hint or DEFAULT_ACTIVITY.get(group)
            out["activityUnsure"] = hint is None and group in DEFAULT_ACTIVITY
            return out
        # An app with one purpose (an editor, a game) outweighs any title.
        firm = out["source"] == "rule" and not out["unsure"]
        if not named:
            # A mixed category, such as "Notes & Reading", says less than the app itself.
            known = ml_model.app_activity(app or "")
            if hint is not None and known is not None and ACTIVITIES[known] == group:
                hint = known
            if hint == "coding" and _DOCUMENT_FILE_RE.search(title or ""):
                hint = "writing"
        strength = 6.0 if firm else (CATEGORY_ACTIVITY_STRENGTH if named else CATEGORY_NAME_STRENGTH)
        out["activity"], sure = ml_model.activity(app or "", title or "", group, hint, strength)
        out["activityUnsure"] = out["activity"] is not None and sure < ACTIVITY_SURE
        out["activityGuessed"] = out["activity"] is not None and sure < 1.0 and not (firm and out["activity"] == hint)
        return out

    def _decide_group(
        self,
        app: str,
        title: str,
        override_group: Optional[str] = None,
        ml_model: Any = None,
        ml_config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Decide what a window counts as, and say how that was decided.

        source is one of: override, privacy, keyword, taught (the user labelled
        this very window), ml, rule, default. unsure means the model was asked
        and would not commit.
        """
        app_s = app or ""
        title_s = title or ""
        norm_override = normalize_group(override_group)

        def result(category: str, group: str, source: str, **extra: Any) -> Dict[str, Any]:
            out = {"category": category, "group": group, "source": source, "mlGroup": None,
                   "confidence": 0.0, "because": [], "unsure": False}
            out.update(extra)
            return out

        # Redacted private windows never consult rules or the model.
        if title_s == PRIVATE_WINDOW_TITLE:
            if norm_override is not None:
                return result("Private Browsing", norm_override, "override")
            return result("Private Browsing", "neutral", "privacy")

        ml_cfg = ml_config if isinstance(ml_config, dict) else {}
        use_model = ml_model is not None and bool(ml_cfg.get("enabled", True))
        labelled = use_model and ml_model.has_user_label(app_s, title_s)

        title_lower = title_s.lower()
        if not labelled and any(kw in title_lower for kw in self._study_keywords):
            if norm_override is not None:
                return result("Focus > Study & Research", norm_override, "override")
            return result("Focus > Study & Research", "work", "keyword")

        matched: List[Tuple[str, str]] = []
        app_rule: Optional[Tuple[str, str]] = None
        title_rule: Optional[Tuple[str, str]] = None
        ambiguous_rule: Optional[Tuple[str, str]] = None
        first_rule: Optional[Tuple[str, str]] = None
        first_firm: Optional[Tuple[str, str]] = None
        for name, group, app_re, title_re, match_all, ambiguous in self._rules:
            app_ok = bool(app_re.search(app_s)) if app_re is not None else False
            title_ok = bool(title_re.search(title_s)) if title_re is not None else False
            if app_re is not None and title_re is not None and match_all:
                app_ok = title_ok = app_ok and title_ok
            if not (app_ok or title_ok):
                continue
            rule = (name, group)
            matched.append(rule)
            first_rule = first_rule or rule
            if ambiguous:
                ambiguous_rule = ambiguous_rule or rule
                continue
            first_firm = first_firm or rule
            if app_ok:
                app_rule = app_rule or rule
            else:
                title_rule = title_rule or rule

        def games_category() -> Optional[str]:
            """The user's own category for games, when the system says this app is one."""
            if ml_model is not None and ml_model.known_game(app_s):
                for name, (activity, _named) in self._category_activity.items():
                    if activity == "playing":
                        return name
            return None

        if norm_override is not None:
            name = first_rule[0] if first_rule else "Uncategorized"
            if first_rule is None and normalize_activity(override_group) == "playing":
                name = games_category() or name
            return result(name, norm_override, "override")

        if not use_model:
            rule = first_firm or ambiguous_rule
            return result(rule[0], rule[1], "rule") if rule else result("Uncategorized", "neutral", "default")

        # A matching rule's own name is kept when the model agrees with it, so
        # the limits set for that category keep applying.
        hint = title_rule or ambiguous_rule
        strength = (TITLE_RULE_STRENGTH if title_rule else AMBIGUOUS_RULE_STRENGTH) if hint else 0.0
        verdict = ml_model.judge(app_s, title_s, hint[1] if hint else None, strength)
        group, confidence = verdict["group"], float(verdict["confidence"])
        seen = {"mlGroup": group, "confidence": confidence, "because": verdict["because"]}

        def name_for(chosen: str) -> str:
            for rule in matched:
                if rule[1] == chosen:
                    return rule[0]
            return ai_category_for_group(chosen)

        if verdict["taught"]:
            name = name_for(group)
            if name.endswith(AI_CATEGORY_SUFFIX):
                activity, sure = ml_model.activity(app_s, title_s, group)
                if activity == "playing" and games_category():
                    # A label that only says Chill leaves the game to the model.
                    name, seen["remindOnly"] = str(games_category()), sure < 1.0
            return result(name, group, "taught", **seen)
        # An app with one clear purpose (an editor, a game) is that, whatever its title.
        if app_rule is not None:
            return result(app_rule[0], app_rule[1], "rule")
        if group is not None and confidence >= float(ml_cfg.get("confidenceThreshold", 0.72)):
            name = name_for(group)
            if group == "play" and name.endswith(AI_CATEGORY_SUFFIX):
                # No rule of the user's named this window, so its limits may only remind.
                name = games_category() or name
                seen["remindOnly"] = True
            return result(name, group, "ml", **seen)
        if hint is not None:
            return result(hint[0], hint[1], "rule", unsure=True, **seen)
        return result("Uncategorized", "neutral", "default", unsure=bool(title_s), **seen)

    def classify_detailed(
        self,
        app: str,
        title: str,
        override_group: Optional[str] = None,
        ml_model: Any = None,
        hour: Optional[int] = None,
        dow: Optional[int] = None,
        ml_config: Optional[Dict[str, Any]] = None,
    ) -> Tuple[str, str, str, Optional[str], float]:
        """Classify window and return (category, group, source, ml_group, confidence)."""
        d = self.decide(app, title, override_group, ml_model, ml_config)
        return d["category"], d["group"], d["source"], d["mlGroup"], d["confidence"]

    def classify(
        self,
        app: str,
        title: str,
        override_group: Optional[str] = None,
        ml_model: Any = None,
        hour: Optional[int] = None,
        dow: Optional[int] = None,
        ml_config: Optional[Dict[str, Any]] = None,
    ) -> Tuple[str, str]:
        cat, grp, _src, _ml_grp, _conf = self.classify_detailed(
            app,
            title,
            override_group=override_group,
            ml_model=ml_model,
            hour=hour,
            dow=dow,
            ml_config=ml_config,
        )
        return cat, grp


class PlayBank:
    """Computes daily Chill Bank allowance in ratio or fixed mode."""

    @staticmethod
    def compute(work_sec: float, play_sec: float, config: Dict[str, Any]) -> Dict[str, Any]:
        pb = config.get("playBank")
        pb = pb if isinstance(pb, dict) else {}

        def minutes(key: str, default: float) -> float:
            """A number from the file, or the default if something else was written there by hand."""
            try:
                value = float(pb.get(key, default))
            except (TypeError, ValueError, OverflowError):
                return default
            return max(0.0, value) if math.isfinite(value) else default

        enabled = bool(pb.get("enabled", True))
        mode = str(pb.get("mode", "ratio"))
        cap_sec = minutes("dailyMaxPlayMinutes", 120) * 60.0
        work = max(0.0, float(work_sec))
        used = max(0.0, float(play_sec))

        if mode == "fixed":
            earned_sec = minutes("fixedDailyPlayMinutes", 60) * 60.0
            effective_cap = earned_sec
        else:
            base_sec = minutes("dailyBasePlayMinutes", 15) * 60.0
            earn_per_hour_min = minutes("earnMinutesPerWorkHour", 20)
            earned_raw = base_sec + work * (earn_per_hour_min / 60.0)
            earned_sec = min(cap_sec, earned_raw)
            effective_cap = cap_sec

        remaining_sec = max(0.0, earned_sec - used)
        return {
            "enabled": enabled,
            "mode": mode,
            "earned_sec": earned_sec,
            "used_sec": used,
            "remaining_sec": remaining_sec,
            "cap_sec": effective_cap,
        }


class LimitEvaluator:
    """Evaluates all enabled limit rules and computes exact next wakeup delay."""

    _SEVERITY = {"ok": 0, "warn": 1, "exceeded": 2, "blocked": 3}

    @classmethod
    def evaluate(
        cls,
        rules: Iterable[Dict[str, Any]],
        app: str,
        title: str,
        category: str,
        group_name: str,
        now_dt: _dt.datetime,
        rule_used_sec: Union[Dict[str, float], Callable[[Dict[str, Any]], float], float],
        play_bank_remaining_sec: Optional[float],
        enforcement_mode: str = "enforce",
        snoozed_until_map: Optional[Dict[str, float]] = None,
        warnings_minutes: Optional[Iterable[Union[int, float]]] = None,
        play_bank_enabled: bool = True,
        activity: Optional[str] = None,
        may_close: Callable[[Dict[str, Any]], bool] = lambda _rule: True,
    ) -> Dict[str, Any]:
        """Evaluate rules and return structured decision dict.

        A rule that may not close only reminds, and does not hide one that may,
        nor the warning of one that is about to. "matches" has the decision on
        every rule that covers the window; "closes" says it closes the window
        once it is used up, and "draining" that its time is getting less: the
        chill bank fills up while a page that counts as focus is in front.
        """
        now_ts = now_dt.timestamp()
        snoozed_map = snoozed_until_map or {}
        warn_thresholds_sec = sorted(
            {float(m) * 60.0 for m in (warnings_minutes if warnings_minutes is not None else [5, 1]) if float(m) > 0},
            reverse=True,
        )
        max_warn_sec = warn_thresholds_sec[0] if warn_thresholds_sec else 0.0

        best: Optional[Dict[str, Any]] = None
        matches: List[Dict[str, Any]] = []
        min_wakeup: Optional[float] = None

        def _update_wakeup(candidate: Optional[float]) -> None:
            nonlocal min_wakeup
            if candidate is None or candidate <= 0:
                return
            if min_wakeup is None or candidate < min_wakeup:
                min_wakeup = candidate

        def _get_used(rule: Dict[str, Any]) -> float:
            if callable(rule_used_sec):
                return max(0.0, float(rule_used_sec(rule)))
            if isinstance(rule_used_sec, dict):
                return max(0.0, float(rule_used_sec.get(str(rule.get("id", "")), 0.0)))
            return max(0.0, float(rule_used_sec))

        for rule in rules:
            if not rule.get("enabled", False):
                continue
            if not rule_matches(rule, app, title, category, group_name, activity):
                continue
            if not is_in_schedule(rule.get("schedule"), now_dt):
                continue

            rule_id = str(rule.get("id") or "")
            rule_name = str(rule.get("name") or rule_id or "Limit")
            mode = str(rule.get("mode") or "remind")
            action = str(rule.get("action") or "notify")
            snoozed_until = float(snoozed_map.get(rule_id, 0.0))
            is_snoozed = snoozed_until > now_ts
            draining = True
            closes = enforcement_mode == "enforce" and mode in ("timer", "block") and action == "close" and may_close(rule)

            if mode == "block":
                if is_snoozed:
                    wakeup = snoozed_until - now_ts
                    _update_wakeup(wakeup)
                    cand = {
                        "status": "ok",
                        "should_close": False,
                        "should_notify": False,
                        "remaining_sec": wakeup,
                        "next_wakeup_sec": wakeup,
                        "matched_rule": rule,
                        "reason": f"{rule_name} snoozed",
                    }
                else:
                    cand = {
                        "status": "blocked",
                        "should_close": closes,
                        "should_notify": True,
                        "remaining_sec": 0.0,
                        "next_wakeup_sec": None,
                        "matched_rule": rule,
                        "reason": f"{rule_name} is blocked right now",
                    }
            else:
                used = _get_used(rule)
                daily_min = float(rule.get("dailyMinutes", 0) or 0)
                daily_sec = max(0.0, daily_min * 60.0)
                use_pb = bool(rule.get("usePlayBank", False)) and play_bank_enabled and (play_bank_remaining_sec is not None)

                if use_pb and daily_sec > 0:
                    remaining = min(max(0.0, daily_sec - used), max(0.0, float(play_bank_remaining_sec)))
                elif use_pb:
                    remaining = max(0.0, float(play_bank_remaining_sec))
                else:
                    remaining = max(0.0, daily_sec - used)

                if use_pb and normalize_group(group_name) != "play":
                    draining = 0 < daily_sec and daily_sec - used <= float(play_bank_remaining_sec)
                if remaining <= 0.0:
                    if is_snoozed:
                        wakeup = snoozed_until - now_ts
                        _update_wakeup(wakeup)
                        cand = {
                            "status": "ok",
                            "should_close": False,
                            "should_notify": False,
                            "remaining_sec": wakeup,
                            "next_wakeup_sec": wakeup,
                            "matched_rule": rule,
                            "reason": f"{rule_name} snoozed",
                        }
                    else:
                        cand = {
                            "status": "exceeded",
                            "should_close": closes,
                            "should_notify": True,
                            "remaining_sec": 0.0,
                            "next_wakeup_sec": None,
                            "matched_rule": rule,
                            "reason": f"{rule_name} daily limit reached",
                        }
                else:
                    # Compute exact wakeup until next warning threshold or expiry (0)
                    next_threshold = 0.0
                    for thresh in warn_thresholds_sec:
                        if thresh < remaining:
                            next_threshold = thresh
                            break
                    wakeup = remaining - next_threshold
                    _update_wakeup(wakeup)

                    if max_warn_sec > 0 and remaining <= max_warn_sec:
                        cand = {
                            "status": "warn",
                            "should_close": False,
                            "should_notify": True,
                            "remaining_sec": remaining,
                            "next_wakeup_sec": wakeup,
                            "matched_rule": rule,
                            "reason": f"{rule_name}: {int(remaining // 60) + (1 if remaining % 60 > 0 else 0)}m remaining",
                        }
                    else:
                        cand = {
                            "status": "ok",
                            "should_close": False,
                            "should_notify": False,
                            "remaining_sec": remaining,
                            "next_wakeup_sec": wakeup,
                            "matched_rule": rule,
                            "reason": f"{rule_name} within limit",
                        }

            cand.update(closes=closes, draining=draining)
            matches.append(cand)
            if best is None or cls._rank(cand) > cls._rank(best):
                best = cand

        if best is None:
            return {
                "status": "ok",
                "should_close": False,
                "should_notify": False,
                "remaining_sec": None,
                "next_wakeup_sec": None,
                "matched_rule": None,
                "reason": "",
                "closes": False,
                "draining": False,
                "matches": [],
            }

        return {**best, "next_wakeup_sec": min_wakeup, "matches": matches}

    @classmethod
    def _rank(cls, cand: Dict[str, Any]) -> Tuple[bool, bool, int, float]:
        left = cand["remaining_sec"] if cand["remaining_sec"] is not None else float("inf")
        return cand["should_close"], cand["closes"] and cand["status"] == "warn", cls._SEVERITY[cand["status"]], -left


class ExportTooLarge(ValueError):
    """An export would pass MAX_EXPORT_BYTES."""

    def __init__(self) -> None:
        super().__init__(f"This export is larger than {MAX_EXPORT_BYTES // (1024 * 1024)} MB. Choose a shorter time.")


class _CappedText:
    """Passes text on to a file until it has had MAX_EXPORT_BYTES."""

    def __init__(self, fh: Any) -> None:
        self._fh = fh
        self._left = MAX_EXPORT_BYTES

    def write(self, text: str) -> int:
        self._left -= len(text.encode("utf-8", "surrogatepass"))
        if self._left < 0:
            raise ExportTooLarge()
        return self._fh.write(text)


def _csv_text(text: str) -> str:
    """Text that a spreadsheet does not run as a formula: a page chooses its own title."""
    return f"'{text}" if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def add_activity_column(conn: sqlite3.Connection, table: str) -> None:
    """Add the activity column to a table from before 1.6.0."""
    if any(row[1] == "activity" for row in conn.execute(f"PRAGMA table_info({table})")):
        return
    try:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN activity TEXT")
    except sqlite3.OperationalError as err:
        if "duplicate column" not in str(err):  # another process was quicker
            raise


class ActivityStore:
    """SQLite (WAL) activity span store."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else DB_PATH
        self.db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Made here so that it is private from the start. Never opened besides
        # SQLite: closing it again would drop the locks of this process.
        with contextlib.suppress(OSError):
            os.mknod(self.db_path, 0o600)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout=5000;")
        # Switching a new database to WAL ignores the timeout, so two processes
        # opening it for the first time together need a few tries.
        for attempt in range(20):
            try:
                self._conn.execute("PRAGMA journal_mode=WAL;")
                self._conn.execute("PRAGMA synchronous=NORMAL;")
                self._init_schema()
                break
            except sqlite3.OperationalError as err:
                if "locked" not in str(err) or attempt == 19:
                    raise
                self._conn.rollback()
                time.sleep(0.05)
        self._keep_private()

    def _keep_private(self) -> None:
        """Window titles are nobody else's business, also in files an earlier version made."""
        paths = [Path(f"{self.db_path}{end}") for end in ("", "-wal", "-shm")]
        if self.db_path == DB_PATH:
            paths.append(self.db_path.parent)
        for path in paths:
            with contextlib.suppress(OSError):
                mode = stat.S_IMODE(path.stat().st_mode)
                if mode & 0o077:
                    path.chmod(mode & 0o700)

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS spans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                start_ts REAL NOT NULL,
                end_ts REAL NOT NULL,
                app TEXT NOT NULL,
                title TEXT NOT NULL,
                category TEXT NOT NULL,
                group_name TEXT NOT NULL,
                is_afk INTEGER NOT NULL DEFAULT 0,
                override_group TEXT,
                activity TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_spans_time ON spans(start_ts, end_ts);
            CREATE INDEX IF NOT EXISTS idx_spans_end ON spans(end_ts);
            CREATE INDEX IF NOT EXISTS idx_spans_window ON spans(app, title);
            CREATE TABLE IF NOT EXISTS app_hints (app TEXT PRIMARY KEY, activity TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS notes (name TEXT PRIMARY KEY, value REAL);
            """
            + COACH_SCHEMA
        )
        add_activity_column(self._conn, "spans")
        version = self._conn.execute("PRAGMA user_version;").fetchone()[0]
        if version < 3:
            for old, new in LEGACY_CATEGORY_PREFIXES:
                self._conn.execute(
                    "UPDATE spans SET category = ? || substr(category, ?) WHERE substr(category, 1, ?) = ?",
                    (new, len(old) + 1, len(old), old),
                )
            # 1 was the first rename, 2 the pass over history after 1.4.0; the
            # daemon moves 3 on once it has gone over history (4 in 1.6.0, now 5).
            self._conn.execute("PRAGMA user_version = 3;")
        self._conn.commit()

    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "ActivityStore":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def record_span(
        self,
        start_ts: float,
        end_ts: float,
        app: str,
        title: str,
        category: str,
        group_name: str,
        is_afk: bool,
        override_group: Optional[str] = None,
        activity: Optional[str] = None,
    ) -> bool:
        """Record a span, ignoring <0.5s noise and merging adjacent identical spans within 2s gap."""
        if end_ts - start_ts < 0.5:
            return False

        app_s = app or ""
        title_s = title or ""
        cat_s = category or "Uncategorized"
        grp_s = normalize_group(group_name) or "neutral"
        afk_int = 1 if is_afk else 0
        ovr = normalize_group(override_group)
        act = normalize_activity(activity)
        if labels().group.get(act or "") != grp_s:
            act = None

        last = self._conn.execute(
            "SELECT id, start_ts, end_ts, app, title, category, group_name, is_afk, override_group, activity "
            "FROM spans ORDER BY id DESC LIMIT 1"
        ).fetchone()

        if (
            last is not None
            and last["app"] == app_s
            and last["title"] == title_s
            and last["category"] == cat_s
            and last["group_name"] == grp_s
            and last["is_afk"] == afk_int
            and last["override_group"] == ovr
            and last["activity"] == act
            and 0.0 <= (start_ts - float(last["end_ts"])) <= 2.0
            and end_ts >= float(last["end_ts"])
            and not float(last["end_ts"]) <= self._updated_ts() <= start_ts  # see rescore_from
        ):
            self._conn.execute(
                "UPDATE spans SET end_ts = ? WHERE id = ?",
                (float(end_ts), last["id"]),
            )
        else:
            self._conn.execute(
                "INSERT INTO spans (start_ts, end_ts, app, title, category, group_name, is_afk, override_group, activity) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (float(start_ts), float(end_ts), app_s, title_s, cat_s, grp_s, afk_int, ovr, act),
            )
        self._conn.commit()
        return True

    def _spans_between(self, start_ts: float, end_ts: float) -> Iterator[sqlite3.Row]:
        """The spans that touch this time, read one by one: a long history never has to fit in memory."""
        return self._conn.execute(
            "SELECT start_ts, end_ts, app, title, category, group_name, is_afk, override_group, activity "
            "FROM spans WHERE end_ts > ? AND start_ts < ? ORDER BY start_ts ASC",
            (float(start_ts), float(end_ts)),
        )

    def query_summary(self, start_ts: float, end_ts: float) -> Dict[str, Any]:
        rows = self._conn.execute(
            """
            SELECT
                is_afk,
                group_name,
                activity,
                SUM(MAX(0.0, MIN(end_ts, ?) - MAX(start_ts, ?))) AS dur
            FROM spans
            WHERE end_ts > ? AND start_ts < ?
            GROUP BY is_afk, group_name, activity
            """,
            (float(end_ts), float(start_ts), float(start_ts), float(end_ts)),
        ).fetchall()

        totals = {"work": 0.0, "play": 0.0, "neutral": 0.0, "afk": 0.0}
        activities = dict.fromkeys(labels().visible, 0.0)
        for row in rows:
            dur = float(row["dur"] or 0.0)
            if row["is_afk"]:
                totals["afk"] += dur
            else:
                grp = row["group_name"] if row["group_name"] in VALID_GROUPS else "neutral"
                totals[grp] += dur
                # Neutral time without an activity is only in the group's total.
                act = settled_activity(row["activity"], grp)
                if act in activities:
                    activities[act] += dur

        work_sec = int(round(totals["work"]))
        play_sec = int(round(totals["play"]))
        neutral_sec = int(round(totals["neutral"]))
        afk_sec = int(round(totals["afk"]))
        return {
            "workSec": work_sec,
            "playSec": play_sec,
            "neutralSec": neutral_sec,
            "afkSec": afk_sec,
            "activeSec": work_sec + play_sec + neutral_sec,
            "activities": {name: int(round(sec)) for name, sec in activities.items()},
        }

    def query_categories(self, start_ts: float, end_ts: float) -> List[Dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT
                category,
                group_name,
                SUM(MAX(0.0, MIN(end_ts, ?) - MAX(start_ts, ?))) AS dur
            FROM spans
            WHERE is_afk = 0 AND end_ts > ? AND start_ts < ?
            GROUP BY category, group_name
            ORDER BY dur DESC
            """,
            (float(end_ts), float(start_ts), float(start_ts), float(end_ts)),
        ).fetchall()
        return [
            {
                "name": row["category"],
                "group": row["group_name"],
                "seconds": int(round(float(row["dur"] or 0.0))),
            }
            for row in rows
            if float(row["dur"] or 0.0) > 0
        ]

    @staticmethod
    def _by_shown_activity(rows: Iterable[sqlite3.Row]) -> List[Dict[str, Any]]:
        """Rows of time with the activity to show, those that now show the same one added up, longest first."""
        out: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
        for row in rows:
            item = {**dict(row), "activity": shown_activity(row["activity"], row["group_name"])}
            key = tuple(value for name, value in item.items() if name != "dur")
            if key in out:
                out[key]["dur"] = (out[key]["dur"] or 0.0) + (item["dur"] or 0.0)
            else:
                out[key] = item
        return sorted(out.values(), key=lambda item: -(item["dur"] or 0.0))

    def query_top_apps(self, start_ts: float, end_ts: float, limit: int = 12) -> List[Dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT
                app,
                category,
                group_name,
                activity,
                SUM(MAX(0.0, MIN(end_ts, ?) - MAX(start_ts, ?))) AS dur
            FROM spans
            WHERE is_afk = 0 AND end_ts > ? AND start_ts < ?
            GROUP BY app, category, group_name, activity
            ORDER BY dur DESC
            """,
            (float(end_ts), float(start_ts), float(start_ts), float(end_ts)),
        ).fetchall()

        by_app: Dict[str, Dict[str, Any]] = {}
        for row in self._by_shown_activity(rows):
            dur = float(row["dur"] or 0.0)
            if dur <= 0:
                continue
            app = row["app"]
            if app not in by_app:
                by_app[app] = {
                    "app": app,
                    "category": row["category"],
                    "group": row["group_name"],
                    "activity": row["activity"],
                    "seconds": dur,
                    "_top_dur": dur,
                }
            else:
                by_app[app]["seconds"] += dur
                if dur > by_app[app]["_top_dur"]:
                    by_app[app]["category"] = row["category"]
                    by_app[app]["group"] = row["group_name"]
                    by_app[app]["activity"] = row["activity"]
                    by_app[app]["_top_dur"] = dur

        ordered = sorted(by_app.values(), key=lambda x: x["seconds"], reverse=True)[:limit]
        return [
            {
                "app": item["app"],
                "category": item["category"],
                "group": item["group"],
                "activity": item["activity"],
                "seconds": int(round(item["seconds"])),
            }
            for item in ordered
        ]

    def query_top_titles(self, start_ts: float, end_ts: float, limit: int = 12) -> List[Dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT
                app,
                title,
                category,
                group_name,
                activity,
                SUM(MAX(0.0, MIN(end_ts, ?) - MAX(start_ts, ?))) AS dur
            FROM spans
            WHERE is_afk = 0 AND end_ts > ? AND start_ts < ?
            GROUP BY app, title, category, group_name, activity
            ORDER BY dur DESC
            """,
            (float(end_ts), float(start_ts), float(start_ts), float(end_ts)),
        ).fetchall()
        return [
            {
                "app": row["app"],
                "title": row["title"],
                "category": row["category"],
                "group": row["group_name"],
                "activity": row["activity"],
                "seconds": int(round(float(row["dur"] or 0.0))),
            }
            for row in self._by_shown_activity(rows)[:int(limit)]
            if float(row["dur"] or 0.0) > 0
        ]

    def query_hourly(self, start_ts: float, end_ts: float) -> List[Dict[str, int]]:
        buckets = [
            {"hour": h, "work": 0.0, "play": 0.0, "neutral": 0.0}
            for h in range(24)
        ]
        rows = self._conn.execute(
            "SELECT start_ts, end_ts, group_name FROM spans "
            "WHERE is_afk = 0 AND end_ts > ? AND start_ts < ?",
            (float(start_ts), float(end_ts)),
        )

        for row in rows:
            s = max(float(row["start_ts"]), float(start_ts))
            e = min(float(row["end_ts"]), float(end_ts))
            if e <= s:
                continue
            grp = row["group_name"] if row["group_name"] in VALID_GROUPS else "neutral"
            cur = s
            while cur < e:
                dt = _dt.datetime.fromtimestamp(cur)
                next_hour_dt = dt.replace(minute=0, second=0, microsecond=0) + _dt.timedelta(hours=1)
                seg_end = min(e, next_hour_dt.timestamp())
                buckets[dt.hour][grp] += seg_end - cur
                cur = seg_end

        return [
            {
                "hour": b["hour"],
                "workSec": int(round(b["work"])),
                "playSec": int(round(b["play"])),
                "neutralSec": int(round(b["neutral"])),
            }
            for b in buckets
        ]

    def query_timeline(
        self,
        start_ts: float,
        end_ts: float,
        limit: int = 500,
    ) -> List[Dict[str, Any]]:
        """Return all activity spans clamped to [start_ts, end_ts], oldest first.

        More than `limit` spans are too many to draw one by one, so neighbours
        of the same group are then joined. A joined span is named after its
        longest window and says how many windows it holds in "merged".
        """
        rows = self._conn.execute(
            """
            SELECT start_ts, end_ts, app, title, category, group_name, is_afk, activity
            FROM spans
            WHERE end_ts > ? AND start_ts < ?
            ORDER BY start_ts ASC
            """,
            (float(start_ts), float(end_ts)),
        )
        out: List[Dict[str, Any]] = []
        for row in rows:
            s = max(float(row["start_ts"]), float(start_ts))
            e = min(float(row["end_ts"]), float(end_ts))
            dur = round(max(0.0, e - s), 2)
            if dur <= 0.0:
                continue
            out.append(
                {
                    "startTs": s,
                    "endTs": e,
                    "duration": dur,
                    "app": row["app"],
                    "title": row["title"],
                    "category": row["category"],
                    "group": row["group_name"],
                    "activity": shown_activity(row["activity"], row["group_name"]),
                    "isAfk": bool(row["is_afk"]),
                }
            )
        if len(out) > max(1, int(limit)):
            # A gap this small is narrower than a pixel on the timeline.
            return self._merge_timeline(out, (float(end_ts) - float(start_ts)) / 1000.0)
        return out

    @staticmethod
    def _merge_timeline(spans: List[Dict[str, Any]], max_gap: float) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        longest = 0.0
        for span in spans:
            prev = out[-1] if out else None
            if (
                prev is None
                or prev["isAfk"] != span["isAfk"]
                or (not span["isAfk"] and prev["group"] != span["group"])
                or span["startTs"] - prev["endTs"] > max_gap
            ):
                out.append({**span, "merged": 1})
                longest = span["duration"]
                continue
            prev["endTs"] = max(prev["endTs"], span["endTs"])
            prev["duration"] = round(prev["duration"] + span["duration"], 2)
            prev["merged"] += 1
            if span["duration"] > longest:
                longest = span["duration"]
                prev.update({key: span[key] for key in ("app", "title", "category", "activity")})
        return out

    def query_daily_series(
        self,
        days: int = 7,
        now_ts: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """Return per-day totals for each of the last `days` local calendar days."""
        now = now_ts if now_ts is not None else _dt.datetime.now().timestamp()
        num_days = max(1, int(days))
        today_start_ts, _ = local_day_bounds(now)
        today_dt = _dt.datetime.fromtimestamp(today_start_ts)

        series: List[Dict[str, Any]] = []
        for offset in range(num_days - 1, -1, -1):
            day_dt = today_dt - _dt.timedelta(days=offset)
            day_start = day_dt.timestamp()
            day_end = (day_dt + _dt.timedelta(days=1)).timestamp()
            if offset == 0:
                day_end = min(day_end, max(now, day_start))
            summary = self.query_summary(day_start, day_end)
            series.append(
                {
                    "date": day_dt.strftime("%Y-%m-%d"),
                    "workSec": summary["workSec"],
                    "playSec": summary["playSec"],
                    "neutralSec": summary["neutralSec"],
                    "afkSec": summary["afkSec"],
                    "activities": summary["activities"],
                }
            )
        return series

    def _user_labeled_pairs(self) -> set[Tuple[str, str]]:
        """Return set of (app_lower, title) already user-labeled in ml_examples if table exists."""
        try:
            rows = self._conn.execute(
                "SELECT app, title FROM ml_examples WHERE source = 'user'"
            ).fetchall()
        except sqlite3.OperationalError:
            return set()
        return {((r[0] or "").strip().lower(), (r[1] or "").strip()) for r in rows}

    def query_insights(
        self,
        days: int = 14,
        now_ts: Optional[float] = None,
        ml_model: Any = None,
        ml_config: Optional[Dict[str, Any]] = None,
        classifier: Optional["Classifier"] = None,
    ) -> Dict[str, Any]:
        """Compute peak hours, distraction triggers, focus streaks, ML stats, and review queue."""
        now = now_ts if now_ts is not None else _dt.datetime.now().timestamp()
        num_days = max(1, int(days))
        today_start, _ = local_day_bounds(now)
        start_ts = (_dt.datetime.fromtimestamp(today_start) - _dt.timedelta(days=num_days - 1)).timestamp()
        end_ts = max(now, today_start)

        # 1. Peak hours
        hourly = self.query_hourly(start_ts, end_ts)
        peak_hours: List[Dict[str, Any]] = []
        for h in hourly:
            total = h["workSec"] + h["playSec"] + h["neutralSec"]
            pct = round(100.0 * h["workSec"] / total, 1) if total > 0 else 0.0
            peak_hours.append(
                {
                    "hour": h["hour"],
                    "workSec": h["workSec"],
                    "playSec": h["playSec"],
                    "productivityPct": pct,
                }
            )

        # 2. Distraction triggers (work -> play transitions) & 3. Focus streaks
        rows = self._spans_between(start_ts, end_ts)
        trigger_counts: Dict[Tuple[str, str, str], int] = {}
        prev_non_afk: Optional[Tuple[str, float]] = None

        sessions: List[float] = []
        cur_work_start: Optional[float] = None
        cur_work_end: Optional[float] = None
        cur_work_dur: float = 0.0
        last_non_afk_group: Optional[str] = None
        last_non_afk_end: float = 0.0

        for row in rows:
            s = max(float(row["start_ts"]), start_ts)
            e = min(float(row["end_ts"]), end_ts)
            dur = e - s
            if dur <= 0.0:
                continue

            if row["is_afk"]:
                if cur_work_start is not None and cur_work_dur >= 10.0:
                    sessions.append(cur_work_dur)
                cur_work_start = None
                cur_work_end = None
                cur_work_dur = 0.0
                prev_non_afk = None
                continue

            grp = row["group_name"] if row["group_name"] in VALID_GROUPS else "neutral"

            if prev_non_afk is not None:
                prev_grp, prev_end = prev_non_afk
                if prev_grp == "work" and grp == "play" and (s - prev_end) <= 60.0:
                    key = (row["app"], row["title"], row["category"])
                    trigger_counts[key] = trigger_counts.get(key, 0) + 1

            prev_non_afk = (grp, e)
            last_non_afk_group = grp
            last_non_afk_end = e

            if grp == "work":
                if cur_work_start is None:
                    cur_work_start = s
                    cur_work_end = e
                    cur_work_dur = dur
                elif cur_work_end is not None and (s - cur_work_end) <= 120.0:
                    cur_work_end = max(cur_work_end, e)
                    cur_work_dur += dur
                else:
                    if cur_work_dur >= 10.0:
                        sessions.append(cur_work_dur)
                    cur_work_start = s
                    cur_work_end = e
                    cur_work_dur = dur
            elif grp == "play":
                if cur_work_start is not None and cur_work_dur >= 10.0:
                    sessions.append(cur_work_dur)
                cur_work_start = None
                cur_work_end = None
                cur_work_dur = 0.0

        current_streak_sec = 0.0
        if cur_work_start is not None and cur_work_dur >= 10.0:
            sessions.append(cur_work_dur)
            if last_non_afk_group == "work" and (end_ts - last_non_afk_end) <= 180.0:
                current_streak_sec = cur_work_dur

        distraction_triggers = [
            {"app": app, "title": title, "category": cat, "count": cnt}
            for (app, title, cat), cnt in sorted(
                trigger_counts.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1])
            )[:10]
        ]

        total_sessions = len(sessions)
        avg_focus_min = round((sum(sessions) / total_sessions) / 60.0, 1) if total_sessions else 0.0
        longest_focus_min = round(max(sessions) / 60.0, 1) if total_sessions else 0.0
        current_streak_min = round(current_streak_sec / 60.0, 1) if current_streak_sec > 0 else 0.0

        # 4. ML stats
        ml_cfg = ml_config if isinstance(ml_config, dict) else {}
        if ml_model is not None:
            ml_stats = dict(ml_model.stats())
            ml_stats["enabled"] = bool(ml_cfg.get("enabled", True))
            ml_stats["confidenceThreshold"] = float(ml_cfg.get("confidenceThreshold", 0.72))
            ml_stats["selfCheck"] = ml_model.self_check()
        else:
            ml_stats = {
                "enabled": False,
                "totalExamples": 0,
                "userExamples": 0,
                "classCounts": {"work": 0, "play": 0, "neutral": 0},
                "topTokens": {"work": [], "play": []},
            }

        # 5. Review queue: windows the model is least sure about, weighted by time spent
        review_start = (_dt.datetime.fromtimestamp(today_start) - _dt.timedelta(days=6)).timestamp()
        title_rows = self._conn.execute(
            """
            SELECT app, title, category, group_name, activity,
                SUM(MAX(0.0, MIN(end_ts, ?) - MAX(start_ts, ?))) AS dur
            FROM spans
            WHERE is_afk = 0 AND override_group IS NULL AND end_ts > ? AND start_ts < ? AND title != '' AND title != ?
            GROUP BY app, title
            ORDER BY dur DESC
            LIMIT 200
            """,
            (float(end_ts), float(review_start), float(review_start), float(end_ts), PRIVATE_WINDOW_TITLE),
        ).fetchall()

        ranked: List[Tuple[float, Dict[str, Any]]] = []
        for r in title_rows:
            app_s, title_s, dur = str(r["app"] or ""), str(r["title"] or ""), float(r["dur"] or 0.0)
            if dur <= 0.0:
                continue
            pred_group: Optional[str] = None
            pred_conf, because, pred_activity, pred_unsure = 0.0, [], None, False
            if classifier is not None and ml_model is not None:
                d = classifier.decide(app_s, title_s, ml_model=ml_model, ml_config=ml_config)
                if d["source"] not in ("ml", "default") and not d["unsure"]:
                    continue
                pred_group, pred_conf, because = d["mlGroup"], float(d["confidence"]), d["because"]
                if pred_group == d["group"]:
                    pred_activity, pred_unsure = d["activity"], d["activityUnsure"]
                elif pred_group in VALID_GROUPS:
                    pred_activity, sure = ml_model.activity(app_s, title_s, pred_group)
                    pred_unsure = pred_activity is not None and sure < ACTIVITY_SURE
            elif ml_model is not None and ml_model.has_user_label(app_s, title_s):
                continue
            elif str(r["category"] or "") not in _AMBIGUOUS_CATEGORIES and not _BROWSER_APP_RE.search(app_s):
                continue
            ranked.append(
                (
                    dur * (1.05 - pred_conf),
                    {
                        "app": app_s,
                        "title": title_s,
                        "category": str(r["category"] or ""),
                        "group": r["group_name"],
                        "seconds": int(round(dur)),
                        "activity": shown_activity(r["activity"], r["group_name"]),
                        "predictedGroup": pred_group,
                        "predictedActivity": shown_activity(pred_activity, str(pred_group)),
                        "predictedActivityUnsure": pred_unsure,
                        "confidence": pred_conf,
                        "because": because,
                    },
                )
            )
        ranked.sort(key=lambda item: -item[0])
        review_queue = [item for _, item in ranked[:20]]

        return {
            "peakHours": peak_hours,
            "distractionTriggers": distraction_triggers,
            "streaks": {
                "avgFocusMin": avg_focus_min,
                "longestFocusMin": longest_focus_min,
                "currentStreakMin": current_streak_min,
                "totalSessions": total_sessions,
            },
            "ml": ml_stats,
            "reviewQueue": review_queue,
        }

    def query_coach(self, days: int = 14, now_ts: Optional[float] = None) -> Dict[str, Any]:
        """Focus sessions and reminders over the last days, and what came of them."""
        now = now_ts if now_ts is not None else _dt.datetime.now().timestamp()
        num_days = max(1, int(days))
        today = _dt.datetime.fromtimestamp(now).date()
        dates = [today - _dt.timedelta(days=n) for n in range(num_days - 1, -1, -1)]
        since = _dt.datetime.combine(dates[0], _dt.time.min).timestamp()
        daily = {
            d.isoformat(): {"date": d.isoformat(), "sessions": 0, "finished": 0, "followed": 0, "ignored": 0} for d in dates
        }
        sessions = {"started": 0, "finished": 0, "focusSec": 0, "driftSec": 0, "breaksTaken": 0, "breaksDue": 0}
        for row in self._conn.execute(
            "SELECT * FROM coach_sessions WHERE start_ts >= ? AND start_ts <= ? ORDER BY start_ts", (since, now)
        ):
            sessions["started"] += 1
            sessions["finished"] += int(row["finished"])
            sessions["focusSec"] += int(row["focus_sec"])
            sessions["driftSec"] += int(row["drift_sec"])
            if row["break_taken"] is not None:
                sessions["breaksDue"] += 1
                sessions["breaksTaken"] += int(row["break_taken"])
            day = daily.get(_dt.datetime.fromtimestamp(row["start_ts"]).date().isoformat())
            if day is not None:
                day["sessions"] += 1
                day["finished"] += int(row["finished"])
        reminders = {kind: {"sent": 0, "followed": 0, "ignored": 0} for kind in COACH_KINDS}
        recent: List[Dict[str, Any]] = []
        for row in self._conn.execute(
            "SELECT ts, kind, outcome FROM coach_prompts WHERE ts >= ? AND ts <= ? ORDER BY ts DESC", (since, now)
        ):
            if row["kind"] not in reminders:
                continue
            reminders[row["kind"]]["sent"] += 1
            if len(recent) < 12:
                recent.append({"ts": int(row["ts"]), "kind": row["kind"], "outcome": row["outcome"]})
            if row["outcome"] in ("followed", "ignored"):
                reminders[row["kind"]][row["outcome"]] += 1
                day = daily.get(_dt.datetime.fromtimestamp(row["ts"]).date().isoformat())
                if day is not None:
                    day[row["outcome"]] += 1
        return {
            "days": num_days, "sessions": sessions, "reminders": reminders,
            "daily": [daily[d.isoformat()] for d in dates], "recent": recent,
        }

    def rescore_uncertain(
        self,
        classifier: "Classifier",
        ml_model: Any,
        ml_config: Optional[Dict[str, Any]],
        since_ts: float,
        window: Optional[Tuple[str, str]] = None,
        until_ts: float = float("inf"),
    ) -> int:
        """Decide again about past windows with what the model knows now.

        Spans marked by hand and session time are left alone. With window, only
        that (app, title) is looked at.
        """
        rows = self._conn.execute(
            """
            SELECT DISTINCT app, title, category, group_name, activity FROM spans
            WHERE is_afk = 0 AND override_group IS NULL AND end_ts > ? AND end_ts <= ? AND title != ?
              AND category NOT LIKE '% Session'
            """
            + (" AND app = ? AND title = ?" if window else ""),
            (float(since_ts), float(until_ts), PRIVATE_WINDOW_TITLE, *(window or ())),
        ).fetchall()
        # Decided before anything is written: the tracker cannot store while this transaction is open.
        decided = [(row, classifier.decide(row["app"], row["title"], ml_model=ml_model, ml_config=ml_config)) for row in rows]
        changed = 0
        for row, d in decided:
            if (d["category"], d["group"], d["activity"]) == (row["category"], row["group_name"], row["activity"]):
                continue
            changed += self._conn.execute(
                """
                UPDATE spans SET category = ?, group_name = ?, activity = ?
                WHERE app = ? AND title = ? AND category = ? AND group_name = ? AND activity IS ?
                  AND is_afk = 0 AND override_group IS NULL AND end_ts > ? AND end_ts <= ?
                """,
                (
                    d["category"], d["group"], d["activity"],
                    row["app"], row["title"], row["category"], row["group_name"], row["activity"], float(since_ts),
                    float(until_ts),
                ),
            ).rowcount
        self._conn.commit()
        return changed

    def note_update(self, now_ts: float) -> None:
        """Remember when an update changed how windows are decided."""
        self._conn.execute("INSERT OR REPLACE INTO notes (name, value) VALUES ('updated_ts', ?)", (float(now_ts),))
        self._conn.commit()

    def rescore_from(self, now_ts: float) -> float:
        """Where deciding today's windows again begins: midnight, or a later update.

        Time from before an update stays as it was counted, or the next label
        would use up today's limits all at once, and a limit may close windows.
        """
        day_start, _ = local_day_bounds(now_ts)
        updated = self._updated_ts()
        return max(day_start, updated) if updated <= now_ts else day_start

    def _updated_ts(self) -> float:
        row = self._conn.execute("SELECT value FROM notes WHERE name = 'updated_ts'").fetchone()
        return float(row[0]) if row else 0.0

    def fill_activities(self, classifier: "Classifier", ml_model: Any, ml_config: Optional[Dict[str, Any]]) -> None:
        """Give a current activity to spans without one, or with one from when there were four.

        Their group never changes. "working" is still true of old work time, so
        it only becomes something closer where that is clear; an activity the
        user chose is a label, which the model repeats.
        """
        rows = self._conn.execute(
            "SELECT DISTINCT app, title, group_name, activity FROM spans "
            "WHERE is_afk = 0 AND (activity IS NULL OR activity IN ('working', 'chilling'))"
        ).fetchall()
        for row in rows:
            old, group = row["activity"], normalize_group(row["group_name"]) or "neutral"
            d = classifier.decide(row["app"], row["title"], group, ml_model, ml_config)
            new = d["activity"]
            if old == "working" and (d["activityUnsure"] or new is None):
                continue
            if old in LEGACY_ACTIVITIES and new not in LEGACY_ACTIVITIES[old]:
                new = LEGACY_ACTIVITIES[old][0]
            if new == old:
                continue
            self._conn.execute(
                "UPDATE spans SET activity = ? "
                "WHERE app = ? AND title = ? AND group_name = ? AND activity IS ? AND is_afk = 0",
                (new, row["app"], row["title"], row["group_name"], old),
            )
        self._conn.commit()

    def has_legacy_activities(self) -> bool:
        """Whether something, such as an older FocusGuard still open, stored a name no longer used."""
        marks = ",".join("?" * len(LEGACY_ACTIVITIES))
        return self._conn.execute(
            f"SELECT 1 FROM spans WHERE is_afk = 0 AND activity IN ({marks}) LIMIT 1", tuple(LEGACY_ACTIVITIES)
        ).fetchone() is not None

    def relabel_events(self, app: str, title: str, new_group: str, category: Optional[str] = None,
                       activity: Optional[str] = None) -> int:
        """Move past spans of one window to a group.

        With category (from Classifier.decide) the label is the model's to keep,
        so the spans stay open to being decided again if it is undone.
        """
        norm = normalize_group(new_group)
        if norm is None:
            raise ValueError(f"Invalid group for relabel_events: {new_group!r}")
        chosen = normalize_activity(new_group) or normalize_activity(activity)
        if labels().group.get(chosen or "") != norm:
            chosen = None
        cur = self._conn.execute(
            """
            UPDATE spans
            SET group_name = ?, override_group = ?, category = ?, activity = ?
            WHERE app = ? AND title = ? AND is_afk = 0
            """,
            (norm, None if category else norm, category or ai_category_for_group(norm), chosen, app or "", title or ""),
        )
        self._conn.commit()
        return int(cur.rowcount)

    def clear_history(self, scope: str = "all", now_ts: Optional[float] = None) -> int:
        """Delete activity spans for 'today' or 'all'. Returns deleted row count."""
        self._conn.execute("PRAGMA secure_delete = ON")  # Overwrites the titles in the file, too.
        if scope == "today":
            day_start, _ = local_day_bounds(now_ts)
            cur = self._conn.execute("DELETE FROM spans WHERE end_ts > ?", (float(day_start),))
            self._conn.execute("DELETE FROM coach_sessions WHERE start_ts >= ?", (float(day_start),))
            self._conn.execute("DELETE FROM coach_prompts WHERE ts >= ?", (float(day_start),))
            self._conn.commit()
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            return int(cur.rowcount)
        if scope == "all":
            cur = self._conn.execute("DELETE FROM spans")
            self._conn.execute("DELETE FROM coach_sessions")
            self._conn.execute("DELETE FROM coach_prompts")
            self._conn.execute("DELETE FROM app_hints")
            self._conn.commit()
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            return int(cur.rowcount)
        raise ValueError(f"Unsupported clear_history scope: {scope!r}")

    def usage_for_rule_today(self, rule: Dict[str, Any], now_ts: float) -> float:
        day_start, _ = local_day_bounds(now_ts)
        rows = self._conn.execute(
            """
            SELECT
                app,
                title,
                category,
                group_name,
                activity,
                SUM(MAX(0.0, MIN(end_ts, ?) - MAX(start_ts, ?))) AS dur
            FROM spans
            WHERE is_afk = 0 AND end_ts > ? AND start_ts < ?
            GROUP BY app, title, category, group_name, activity
            """,
            (float(now_ts), float(day_start), float(day_start), float(now_ts)),
        ).fetchall()

        total = 0.0
        for row in rows:
            if rule_matches(rule, row["app"], row["title"], row["category"], row["group_name"], row["activity"]):
                total += float(row["dur"] or 0.0)
        return total

    def export_aw_json(self, start_ts: float, end_ts: float, out_path: Union[str, Path]) -> Path:
        """Export activity in ActivityWatch bucket JSON format (window + afk buckets)."""
        return self._export(self.write_aw_json, start_ts, end_ts, Path(out_path))

    def export_csv(self, start_ts: float, end_ts: float, out_path: Union[str, Path]) -> Path:
        """Export activity spans as CSV."""
        return self._export(self.write_csv, start_ts, end_ts, Path(out_path))

    @staticmethod
    def _export(write: Callable[[float, float, Any], None], start_ts: float, end_ts: float, out: Path) -> Path:
        """Write beside the file and then take its place, so that an earlier export stays if this one fails."""
        if out.exists() and not out.is_file():  # Such as a pipe.
            with open(out, "w", encoding="utf-8", newline="") as fh:
                write(start_ts, end_ts, fh)
            return out
        target = out.resolve()
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".focusguard-", suffix=".tmp", dir=target.parent)  # Only the user can read it.
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                write(start_ts, end_ts, fh)
            os.replace(tmp_name, target)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp_name)
            raise
        return out

    @contextlib.contextmanager
    def _one_moment(self) -> Iterator[None]:
        """Everything read in here is from the same moment, whatever is stored meanwhile."""
        if self._conn.in_transaction:
            yield
            return
        self._conn.execute("BEGIN")
        try:
            yield
        finally:
            self._conn.rollback()

    def write_aw_json(self, start_ts: float, end_ts: float, fh: Any) -> None:
        """Write the ActivityWatch JSON to a text file, event by event, up to MAX_EXPORT_BYTES."""
        hostname = socket.gethostname()
        created = _dt.datetime.now(_dt.timezone.utc).isoformat()

        def events(windows: bool) -> Iterator[Dict[str, Any]]:
            for row in self._spans_between(start_ts, end_ts):
                s = max(float(row["start_ts"]), float(start_ts))
                e = min(float(row["end_ts"]), float(end_ts))
                dur = round(e - s, 3)
                if dur <= 0 or (windows and row["is_afk"]):
                    continue
                yield {
                    "timestamp": _dt.datetime.fromtimestamp(s, tz=_dt.timezone.utc).isoformat(),
                    "duration": dur,
                    "data": {
                        "app": row["app"],
                        "title": row["title"],
                        "category": row["category"],
                        "group": row["group_name"],
                    } if windows else {"status": "afk" if row["is_afk"] else "not-afk"},
                }

        buckets = {
            f"{name}_{hostname}": {
                "id": f"{name}_{hostname}",
                "type": kind,
                "client": "focusguard",
                "hostname": hostname,
                "created": created,
                "events": [],
            }
            for name, kind in (("aw-watcher-window", "currentwindow"), ("aw-watcher-afk", "afkstatus"))
        }
        # The frame is written around the events, as they may be too many to hold at once.
        empty = '"events": []'
        before, between, after = json.dumps({"buckets": buckets}, indent=2, ensure_ascii=False).split(empty)
        out = _CappedText(fh)
        with self._one_moment():
            for frame, windows in ((before, True), (between, False)):
                out.write(frame + empty[:-1])
                lead = ""
                for event in events(windows):
                    text = json.dumps(event, indent=2, ensure_ascii=False)
                    out.write(f"{lead}\n{text}".replace("\n", "\n" + " " * 8))
                    lead = ","
                out.write("\n" + " " * 6 + "]" if lead else "]")
        out.write(after + "\n")

    def write_csv(self, start_ts: float, end_ts: float, fh: Any) -> None:
        """Write the spans as CSV to a text file opened with newline="", up to MAX_EXPORT_BYTES."""
        writer = csv.writer(_CappedText(fh))
        writer.writerow(
            [
                "start_iso",
                "end_iso",
                "duration_sec",
                "app",
                "title",
                "category",
                "group",
                "activity",
                "is_afk",
                "override_group",
            ]
        )
        for row in self._spans_between(start_ts, end_ts):
            s = max(float(row["start_ts"]), float(start_ts))
            e = min(float(row["end_ts"]), float(end_ts))
            dur = round(e - s, 3)
            if dur <= 0:
                continue
            writer.writerow(
                [
                    _dt.datetime.fromtimestamp(s, tz=_dt.timezone.utc).isoformat(),
                    _dt.datetime.fromtimestamp(e, tz=_dt.timezone.utc).isoformat(),
                    dur,
                    _csv_text(row["app"]),
                    _csv_text(row["title"]),
                    _csv_text(row["category"]),
                    row["group_name"],
                    _csv_text(labels().text(shown_activity(row["activity"], row["group_name"]))),
                    bool(row["is_afk"]),
                    row["override_group"] or "",
                ]
            )
