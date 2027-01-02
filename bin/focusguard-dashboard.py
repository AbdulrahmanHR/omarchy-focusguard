#!/usr/bin/env python3
"""On-demand local HTTP server and webapp launcher for FocusGuard Dashboard.

Pure Python 3 standard library implementation:
- Zero idle RAM/CPU: spawns on demand via --launch, auto-exits after 45s idle.
- Strictly binds to 127.0.0.1 with Host header validation and body size cap.
- Serves static dashboard assets from ../web/ (strict allowlist) and JSON REST API.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
import inspect
import io
import json
import math
import os
import re
import secrets
import shutil
import signal
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from http import HTTPStatus
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = SCRIPT_DIR.parent
WEB_DIR = PLUGIN_DIR / "web"
ASSETS_DIR = PLUGIN_DIR / "assets"

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import focusguard_sound  # noqa: E402
from focusguard_apps import _desktop_dirs  # noqa: E402
from focusguard_core import (  # noqa: E402
    ACTIVITIES,
    ACTIVITY_SURE,
    APP_LABEL_ID,
    BAR_ICONS,
    CHECKED_LISTS,
    DB_PATH,
    PRIVATE_WINDOW_TITLE,
    ActivityStore,
    Classifier,
    PlayBank,
    VALID_ACTIONS,
    VALID_ENFORCEMENT_MODES,
    VALID_MATCH_TYPES,
    VALID_RULE_MODES,
    activity_in_name,
    bar_icon,
    category_priority,
    config_lock,
    edit_labels,
    ensure_config,
    labels,
    local_day_bounds,
    normalize_activity,
    normalize_group,
    objects_in,
    odd_entries,
    own_list,
    range_bounds,
    read_label,
    rule_matches,
    save_config,
    settled_activity,
    shown_activity,
    skipped_limits,
    use_labels,
)
from focusguard_labels import ACTIVITY_ALIASES, MAX_NAME, MAX_PER_GROUP  # noqa: E402

try:
    from focusguard_ml import PersonalClassifier, shows_pages  # noqa: E402
except ImportError:
    PersonalClassifier = None  # type: ignore[assignment,misc]

    def shows_pages(app: str) -> bool:
        return False


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 47621
MAX_BODY_BYTES = 1024 * 1024  # 1 MiB
IDLE_TIMEOUT_SEC = 45.0
WATCHDOG_POLL_SEC = 10.0
MAX_CONNECTIONS = 16  # A browser opens six at most.
CONNECTION_SEC = 60.0  # From accepting a connection to the end of the answer, however slowly either side goes.
EXPORT_SEC = 600.0  # The same for an export, of which there is one at a time.
EXPORT_WAIT_SEC = 10.0
MAX_WORKING = 2  # Requests that read or change the history at once; the others wait for their turn.
TURN_WAIT_SEC = 30.0
MAX_PAGES = 2000  # Per app, of which 40 are shown.
EXPORT_PART_BYTES = 64 * 1024
MAX_UNDO = 20  # Labels that can still be taken back exactly.

# The page needs nothing from elsewhere, and no other site may show or load it.
PAGE_HEADERS: Dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "Cross-Origin-Resource-Policy": "same-origin",
}

STATIC_ROUTES: Dict[str, Tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/guide.js": ("guide.js", "application/javascript; charset=utf-8"),
}

THEME_PATH = next(
    (
        path
        for path in (
            Path.home() / base / "omarchy" / "current" / "theme" / "colors.toml" for base in (".local/state", ".config")
        )
        if path.exists()
    ),
    Path.home() / ".local/state/omarchy/current/theme/colors.toml",
)
DEFAULT_THEME: Dict[str, str] = {
    "bg": "#111318",
    "surface": "#1a1d24",
    "fg": "#e6e9ef",
    "muted": "#8b93a6",
    "accent": "#7aa2f7",
    "green": "#9ece6a",
    "red": "#f7768e",
    "yellow": "#e0af68",
}

_TOML_KV_RE = re.compile(r"^\s*([A-Za-z0-9_-]+)\s*=\s*['\"](#[0-9A-Fa-f]{6,8})['\"]")
_HEX_RE = re.compile(r"^#([0-9A-Fa-f]{6})(?:[0-9A-Fa-f]{2})?$")


def _lighten_hex(hex_color: str, factor: float = 0.08) -> str:
    """Slightly blend a #RRGGBB color toward white to derive a surface tone."""
    m = _HEX_RE.match(hex_color.strip())
    if not m:
        return DEFAULT_THEME["surface"]
    raw = m.group(1)
    r = int(raw[0:2], 16)
    g = int(raw[2:4], 16)
    b = int(raw[4:6], 16)
    # If theme is light, darken slightly instead
    luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
    if luma > 180:
        r = max(0, int(round(r * (1.0 - factor))))
        g = max(0, int(round(g * (1.0 - factor))))
        b = max(0, int(round(b * (1.0 - factor))))
    else:
        r = min(255, int(round(r + (255 - r) * factor)))
        g = min(255, int(round(g + (255 - g) * factor)))
        b = min(255, int(round(b + (255 - b) * factor)))
    return f"#{r:02x}{g:02x}{b:02x}"


def _rgb(hex_color: str) -> List[int]:
    return [int(hex_color.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4)]


def _mix(a: str, b: str, share: float) -> str:
    """Blend two colors like CSS color-mix(in srgb, a share, b)."""
    return "#" + "".join(f"{round(x * share + y * (1 - share)):02x}" for x, y in zip(_rgb(a), _rgb(b)))


def _luminance(hex_color: str) -> float:
    parts = [c / 255.0 for c in _rgb(hex_color)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(a: str, b: str) -> float:
    low, high = sorted((_luminance(a), _luminance(b)))
    return (high + 0.05) / (low + 0.05)


def _readable(color: str, backgrounds: List[str], minimum: float = 4.6) -> str:
    """Darken or lighten a color, keeping its hue, until it reads on every background.

    The minimum is a little over WCAG's 4.5:1 to leave room for rounding.
    """
    def worst(candidate: str) -> float:
        return min(_contrast(candidate, back) for back in backgrounds)

    pole = max(("#000000", "#ffffff"), key=worst)
    steps = [_mix(pole, color, step / 20) for step in range(21)]
    return next((c for c in steps if worst(c) >= minimum), max(steps, key=worst))


def _oklab(hex_color: str) -> Tuple[float, float, float]:
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in (v / 255.0 for v in _rgb(hex_color)))
    l = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (
        0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
        1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
        0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s,
    )


def _color_distance(a: str, b: str) -> float:
    """How different two colors look; under about 15 they are hard to tell apart."""
    return 100.0 * sum((x - y) ** 2 for x, y in zip(_oklab(a), _oklab(b))) ** 0.5


def _oklch_hex(light: float, chroma: float, hue: float) -> Optional[str]:
    """The sRGB color at this OKLCH point, or None if screens cannot show it."""
    a, b = chroma * math.cos(hue), chroma * math.sin(hue)
    l, m, s = (
        (light + ka * a + kb * b) ** 3
        for ka, kb in ((0.3963377774, 0.2158037573), (-0.1055613458, -0.0638541728), (-0.0894841775, -1.2914855480))
    )
    linear = (
        4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
        -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
        -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s,
    )
    if any(c < -0.002 or c > 1.002 for c in linear):
        return None
    encoded = (12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055 for c in (min(1.0, max(0.0, c)) for c in linear))
    return "#" + "".join(f"{round(c * 255):02x}" for c in encoded)


def _shades(color: str, surface: str, count: int, others: List[str]) -> List[str]:
    """The group's own color, then count - 1 relatives that can be told apart from it and each other.

    Relatives stay near the group's hue and can be seen on the surface (3:1).
    others are colors drawn beside them, which none of them may look like.
    """
    first = _readable(color, [surface], 3.05)
    light, a, b = _oklab(first)
    chroma, hue = math.hypot(a, b), math.atan2(b, a)

    def hue_gap(other: str) -> float:
        _, oa, ob = _oklab(other)
        if math.hypot(oa, ob) < 0.04:
            return math.pi  # A gray has no hue to come close to.
        return abs((math.atan2(ob, oa) - hue + math.pi) % (2 * math.pi) - math.pi)

    reach = min([math.radians(38), *(hue_gap(o) * 0.4 for o in others)])
    grid: Dict[str, float] = {}
    for step in range(10):
        for turn in (0.0, -0.5, 0.5, -1.0, 1.0):
            for part in (0.8, 0.55):  # Quieter than the group's own color.
                shade = _oklch_hex(0.34 + step * 0.06, chroma * part, hue + turn * reach)
                if shade and shade not in grid and _contrast(shade, surface) >= 3.0:
                    grid[shade] = abs(turn) + abs(0.34 + step * 0.06 - light)
    apart = {c: far for c, far in grid.items() if all(_color_distance(c, o) >= 12.0 for o in others)}
    if len(apart) >= 3 * count:  # Not so in a theme whose red and green are nearly one color.
        grid = apart
    chosen = [first]
    while len(chosen) < count and grid:
        gaps = {c: min(_color_distance(c, seen) for seen in chosen) for c in grid}
        # The nearest relative that is different enough, or else the most different one.
        enough = next((clear for wanted in (18.0, 15.0) if (clear := [c for c in grid if gaps[c] >= wanted])), None)
        best = min(enough, key=lambda c: grid[c]) if enough else max(grid, key=lambda c: gaps[c])
        del grid[best]
        chosen.append(best)
    return (chosen * count)[:count]


def _quiet_shades(color: str, surface: str, count: int, others: List[str]) -> List[str]:
    """Faintly tinted grays for time that does not count: quiet, but not all one gray."""
    grid = []
    for light in (0.60, 0.70, 0.80, 0.50, 0.42):
        for turn in range(12):
            shade = _oklch_hex(light, 0.05, turn * math.pi / 6)
            if shade and _contrast(shade, surface) >= 3.0 and all(_color_distance(shade, o) >= 12.0 for o in others):
                grid.append(shade)
    chosen = [color]
    while len(chosen) <= count and grid:
        best = max(grid, key=lambda c: min(_color_distance(c, seen) for seen in chosen))
        grid.remove(best)
        chosen.append(best)
    return ((chosen[1:] or [color]) * count)[:count]


def _derived_theme(base: Dict[str, str], neutral_candidates: List[str]) -> Dict[str, str]:
    """Add the neutral color and the text-safe version of each color."""
    bg, surface, fg = base["bg"], base["surface"], base["fg"]
    raised = _mix(fg, surface, 0.06)  # The strongest --surface-* step in styles.css.
    selected = _mix(base["accent"], surface, 0.16)  # A chosen option.
    panels = [bg, surface, raised, _mix(surface, "#000000", 0.96)]
    muted = _readable(base["muted"], panels + [selected])

    # Neutral is drawn beside Focus and Chill, so it may not look like either. It
    # is time that does not count, so a quiet gray comes before any real color.
    neutral_candidates = [_readable(base["muted"], [surface], 3.05), _mix(fg, surface, 0.5), *neutral_candidates]

    def apart(color: str) -> float:
        return min(_color_distance(color, base["green"]), _color_distance(color, base["red"]))

    visible = [c for c in neutral_candidates if _contrast(c, surface) >= 2.0] or neutral_candidates
    neutral = next((c for c in visible if apart(c) >= 15.0), max(visible, key=apart))

    theme = {**base, "neutral": neutral, "color-scheme": "dark" if _luminance(bg) < _luminance(fg) else "light"}
    theme["muted"] = muted
    for name in ("accent", "green", "red", "yellow", "neutral"):
        # 26% is the strongest tint of itself that a color is written on.
        tint = _mix(theme[name], raised, 0.26)
        theme[f"{name}-text"] = _readable(theme[name], panels + [tint])
    for name in ("accent", "red"):
        theme[f"on-{name}"] = _readable(bg, [theme[name]])
    return theme


def load_omarchy_theme(theme_path: Path = THEME_PATH) -> Dict[str, str]:
    """Parse Omarchy colors.toml into dashboard CSS theme tokens."""
    parsed: Dict[str, str] = {}
    try:
        with theme_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                match = _TOML_KV_RE.match(stripped)
                if match:
                    parsed[match.group(1).lower()] = match.group(2)
    except OSError:
        return _derived_theme(DEFAULT_THEME, [DEFAULT_THEME["accent"]])

    bg = parsed.get("background") or DEFAULT_THEME["bg"]
    fg = parsed.get("foreground") or DEFAULT_THEME["fg"]
    selection = parsed.get("selection")
    if selection and _contrast(selection, fg) < 4.5:
        selection = None  # A bright highlight color, not something to put text on.
    surface = (
        parsed.get("lighter_background")
        or selection
        or (_lighten_hex(bg, 0.07) if "background" in parsed else DEFAULT_THEME["surface"])
    )
    muted = parsed.get("color8") or parsed.get("muted") or parsed.get("dark_foreground") or DEFAULT_THEME["muted"]
    base = {
        "bg": bg,
        "surface": surface,
        "fg": fg,
        "muted": muted,
        "accent": parsed.get("accent") or parsed.get("blue") or DEFAULT_THEME["accent"],
        "green": parsed.get("color2") or parsed.get("green") or DEFAULT_THEME["green"],
        "red": parsed.get("color1") or parsed.get("red") or DEFAULT_THEME["red"],
        "yellow": parsed.get("color3") or parsed.get("yellow") or DEFAULT_THEME["yellow"],
    }
    base = {key: value[:7] for key, value in base.items()}  # Drop any alpha.
    others = [parsed.get(a) or parsed.get(b) for a, b in (("color4", "blue"), ("color5", "magenta"), ("color6", "cyan"))]
    candidates = [base["accent"], *(c[:7] for c in others if c), base["muted"], base["fg"]]
    return _derived_theme(base, candidates)


# The words the user sees for a group, and the theme color it is drawn in.
GROUPS: Dict[str, Tuple[str, str]] = {
    "work": ("Focus", "green"),
    "play": ("Chill", "red"),
    "neutral": ("Not counted", "neutral"),
}


def activity_list(theme: Dict[str, str]) -> Dict[str, Any]:
    """The groups and every label in them, each with its name and its own color, and the ones that can be put back."""
    now = labels()
    activities: List[Dict[str, Any]] = []
    for group, (_, color) in GROUPS.items():
        names = now.visible_in[group]
        # A built-in label keeps its color whatever else comes and goes.
        slots: List[Optional[str]] = [a for a, parent in ACTIVITIES.items() if parent == group]
        slots = [a if a in names else None for a in slots]
        for own in (a for a in names if a not in ACTIVITIES):
            if None in slots:
                slots[slots.index(None)] = own
            else:
                slots.append(own)
        others = [theme[c] for _, c in GROUPS.values() if c != color]
        if group == "neutral":
            shades = _quiet_shades(theme[color], theme["surface"], len(slots), others)
        else:
            shades = _shades(theme[color], theme["surface"], len(slots), others)
        activities += [
            {
                "id": name,
                "label": now.name(name),
                "group": group,
                "color": shades[slots.index(name)],
                "aliases": [alias for alias, meant in ACTIVITY_ALIASES.items() if meant == name],  # Also valid in a limit's pattern.
                "builtin": name in ACTIVITIES,
                "renamed": name in ACTIVITIES and name in now.custom,
            }
            for name in names
        ]
    groups = [{"id": group, "label": label, "color": theme[color]} for group, (label, color) in GROUPS.items()]
    return {
        "groups": groups, "activities": activities, "removed": now.removed(),
        "labelRules": {"maxPerGroup": MAX_PER_GROUP, "maxName": MAX_NAME},
    }


_WEB_APP_RE = re.compile(r"^(?:brave|chrome|chromium|msedge|vivaldi|opera)-([^_/]+\.[^_/]+)(__?.*)$", re.IGNORECASE)
_REVERSE_DNS_RE = re.compile(r"^(org|com|net|io|dev|app|me|de|xyz|be|tv|page)\.[^.]+\..", re.IGNORECASE)


class AppNames:
    """Turns a window's app id into the name its launcher shows.

    The same exact matches as appLabel() in Shared.js: a guess can name the wrong app.
    """

    def __init__(self, folders: Optional[List[Path]] = None) -> None:
        if folders is None:
            folders = _desktop_dirs()
        self._by_id: Dict[str, str] = {}
        self._by_class: Dict[str, set] = {}
        for folder in folders:
            try:
                files = sorted(folder.rglob("*.desktop"))
            except OSError:
                continue
            for path in files:
                entry_id = str(path.relative_to(folder))[: -len(".desktop")].replace("/", "-").lower()
                if entry_id in self._by_id:
                    continue  # An earlier folder overrides a later one.
                name, window_class = self._read(path)
                if not name:
                    continue
                self._by_id[entry_id] = name
                if window_class:
                    self._by_class.setdefault(window_class.lower(), set()).add(name)

    @staticmethod
    def _read(path: Path) -> Tuple[str, str]:
        found = {"Name": "", "StartupWMClass": ""}
        section = ""
        try:
            with path.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if line.startswith("["):
                        if section == "[Desktop Entry]":
                            break
                        section = line
                    elif section == "[Desktop Entry]" and "=" in line:
                        key, value = (part.strip() for part in line.split("=", 1))
                        if key == "Hidden" and value.lower() == "true":
                            return "", ""
                        if key in found and not found[key]:
                            found[key] = value
        except OSError:
            pass
        return found["Name"][:80], found["StartupWMClass"]

    def label(self, app: str) -> str:
        app = (app or "").strip()
        if not app:
            return "No window open"
        if app.lower() in self._by_id:
            return self._by_id[app.lower()]
        web = _WEB_APP_RE.match(app)
        # Omarchy's own terminal windows are shared by several launchers.
        if not app.startswith("org.omarchy."):
            wanted = [app.lower()] + ([f"chrome-{web[1]}{web[2]}".lower()] if web else [])
            names = set().union(*(self._by_class.get(w, ()) for w in wanted))
            if len(names) == 1:
                return names.pop()
        if web:
            site = re.sub(r"^(www|web|app)\.", "", web[1], flags=re.IGNORECASE)
            return "Local page" if re.fullmatch(r"[\d.]+", site) else site
        if re.match(r"(?i)^steam_app_", app):
            return "Steam game"
        name = app.split(".")[-1] if _REVERSE_DNS_RE.match(app) else app
        name = re.sub(r"(?i)\.(exe|x86_64|x86|appimage|bin|sh|py)$", "", name)
        name = re.sub(r"[-_]+", " ", name)
        name = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=\d)(?=[A-Z][a-z])", " ", name).strip() or app
        return " ".join(w if w != w.lower() else w[:1].upper() + w[1:] for w in name.split())


_app_names: Optional[AppNames] = None


def app_names(fresh: bool = False) -> AppNames:
    """The names, read once per page load: apps get installed while the server runs."""
    global _app_names
    if fresh or _app_names is None:
        _app_names = AppNames()
    return _app_names


def is_browser(app: str) -> bool:
    """Whether this app holds unrelated pages, so one label cannot fit all of it."""
    return shows_pages(app) and "__" not in (app or "")


def is_dashboard(app: str, title: str) -> bool:
    """Whether this window is the Dashboard itself, which is nothing to ask the user about."""
    return shows_pages(app) and re.match(r"(\(\d+\) )?FocusGuard Dashboard\b", title or "") is not None


APP_LABEL_PRIORITY = 1000  # Over every other app rule.


def _app_rule(cfg: Dict[str, Any], app: str) -> Optional[Dict[str, Any]]:
    """The app rule that holds a whole app's label, if it has one."""
    key = APP_LABEL_ID + (app or "").strip().lower()
    return next((c for c in objects_in(cfg.get("categories")) if c.get("id") == key), None)


def app_label(cfg: Dict[str, Any], app: str) -> Optional[str]:
    """What the user said a whole app is: an activity, or a group."""
    rule = _app_rule(cfg, app)
    if rule is None:
        return None
    group = normalize_group(rule.get("group"))
    return shown_activity(normalize_activity(rule.get("activity")), str(group)) or group


def _app_label_category(cfg: Dict[str, Any], app: str, group: str, activity: Optional[str], is_game: bool) -> str:
    """The category a labelled app belongs to.

    Limits find a category by its name, so an app stays in the one that already
    covers it, as long as that is the same kind of thing. A game joins the user's
    category for games, as Classifier.decide() does.
    """
    def activity_of(category: Dict[str, Any]) -> Optional[str]:
        fitting = [a for a, parent in ACTIVITIES.items() if parent == group]
        return normalize_activity(category.get("activity")) or activity_in_name(category.get("name"), fitting)

    own = [c for c in objects_in(cfg["categories"]) if c.get("name") and normalize_group(c.get("group")) == group
           and not str(c.get("id") or "").startswith(APP_LABEL_ID)]
    own.sort(key=lambda c: -category_priority(c))
    for category in own:
        try:
            covers = bool(category.get("appRegex")) and re.search(category["appRegex"], app) is not None
        except (re.error, TypeError, OverflowError):
            continue
        if covers and activity in (None, activity_of(category)):
            return str(category["name"])
    if is_game and activity == "playing":
        games = next((c for c in own if activity_of(c) == "playing"), None)
        if games is not None:
            return str(games["name"])
    label = app_names().label(app)
    name = label if group == "neutral" else f"{GROUPS[group][0]} > {label}"
    # The activity belongs to the name, so no two apps may share one.
    taken = {str(c.get("name")) for c in objects_in(cfg["categories"])}
    return f"{name} ({app})" if name in taken else name


def _set_app_label(cfg: Dict[str, Any], app: str, label: Optional[str], is_game: bool = False) -> None:
    """Keep a whole app's label as an app rule, or remove it with label None."""
    app = app.strip()
    key = APP_LABEL_ID + app.lower()
    if _app_rule(cfg, app) is not None:
        cfg["categories"] = [c for c in cfg["categories"] if not (isinstance(c, dict) and c.get("id") == key)]
    if label is None:
        return
    own_list(cfg, "categories")
    group = normalize_group(label) or "neutral"
    activity = normalize_activity(label)
    category: Dict[str, Any] = {
        "id": key,
        "app": app,
        "name": _app_label_category(cfg, app, group, activity, is_game),
        "group": group,
        "priority": APP_LABEL_PRIORITY,
        "appRegex": f"(?i)^{re.escape(app)}$",
        "titleRegex": "",
    }
    if activity is not None:
        category["activity"] = activity
    cfg["categories"].append(category)


def _forget_labels(ml: Any) -> None:
    """Forget everything the user taught: the labels, and the apps labelled as a whole."""
    ml.reset()
    with config_lock():
        cfg = ensure_config()
        categories = cfg["categories"] if isinstance(cfg["categories"], list) else []
        kept = [c for c in categories if not str(isinstance(c, dict) and c.get("id") or "").startswith(APP_LABEL_ID)]
        if len(kept) != len(categories):
            cfg["categories"] = kept
            save_config(cfg)


class TeachLog:
    """Every row one label changed, so that taking it back restores them instead of deciding again.

    A trigger that only this connection has notes what each span was and what it
    became. Whatever the daemon writes meanwhile is not in it.
    """

    COLUMNS = ("category", "group_name", "activity", "override_group")

    def __init__(self, store: ActivityStore) -> None:
        self._conn = store.conn
        old = ", ".join(f"OLD.{c}" for c in self.COLUMNS)
        new = ", ".join(f"NEW.{c}" for c in self.COLUMNS)
        self._conn.executescript(
            f"""
            CREATE TEMP TABLE taught_spans (id INTEGER PRIMARY KEY, {", ".join("was_" + c for c in self.COLUMNS)},
                {", ".join("now_" + c for c in self.COLUMNS)});
            CREATE TEMP TRIGGER taught_span AFTER UPDATE ON main.spans WHEN ({old}) IS NOT ({new}) BEGIN
                INSERT OR IGNORE INTO taught_spans VALUES (OLD.id, {old}, {new});
                UPDATE taught_spans SET {", ".join(f"now_{c} = NEW.{c}" for c in self.COLUMNS)} WHERE id = NEW.id;
            END;
            """
        )
        self._examples = self._read_examples()

    def _read_examples(self) -> Dict[int, Tuple[Any, ...]]:
        try:
            return {row["id"]: tuple(row) for row in self._conn.execute("SELECT * FROM ml_examples")}
        except sqlite3.OperationalError:
            return {}

    def changes(self) -> Dict[str, Any]:
        size = len(self.COLUMNS)
        spans = [tuple(row) for row in self._conn.execute("SELECT * FROM taught_spans")]
        now = self._read_examples()
        return {
            "spans": [row for row in spans if row[1:size + 1] != row[size + 1:]],
            "added": [i for i in now if i not in self._examples],
            "removed": [row for i, row in self._examples.items() if i not in now],
        }

    @classmethod
    def undo(cls, store: ActivityStore, changes: Dict[str, Any]) -> int:
        """Put back the labels, and each span that still is what the label made it."""
        conn, size = store.conn, len(cls.COLUMNS)
        conn.executemany("DELETE FROM ml_examples WHERE id = ?", [(i,) for i in changes["added"]])
        for row in changes["removed"]:
            conn.execute(f"INSERT OR IGNORE INTO ml_examples VALUES ({', '.join('?' * len(row))})", row)
        restored = conn.executemany(
            f"UPDATE spans SET {', '.join(f'{c} = ?' for c in cls.COLUMNS)} WHERE id = ? AND "
            + " AND ".join(f"{c} IS ?" for c in cls.COLUMNS),
            [(*row[1:size + 1], row[0], *row[size + 1:]) for row in changes["spans"]],
        ).rowcount
        conn.commit()
        return max(0, restored)


def _query_apps(store: ActivityStore, ml: Optional[Any], cfg: Dict[str, Any], start_ts: float, end_ts: float) -> List[Dict[str, Any]]:
    """Time per app, split by label, with the pages (window titles) inside each."""
    rows = store.conn.execute(
        """
        SELECT app, title, group_name, activity, category = 'Uncategorized' AS unsorted,
            SUM(MIN(end_ts, ?) - MAX(start_ts, ?)) AS dur
        FROM spans WHERE is_afk = 0 AND end_ts > ? AND start_ts < ?
        GROUP BY app, title, group_name, activity, unsorted ORDER BY dur DESC
        """,
        (float(end_ts), float(start_ts), float(start_ts), float(end_ts)),
    )
    names = app_names()
    apps: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        app, title, seconds = row["app"], row["title"], float(row["dur"] or 0.0)
        label = (row["group_name"], settled_activity(row["activity"], row["group_name"]))
        item = apps.setdefault(app, {"seconds": 0.0, "unsorted": 0.0, "parts": {}, "pages": {}})
        # Unread counters and spinners change a title, not the page.
        key = ml.window_key(app, title) if ml is not None else title.lower()
        if key not in item["pages"] and len(item["pages"]) >= MAX_PAGES:
            key = None  # The longest come first. The many short ones left share a page that is not listed.
        page = item["pages"].setdefault(key, {"title": title if key is not None else "", "seconds": 0.0, "unsorted": 0.0, "parts": {}})
        unsorted = row["unsorted"] and not is_dashboard(app, title)
        for target in (item, page):
            target["seconds"] += seconds
            target["unsorted"] += seconds if unsorted else 0.0
            target["parts"][label] = target["parts"].get(label, 0.0) + seconds

    def top_label(parts: Dict[Tuple[str, Optional[str]], float]) -> Dict[str, Any]:
        group, activity = max(parts, key=lambda k: parts[k])
        return {"group": group, "activity": activity}

    clf = _make_classifier(cfg, ml)

    def likely(app: str, page: Dict[str, Any]) -> Optional[str]:
        """The best guess at time that is not sorted yet, for the question on Today."""
        if ml is None or page["unsorted"] < 60:
            return None
        known = ml.app_activity(app)
        if known is not None:
            return shown_activity(known, ACTIVITIES[known]) or ACTIVITIES[known]
        group = clf.decide(app, page["title"], ml_model=ml, ml_config=cfg.get("ml"))["mlGroup"]
        if group is None:
            return None
        activity, sure = ml.activity(app, page["title"], group)
        # Only the group, when naming one of its activities would be a coin toss.
        return shown_activity(activity, group) or group if sure >= ACTIVITY_SURE else group

    result = []
    for app, item in sorted(apps.items(), key=lambda kv: -kv[1]["seconds"])[:80]:
        pages = sorted(item["pages"].values(), key=lambda p: -p["seconds"])
        result.append(
            {
                "app": app,
                "name": "FocusGuard Dashboard" if all(is_dashboard(app, p["title"]) for p in pages) else names.label(app),
                "browser": is_browser(app),
                "guess": likely(app, max(pages, key=lambda p: p["unsorted"])),
                **top_label(item["parts"]),
                "taught": app_label(cfg, app) is not None,
                "seconds": int(round(item["seconds"])),
                "unsortedSec": int(round(item["unsorted"])),
                "parts": [
                    {"group": group, "activity": activity, "seconds": int(round(seconds))}
                    for (group, activity), seconds in sorted(item["parts"].items(), key=lambda kv: -kv[1])
                ],
                "pageCount": sum(1 for p in pages if p["title"]),
                "pages": [
                    {
                        "title": p["title"],
                        **top_label(p["parts"]),
                        "taught": bool(ml is not None and ml.has_user_label(app, p["title"])),
                        "private": p["title"] == PRIVATE_WINDOW_TITLE,
                        "seconds": int(round(p["seconds"])),
                        "unsortedSec": int(round(p["unsorted"])),
                        "guess": likely(app, p),
                    }
                    for p in pages[:40]
                    if p["title"]
                ],
            }
        )
    return result


def _parse_date_str(date_str: Optional[str]) -> _dt.date:
    if not date_str:
        return _dt.date.today()
    return _dt.date.fromisoformat(date_str.strip())


def _bounds_for_overview(range_name: str, anchor_date: _dt.date) -> Tuple[float, float, float, float]:
    """Return (start_ts, end_ts, day_start_ts, day_end_ts) for overview queries."""
    now = time.time()
    today = _dt.date.today()

    day_start_dt = _dt.datetime(anchor_date.year, anchor_date.month, anchor_date.day, 0, 0, 0)
    day_end_dt = day_start_dt + _dt.timedelta(days=1)
    day_start = day_start_dt.timestamp()
    day_end = min(now, day_end_dt.timestamp()) if anchor_date == today else day_end_dt.timestamp()
    day_end = max(day_start, day_end)

    if range_name == "today":
        return day_start, day_end, day_start, day_end
    if range_name == "week":
        start_dt = day_start_dt - _dt.timedelta(days=6)
        return start_dt.timestamp(), day_end, day_start, day_end
    if range_name == "month":
        start_dt = day_start_dt - _dt.timedelta(days=29)
        return start_dt.timestamp(), day_end, day_start, day_end
    raise ValueError(f"Unsupported range: {range_name!r}")


def _bounds_for_export(range_name: str) -> Tuple[float, float]:
    now = time.time()
    if range_name == "month":
        day_start, _ = local_day_bounds(now)
        start_dt = _dt.datetime.fromtimestamp(day_start) - _dt.timedelta(days=29)
        return start_dt.timestamp(), max(now, day_start)
    return range_bounds(range_name, now)


def _format_play_bank(pb: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "enabled": bool(pb.get("enabled", True)),
        "mode": str(pb.get("mode", "ratio")),
        "earnedSec": int(round(float(pb.get("earned_sec", 0.0)))),
        "usedSec": int(round(float(pb.get("used_sec", 0.0)))),
        "remainingSec": int(round(float(pb.get("remaining_sec", 0.0)))),
        "capSec": int(round(float(pb.get("cap_sec", 0.0)))),
    }


def _query_timeline(store: ActivityStore, start_ts: float, end_ts: float) -> List[Dict[str, Any]]:
    if hasattr(store, "query_timeline"):
        return store.query_timeline(start_ts, end_ts)
    rows = store._conn.execute(
        "SELECT start_ts, end_ts, app, title, category, group_name, is_afk "
        "FROM spans WHERE end_ts > ? AND start_ts < ? ORDER BY start_ts ASC",
        (float(start_ts), float(end_ts)),
    ).fetchall()
    result: List[Dict[str, Any]] = []
    for row in rows:
        s = max(float(row["start_ts"]), float(start_ts))
        e = min(float(row["end_ts"]), float(end_ts))
        if e <= s:
            continue
        result.append(
            {
                "startTs": s,
                "endTs": e,
                "durationSec": int(round(e - s)),
                "app": row["app"],
                "title": row["title"],
                "category": row["category"],
                "group": "afk" if row["is_afk"] else row["group_name"],
                "isAfk": bool(row["is_afk"]),
            }
        )
    return result


def _query_daily_series(store: ActivityStore, days: int, anchor_date: _dt.date) -> List[Dict[str, Any]]:
    if hasattr(store, "query_daily_series"):
        fn = store.query_daily_series
        try:
            sig = inspect.signature(fn)
            params = sig.parameters
            kwargs: Dict[str, Any] = {}
            if "days" in params:
                kwargs["days"] = days
            if "end_date" in params:
                kwargs["end_date"] = anchor_date.isoformat()
            elif "anchor_date" in params:
                kwargs["anchor_date"] = anchor_date
            elif "end_ts" in params:
                end_dt = _dt.datetime(anchor_date.year, anchor_date.month, anchor_date.day) + _dt.timedelta(days=1)
                kwargs["end_ts"] = min(time.time(), end_dt.timestamp()) if anchor_date == _dt.date.today() else end_dt.timestamp()
            if kwargs:
                return fn(**kwargs)
            return fn(days)
        except TypeError:
            return fn(days)

    today = _dt.date.today()
    now = time.time()
    series: List[Dict[str, Any]] = []
    for offset in range(days - 1, -1, -1):
        d = anchor_date - _dt.timedelta(days=offset)
        d_start = _dt.datetime(d.year, d.month, d.day, 0, 0, 0).timestamp()
        d_end = (_dt.datetime(d.year, d.month, d.day, 0, 0, 0) + _dt.timedelta(days=1)).timestamp()
        if d == today:
            d_end = min(now, d_end)
        summary = store.query_summary(d_start, max(d_start, d_end))
        series.append(
            {
                "date": d.isoformat(),
                "workSec": summary["workSec"],
                "playSec": summary["playSec"],
                "neutralSec": summary["neutralSec"],
                "afkSec": summary["afkSec"],
                "activeSec": summary["activeSec"],
            }
        )
    return series


def _make_ml(store: ActivityStore) -> Optional[Any]:
    if PersonalClassifier is None:
        return None
    try:
        params = list(inspect.signature(PersonalClassifier.__init__).parameters.values())[1:]
        if params and params[0].name in ("conn", "connection", "db_conn"):
            return PersonalClassifier(store._conn)
    except (ValueError, TypeError):
        pass
    return PersonalClassifier(DB_PATH)


def _make_classifier(cfg: Dict[str, Any], ml_model: Optional[Any]) -> Classifier:
    kwargs: Dict[str, Any] = {}
    try:
        params = inspect.signature(Classifier.__init__).parameters
        if "ml_model" in params:
            kwargs["ml_model"] = ml_model
        if "ml_config" in params:
            kwargs["ml_config"] = cfg.get("ml")
    except (ValueError, TypeError):
        pass
    return Classifier(cfg.get("categories", []), cfg.get("studyKeywords", []), **kwargs)


# Whole-minute settings in config["coach"] and the range each one accepts.
COACH_MINUTE_RANGES: Dict[str, Tuple[int, int]] = {
    "focusMinutes": (5, 240),
    "breakMinutes": (1, 60),
    "nudgeMinutes": (5, 240),
    "standMinutes": (15, 240),
    "driftMinutes": (1, 30),
    "driftAgainMinutes": (5, 60),
    "soundVolume": (5, 100),
}


def _validate_coach_config(coach: Any) -> Optional[str]:
    if not isinstance(coach, dict):
        return "Config 'coach' must be an object."
    for key, (low, high) in COACH_MINUTE_RANGES.items():
        if key not in coach:
            continue
        val = coach[key]
        if isinstance(val, bool) or not isinstance(val, int) or not (low <= val <= high):
            return f"Config 'coach.{key}' must be a whole number between {low} and {high}."
    for key in ("nudgeEnabled", "standEnabled", "driftEnabled", "soundEnabled"):
        if key in coach and not isinstance(coach[key], bool):
            return f"Config 'coach.{key}' must be a boolean."
    if not isinstance(coach.get("soundProfile", ""), str):
        return "Config 'coach.soundProfile' must be the name of a sound profile."
    volumes = coach.get("soundVolumes", {})
    if not isinstance(volumes, dict):
        return "Config 'coach.soundVolumes' must be an object."
    low, high = COACH_MINUTE_RANGES["soundVolume"]
    for saved in volumes.values():
        volume = saved.get("volume") if isinstance(saved, dict) else None
        if isinstance(volume, bool) or not isinstance(volume, int) or not (low <= volume <= high):
            return f"Each volume in 'coach.soundVolumes' must be a whole number between {low} and {high}."
        if not isinstance(saved.get("name"), str):
            return "Each output in 'coach.soundVolumes' must have a name."
    return None


# Settings in minutes in config["playBank"] and the most each one accepts.
PLAY_BANK_LIMITS: Dict[str, int] = {
    "earnMinutesPerWorkHour": 120,
    "dailyBasePlayMinutes": 480,
    "dailyMaxPlayMinutes": 720,
    "fixedDailyPlayMinutes": 720,
}


def _validate_new_values(data: Dict[str, Any]) -> Optional[str]:
    """Check settings that are being changed. What the file already holds is not checked here."""
    def number(value: Any, low: float, high: float) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and low <= value <= high

    def whole(value: Any, low: int, high: int) -> bool:
        return isinstance(value, int) and number(value, low, high)

    if not isinstance(data.get("enabled", True), bool):
        return "Config 'enabled' must be a boolean."
    if "afkTimeoutSeconds" in data and not whole(data["afkTimeoutSeconds"], 30, 3600):
        return "Config 'afkTimeoutSeconds' must be a whole number between 30 and 3600."
    presence = data.get("presence", {})
    if not isinstance(presence, dict):
        return "Config 'presence' must be an object."
    if not isinstance(presence.get("detectWatching", True), bool):
        return "Config 'presence.detectWatching' must be a boolean."
    if not whole(presence.get("maxWatchMinutes", 0), 0, 600):
        return "Config 'presence.maxWatchMinutes' must be a whole number between 0 and 600."

    bank = data.get("playBank", {})
    if not isinstance(bank, dict):
        return "Config 'playBank' must be an object."
    if not isinstance(bank.get("enabled", True), bool):
        return "Config 'playBank.enabled' must be a boolean."
    if bank.get("mode", "ratio") not in ("ratio", "fixed"):
        return "Config 'playBank.mode' must be ratio or fixed."
    for key, most in PLAY_BANK_LIMITS.items():
        if not number(bank.get(key, 0), 0, most):
            return f"Config 'playBank.{key}' must be a number between 0 and {most}."

    warnings = data.get("warningsMinutes", [])
    if not isinstance(warnings, list) or len(warnings) > 10 or not all(number(m, 0, 1440) for m in warnings):
        return "Config 'warningsMinutes' must be a list of up to 10 numbers between 0 and 1440."
    if not whole(data.get("limitRepeatMinutes", 0), 0, 1440):
        return "Config 'limitRepeatMinutes' must be a whole number between 0 and 1440."
    if not number(data.get("snoozeMinutes", 5), 1, 1440):
        return "Config 'snoozeMinutes' must be a number between 1 and 1440."
    if data.get("enforcementMode", "remind") not in VALID_ENFORCEMENT_MODES:
        return f"Config 'enforcementMode' must be one of: {', '.join(VALID_ENFORCEMENT_MODES)}."
    if data.get("barIcon", BAR_ICONS[0]) not in BAR_ICONS:
        return f"Config 'barIcon' must be one of: {', '.join(BAR_ICONS)}."
    return None


def _validate_config_payload(data: Any, saved: Any = None) -> Optional[str]:
    """Check a whole config. Odd entries in its lists must be the ones the saved config has, no more and no fewer."""
    if not isinstance(data, dict):
        return "Config payload must be a JSON object."
    sv = data.get("schemaVersion")
    if not isinstance(sv, int) or isinstance(sv, bool):
        return "Config 'schemaVersion' must be an integer."
    for key in CHECKED_LISTS:
        if key not in data or odd_entries(data, key) != odd_entries(saved, key):
            return f"Config '{key}' must be a list of objects, with anything else in it left as it is in the file."
    pb = data.get("playBank")
    if not isinstance(pb, dict):
        return "Config 'playBank' must be an object."
    sk = data.get("studyKeywords")
    if not isinstance(sk, list) or not all(isinstance(k, str) for k in sk):
        return "Config 'studyKeywords' must be a list of strings."
    if "minDwellSeconds" in data:
        md = data.get("minDwellSeconds")
        if isinstance(md, bool) or not isinstance(md, (int, float)):
            return "Config 'minDwellSeconds' must be a number between 0 and 60."
        if not (0.0 <= float(md) <= 60.0):
            return "Config 'minDwellSeconds' must be between 0 and 60."
    if "privacy" in data:
        priv = data.get("privacy")
        if not isinstance(priv, dict):
            return "Config 'privacy' must be an object."
        if "redactPrivateWindows" in priv and not isinstance(priv.get("redactPrivateWindows"), bool):
            return "Config 'privacy.redactPrivateWindows' must be a boolean."
    if "coach" in data:
        return _validate_coach_config(data.get("coach"))
    return None


# Lists in the config that are edited one item at a time, and what one is called.
CONFIG_LISTS = {"limits": "rule", "categories": "category", "studyKeywords": "keyword", "activities": "label"}


def _item_key(item: Any) -> str:
    """What the Dashboard calls a list item: a rule's id, a category's name, or the keyword."""
    if isinstance(item, dict):
        return str(item.get("id") or item.get("name") or "")
    return str(item)


def _check_category_activity(category: Dict[str, Any], stored: Any = None) -> None:
    """A category may name one of the activities of its own group.

    A removed one only where it already is (stored), or as the label of a whole app.
    """
    activity = category.get("activity")
    if activity in (None, ""):
        return
    name, now = normalize_activity(activity), labels()
    may_be_removed = activity == stored or str(category.get("id") or "").startswith(APP_LABEL_ID)
    if name not in (now.group if may_be_removed else now.visible):
        raise ValueError(f"A category's activity must be one of: {', '.join(now.visible)}.")
    group = normalize_group(category.get("group"))
    if now.group[name] != group:
        fitting = " or ".join(map(now.text, now.visible_in.get(str(group), ())))
        raise ValueError(
            f"The activity '{now.text(name)}' does not fit this category's group. "
            + (f"Use {fitting}." if fitting else "This group has no activities.")
        )


def _check_patterns(item: Dict[str, Any], keys: Tuple[str, ...]) -> None:
    """A pattern that does not compile would be skipped without a word."""
    for key in keys:
        try:
            re.compile(item.get(key) or "")
        except (re.error, TypeError) as exc:
            raise ValueError(f"This pattern does not work: {item.get(key)!r} ({exc}).")


def _check_list_item(list_name: str, item: Any, before: Optional[Dict[str, Any]] = None) -> None:
    noun = CONFIG_LISTS[list_name]
    if list_name == "studyKeywords":
        if not isinstance(item, str) or not item.strip():
            raise ValueError("A keyword must be some text.")
        return
    if not isinstance(item, dict) or not _item_key(item):
        raise ValueError(f"A {noun} must be an object with a name.")
    if list_name == "categories":
        if normalize_group(item.get("group")) is None or normalize_activity(item.get("group")) is not None:
            raise ValueError("A category's group must be focus, chill, or neutral.")
        _check_category_activity(item, (before or {}).get("activity"))
        _check_patterns(item, ("appRegex", "titleRegex"))
        return
    for key, allowed in (("mode", VALID_RULE_MODES), ("action", VALID_ACTIONS), ("matchType", VALID_MATCH_TYPES)):
        if key in item and item[key] not in allowed:
            raise ValueError(f"A rule's '{key}' must be one of: {', '.join(allowed)}.")
    minutes = item.get("dailyMinutes", 0)
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or not 0 <= minutes <= 1440:
        raise ValueError("A rule's 'dailyMinutes' must be between 0 and 1440.")
    if not isinstance(item.get("schedule"), (dict, type(None))):
        raise ValueError("A rule's 'schedule' must be an object or null.")
    _check_patterns(item, ("pattern",))
    if item.get("matchType") == "group" and not any(
        rule_matches(item, "", "", "", group, activity)
        for activity, group in (*((a, labels().group[a]) for a in labels().visible), (None, "neutral"))
    ):
        raise ValueError(
            f"A group rule needs focus, chill, neutral, or an activity ({', '.join(labels().visible)}) as its pattern."
        )


def _store_category_activity(category: Dict[str, Any]) -> None:
    """Keep the activity's plain name, or no field at all when there is none."""
    name = normalize_activity(category.pop("activity", None))
    if name is not None:
        category["activity"] = name


def _apply_config_edit(config: Dict[str, Any], edit: Any) -> Optional[str]:
    """Add, update, or delete one list item in a freshly loaded config; return the id of a new label.

    edit is {"list", "op", ...} with "item" to add, or "key" (see _item_key) to
    update (with "set", the changed fields) or delete. "was" is the item as the
    page showed it; it only settles which one is meant when several share a key.
    Labels have their own operations: see edit_labels().
    """
    if not isinstance(edit, dict) or edit.get("list") not in CONFIG_LISTS:
        raise ValueError(f"An edit needs a 'list': {', '.join(CONFIG_LISTS)}.")
    list_name, op = edit["list"], edit.get("op")
    if list_name == "activities":
        return edit_labels(config, edit)
    noun = CONFIG_LISTS[list_name]
    if list_name in CHECKED_LISTS:
        items = own_list(config, list_name)
    else:
        items = config.get(list_name)
        if not isinstance(items, list):
            items = config[list_name] = []
    editable = [i for i, item in enumerate(items) if isinstance(item, dict) or list_name not in CHECKED_LISTS]

    if op == "add":
        item = edit.get("item")
        _check_list_item(list_name, item)
        if list_name == "studyKeywords" and any(_item_key(i).lower() == item.lower() for i in items):
            raise ValueError(f"The keyword '{item}' is already in the list.")
        if list_name == "limits" and any(_item_key(items[i]) == _item_key(item) for i in editable):
            raise ValueError(f"A rule with the id '{_item_key(item)}' already exists.")
        if list_name == "categories":
            _store_category_activity(item)
        items.append(item)
        return None

    if op not in ("update", "delete"):
        raise ValueError("An edit's 'op' must be add, update, or delete.")
    key = str(edit.get("key") or "")
    found = [i for i in editable if _item_key(items[i]) == key]
    if len(found) > 1:
        found = [i for i in found if items[i] == edit.get("was")][:1]
    if not found:
        name = (edit.get("was") or {}).get("name") if isinstance(edit.get("was"), dict) else None
        raise ValueError(
            f"The {noun} '{name or key}' was removed or changed somewhere else, so nothing was saved. "
            "The list now shows what is there."
        )
    if op == "delete":
        del items[found[0]]
        return None
    changed = edit.get("set")
    if not isinstance(changed, dict) or not isinstance(items[found[0]], dict):
        raise ValueError("An update needs 'set' with the changed fields.")
    if "id" in changed:
        raise ValueError("An item's 'id' cannot be changed.")
    updated = {**items[found[0]], **changed}
    if list_name == "categories" and "group" in changed and "activity" not in changed:
        if labels().group.get(normalize_activity(updated.get("activity")) or "") != normalize_group(updated["group"]):
            updated.pop("activity", None)  # It belonged to the old group.
    # Only what changed is checked, so an odd hand-written rule can still be switched off.
    if list_name == "limits":
        target = {"matchType": updated.get("matchType"), "pattern": updated.get("pattern")}
        checked = {"id": key, **changed, **(target if {"matchType", "pattern"} & set(changed) else {})}
    else:
        checked = updated
    _check_list_item(list_name, checked, items[found[0]])
    if list_name == "categories":
        _store_category_activity(updated)
    items[found[0]] = updated
    return None


def _socket_owner(local: Tuple[str, int], remote: Tuple[str, int]) -> Optional[int]:
    """The id of the user whose IPv4 TCP socket goes from local to remote, as the kernel lists it."""
    ends = [f"{struct.unpack('=I', socket.inet_aton(host))[0]:08X}:{port:04X}" for host, port in (local, remote)]
    for table, prefix in (("tcp", ""), ("tcp6", "0000000000000000FFFF0000")):  # IPv6 sockets can speak IPv4.
        try:
            with open(f"/proc/net/{table}", encoding="ascii") as fh:
                for line in fh:
                    fields = line.split()
                    if fields[1:3] == [prefix + end for end in ends]:
                        return int(fields[7])
        except OSError:
            continue
    return None


class Busy(Exception):
    """Too much is going on for one more request of this kind."""


class DashboardServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: Tuple[str, int], auto_exit: bool = True) -> None:
        self.port = server_address[1]
        self.auto_exit = auto_exit
        self._activity_lock = threading.Lock()
        self._last_activity = time.monotonic()
        self.stop_event = threading.Event()
        self._undo_lock = threading.Lock()
        self._undo: Dict[str, Dict[str, Any]] = {}
        self._open_lock = threading.Lock()
        self._open: Dict[Any, float] = {}  # Each connection, and when it is cut off.
        self.export_lock = threading.Lock()
        self.turns = threading.BoundedSemaphore(MAX_WORKING)
        super().__init__(server_address, DashboardRequestHandler)
        self.port = self.server_address[1]  # The real one when asked for port 0.

    def verify_request(self, request: Any, client_address: Tuple[str, int]) -> bool:
        """Answer this user only: any account on the computer can reach 127.0.0.1."""
        # Looked up twice if need be: the list may change while it is read.
        return any(_socket_owner(client_address, (DEFAULT_HOST, self.port)) == os.getuid() for _ in range(2))

    def process_request(self, request: Any, client_address: Tuple[str, int]) -> None:
        """Give the connection a thread of its own, unless there are too many already."""
        with self._open_lock:
            full = len(self._open) >= MAX_CONNECTIONS
            if not full:
                self._open[request] = time.monotonic() + CONNECTION_SEC
        if full:
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:  # No thread could be started.
            self._forget(request)
            raise

    def process_request_thread(self, request: Any, client_address: Tuple[str, int]) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._forget(request)

    def _forget(self, request: Any) -> None:
        with self._open_lock:
            self._open.pop(request, None)

    def allow_seconds(self, request: Any, seconds: float) -> None:
        """Give an open connection this long from now."""
        with self._open_lock:
            if request in self._open:
                self._open[request] = time.monotonic() + seconds

    def service_actions(self) -> None:
        """Cut off the connections whose time is up; serve_forever() calls this at every look."""
        now = time.monotonic()
        with self._open_lock:
            late = [request for request, until in self._open.items() if until <= now]
        for request in late:
            with contextlib.suppress(OSError):  # It may just have ended by itself.
                request.shutdown(socket.SHUT_RDWR)  # Wakes its thread, which then closes it.

    def touch(self) -> None:
        with self._activity_lock:
            self._last_activity = time.monotonic()

    def remember_undo(self, changes: Dict[str, Any]) -> Optional[str]:
        """Keep what a label changed and return the token that takes it back, if it changed anything."""
        if not any(changes.values()):
            return None
        token = secrets.token_hex(8)
        with self._undo_lock:
            self._undo[token] = changes
            while len(self._undo) > MAX_UNDO:
                del self._undo[next(iter(self._undo))]
        return token

    def take_undo(self, token: Any) -> Optional[Dict[str, Any]]:
        with self._undo_lock:
            return self._undo.pop(str(token), None)

    def idle_seconds(self) -> float:
        with self._activity_lock:
            return time.monotonic() - self._last_activity


class DashboardRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = CONNECTION_SEC
    server: DashboardServer

    def handle(self) -> None:
        """Answer one request per connection, so that none is held open between two."""
        self.answered = False
        self.until = time.monotonic() + CONNECTION_SEC
        with contextlib.suppress(ConnectionError, TimeoutError):  # The other side left, or its time is up.
            self.handle_one_request()

    @contextlib.contextmanager
    def _turn(self) -> Iterator[None]:
        """Wait for one of the few places for requests that take memory and time."""
        if not self.server.turns.acquire(timeout=TURN_WAIT_SEC):
            raise Busy("FocusGuard is busy. Try again in a moment.")
        try:
            yield
        finally:
            self.server.turns.release()

    def _store_to_read(self) -> ActivityStore:
        """The history, for no longer than the connection lasts: nobody waits for the answer after that."""
        store = ActivityStore()
        store.conn.set_progress_handler(lambda: time.monotonic() > self.until, 10_000)
        return store

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Quiet by default to avoid spamming journal/stderr
        return

    def _check_host(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        port = self.server.port
        allowed = {
            "127.0.0.1",
            f"127.0.0.1:{port}",
            "localhost",
            f"localhost:{port}",
            "[::1]",
            f"[::1]:{port}",
        }
        return host in allowed

    def _check_origin(self) -> bool:
        """A browser names the page a POST comes from; only this server's own pages may send one."""
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        port = self.server.port
        return origin.strip().lower() in {f"http://{host}:{port}" for host in ("127.0.0.1", "localhost", "[::1]")}

    def _send_head(self, status: int, length: int, content_type: str, extra_headers: Optional[Dict[str, str]] = None) -> None:
        self.answered = True
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        for k, v in {**PAGE_HEADERS, **(extra_headers or {})}.items():
            self.send_header(k, v)
        self.send_header("Connection", "close")
        self.end_headers()

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> None:
        self._send_head(status, len(body), content_type, extra_headers)
        if body:
            self.wfile.write(body)

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8", "replace")
        self._send_bytes(
            status,
            raw,
            "application/json; charset=utf-8",
            extra_headers={"Cache-Control": "no-store"},
        )

    def _send_error_json(self, status: int, message: str) -> None:
        # Part of the body may be unread. It is never taken for the next request, as handle() reads
        # only one: a site could hide one in there that looks like it comes from this computer.
        if self.answered:
            return  # Too late to say so; hanging up early shows that something is missing.
        self._send_json({"ok": False, "error": message}, status=status)

    def _read_json_body(self) -> Tuple[Optional[Any], Optional[Tuple[int, str]]]:
        if self.headers.get("Transfer-Encoding") is not None:
            return None, (HTTPStatus.LENGTH_REQUIRED, "Send the body with a Content-Length.")
        raw_len = self.headers.get("Content-Length")
        if raw_len is None or raw_len.strip() == "":
            return {}, None
        try:
            length = int(raw_len)
        except ValueError:
            return None, (HTTPStatus.BAD_REQUEST, "Invalid Content-Length header.")
        if length < 0:
            return None, (HTTPStatus.BAD_REQUEST, "Negative Content-Length header.")
        if length > MAX_BODY_BYTES:
            return None, (HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Request body exceeds 1 MB limit.")
        if length == 0:
            return {}, None
        body = self.rfile.read(length)
        try:
            return json.loads(body.decode("utf-8")), None
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return None, (HTTPStatus.BAD_REQUEST, f"Invalid JSON body: {exc}")

    def do_GET(self) -> None:  # noqa: N802
        self.server.touch()
        if not self._check_host():
            self._send_error_json(HTTPStatus.FORBIDDEN, "Forbidden Host header.")
            return

        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)

        try:
            if path in STATIC_ROUTES:
                self._serve_static(path)
                return
            if path == "/icon.svg":  # The page's own icon, in the browser's tab: the one the user chose.
                self._send_file(ASSETS_DIR / f"{bar_icon(ensure_config())}.svg", "image/svg+xml")
                return
            if path == "/api/health":
                self._send_json({"ok": True})
                return
            if path == "/api/theme":
                self._send_json(load_omarchy_theme())
                return
            if path == "/api/activities":
                ensure_config()  # Reads the labels in use, as they may have changed since.
                self._send_json(activity_list(load_omarchy_theme()))
                return
            heavy = {
                "/api/apps": lambda qs: self._handle_apps(),
                "/api/overview": self._handle_overview,
                "/api/insights": self._handle_insights,
                "/api/coach": self._handle_coach,
            }.get(path)
            if heavy is not None:
                with self._turn():
                    heavy(qs)
                return
            if path == "/api/config":
                config = ensure_config()
                if qs.get("with") == ["skipped"]:
                    self._send_json({"config": config, "skippedLimits": skipped_limits(config)})
                else:
                    self._send_json(config)
                return
            if path == "/api/sounds":
                self._send_json({
                    "profiles": focusguard_sound.profiles(),
                    "events": focusguard_sound.SOUNDS,
                    "output": focusguard_sound.current_output(),
                })
                return
            if path == "/api/export":
                self._handle_export(qs)
                return
            self._send_error_json(HTTPStatus.NOT_FOUND, f"Not found: {path}")
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
        except (ConnectionError, TimeoutError):
            raise  # Nobody to tell: see handle().
        except Busy as exc:
            self._send_error_json(HTTPStatus.SERVICE_UNAVAILABLE, str(exc))
        except Exception as exc:  # pragma: no cover - defensive API error boundary
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, f"Internal error: {exc}")

    def do_POST(self) -> None:  # noqa: N802
        self.server.touch()
        if not self._check_host():
            self._send_error_json(HTTPStatus.FORBIDDEN, "Forbidden Host header.")
            return
        if not self._check_origin():
            self._send_error_json(HTTPStatus.FORBIDDEN, "Requests from other sites are not allowed.")
            return

        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path

        try:
            body, err = self._read_json_body()
            if err is not None:
                self._send_error_json(err[0], err[1])
                return

            if path == "/api/heartbeat":
                self._send_json({"ok": True})
                return
            if path == "/api/sound":
                # Plays here rather than in the page, so it sounds like the real reminder.
                if not isinstance(body, dict):
                    raise ValueError("Body must be a JSON object.")
                name, volume, profile = body.get("name"), body.get("volume", 60), body.get("profile", "gentle")
                if not isinstance(name, str) or name not in focusguard_sound.SOUNDS:
                    raise ValueError("Unknown sound.")
                if isinstance(volume, bool) or not isinstance(volume, (int, float)):
                    raise ValueError("'volume' must be a number.")
                if not isinstance(profile, str):
                    raise ValueError("'profile' must be the name of a sound profile.")
                self._send_json({"ok": focusguard_sound.play(name, volume, profile)})
                return
            ensure_config()  # Reads the labels in use, as they may have changed since.
            heavy = {
                "/api/ml/teach": self._handle_ml_teach,
                "/api/ml/test": self._handle_ml_test,
                "/api/ml/settings": self._handle_ml_settings,
                "/api/ml/reset": lambda body: self._handle_ml_reset(),
                "/api/data/clear": self._handle_data_clear,
            }.get(path)
            if heavy is not None:
                with self._turn():
                    heavy(body)
                return
            if path == "/api/config":
                self._handle_config_save(body)
                return
            self._send_error_json(HTTPStatus.NOT_FOUND, f"Not found: {path}")
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
        except (ConnectionError, TimeoutError):
            raise  # Nobody to tell: see handle().
        except Busy as exc:
            self._send_error_json(HTTPStatus.SERVICE_UNAVAILABLE, str(exc))
        except Exception as exc:  # pragma: no cover - defensive API error boundary
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, f"Internal error: {exc}")

    def _serve_static(self, route: str) -> None:
        filename, content_type = STATIC_ROUTES[route]
        target = (WEB_DIR / filename).resolve()
        try:
            target.relative_to(WEB_DIR.resolve())
        except ValueError:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Invalid static path.")
            return
        self._send_file(target, content_type)

    def _send_file(self, target: Path, content_type: str) -> None:
        if not target.is_file():
            self._send_error_json(HTTPStatus.NOT_FOUND, f"Dashboard asset missing: {target.name}")
            return
        data = target.read_bytes()
        self._send_bytes(
            HTTPStatus.OK,
            data,
            content_type,
            extra_headers={"Cache-Control": "no-cache"},
        )

    def _handle_overview(self, qs: Dict[str, List[str]]) -> None:
        range_name = (qs.get("range", ["today"])[0] or "today").strip().lower()
        if range_name not in ("today", "week", "month"):
            raise ValueError("Invalid 'range' parameter; expected today, week, or month.")
        date_param = qs.get("date", [None])[0]
        anchor_date = _parse_date_str(date_param)

        start_ts, end_ts, day_start, day_end = _bounds_for_overview(range_name, anchor_date)
        cfg = ensure_config()
        daily_days = 30 if range_name == "month" else 7
        names = app_names(fresh=True)

        with self._store_to_read() as store:
            ml = _make_ml(store)
            summary = store.query_summary(start_ts, end_ts)
            day_summary = summary if range_name == "today" else store.query_summary(day_start, day_end)
            pb = PlayBank.compute(day_summary["workSec"], day_summary["playSec"], cfg)
            categories = store.query_categories(start_ts, end_ts)
            apps = _query_apps(store, ml, cfg, start_ts, end_ts)
            # The timeline draws one day, whatever range the totals cover.
            timeline = _query_timeline(store, day_start, day_end)
            daily = _query_daily_series(store, daily_days, anchor_date)
            streaks = store.query_insights(days=1 if range_name == "today" else daily_days, now_ts=max(day_start, day_end - 1))["streaks"]
            first = store.conn.execute("SELECT MIN(start_ts) FROM spans").fetchone()[0]
        for span in timeline:
            span["name"] = names.label(span["app"])

        self._send_json(
            {
                "range": range_name,
                "date": anchor_date.isoformat(),
                "firstDate": _dt.date.fromtimestamp(first).isoformat() if first else None,
                "summary": summary,
                "playBank": _format_play_bank(pb),
                "categories": categories,
                "apps": apps,
                "timeline": timeline,
                "daily": daily,
                "streaks": streaks,
            }
        )

    def _handle_apps(self) -> None:
        """Every app seen lately, to choose from when making a rule, and the apps the user labelled."""
        cfg = ensure_config()
        names = app_names()
        with self._store_to_read() as store:
            seen = [r[0] for r in store.conn.execute(
                "SELECT app FROM spans WHERE is_afk = 0 AND app != '' GROUP BY app ORDER BY SUM(end_ts - start_ts) DESC LIMIT 200"
            )]
        # A labelled app stays on the list when its history is gone, or its label could not be found again.
        known = {app.strip().lower() for app in seen}
        for category in objects_in(cfg.get("categories")):
            key = str(category.get("id") or "")
            if key.startswith(APP_LABEL_ID) and key.removeprefix(APP_LABEL_ID) not in known:
                seen.append(str(category.get("app") or key.removeprefix(APP_LABEL_ID)))
        self._send_json({"apps": [
            {"app": app, "name": names.label(app), "browser": is_browser(app), "label": app_label(cfg, app)} for app in seen
        ]})

    @staticmethod
    def _days_param(qs: Dict[str, List[str]]) -> int:
        raw_days = qs.get("days", ["14"])[0]
        try:
            return max(1, min(365, int(raw_days)))
        except ValueError:
            raise ValueError("Invalid 'days' parameter; expected integer.")

    def _handle_coach(self, qs: Dict[str, List[str]]) -> None:
        days = self._days_param(qs)
        with self._store_to_read() as store:
            result = store.query_coach(days)
        self._send_json(result)

    def _handle_insights(self, qs: Dict[str, List[str]]) -> None:
        days = self._days_param(qs)

        cfg = ensure_config()
        ml_cfg = cfg.get("ml") if isinstance(cfg.get("ml"), dict) else None

        with self._store_to_read() as store:
            ml = _make_ml(store)
            if hasattr(store, "query_insights"):
                result = store.query_insights(
                    days=days, ml_model=ml, ml_config=ml_cfg, classifier=_make_classifier(cfg, ml)
                )
            else:
                result = {
                    "days": days,
                    "ml": ml.stats() if ml is not None else None,
                    "suggestions": [],
                }
        if "reviewQueue" in result:
            result["reviewQueue"] = [q for q in result["reviewQueue"] if not is_dashboard(q["app"], q["title"])]
        for item in (*result.get("distractionTriggers", []), *result.get("reviewQueue", [])):
            item["name"] = app_names().label(item["app"])
            item["browser"] = is_browser(item["app"])
        self._send_json(result)

    def _handle_ml_teach(self, body: Any) -> None:
        if not isinstance(body, dict):
            raise ValueError("Body must be a JSON object.")

        app = str(body.get("app") or "").strip()
        title = str(body.get("title") or "").strip()
        if not app and not title:
            raise ValueError("At least one of 'app' or 'title' is required.")
        if title == PRIVATE_WINDOW_TITLE:
            raise ValueError("Private windows are never learned from.")

        scope = body.get("scope", "title")
        if scope not in ("title", "app"):
            raise ValueError("Invalid 'scope'; expected title or app.")
        # "auto" takes the user's label back. An activity says more than its group, so it is kept as it is.
        forget = body.get("label") == "auto"
        # Taking a label back may bring back one that has been removed since.
        again = normalize_activity(body.get("label")) if "undo" in body else None
        label = None if forget else again or read_label(body.get("label"))
        if label is None and not forget:
            raise ValueError(f"Invalid 'label'; expected {', '.join(labels().visible)}, neutral, focus, chill, or auto.")
        relabel_history = body.get("relabelHistory", True) is not False
        if "undo" in body:
            changes = self.server.take_undo(body["undo"])
            if changes is not None:
                self._undo_teach(app, changes)
                return
            # This server no longer knows what the label changed (it was started
            # again), so only the label goes back and past time stays as it is.
            relabel_history = False
        if scope == "app":
            self._teach_app(app, label, relabel_history)
            return

        now_dt = _dt.datetime.now()
        hour = int(body.get("hour", now_dt.hour)) % 24
        dow = int(body.get("dow", now_dt.weekday())) % 7

        with ActivityStore() as store:
            ml = _make_ml(store)
            if ml is None:
                self._send_error_json(HTTPStatus.SERVICE_UNAVAILABLE, "Personal ML module is unavailable.")
                return

            log = TeachLog(store)
            key = ml.window_key(app, title)
            previous = None
            for row in store.conn.execute("SELECT app, title, label, activity FROM ml_examples ORDER BY id DESC"):
                if ml.window_key(row["app"], row["title"]) == key:
                    previous = normalize_activity(row["activity"]) or normalize_group(row["label"])
                    break
            if forget:
                ml.forget(app, title)
            else:
                ml.train_example(app, title, label, hour, dow, source="user")

            relabeled = 0
            if relabel_history:
                cfg = ensure_config()
                clf = _make_classifier(cfg, ml)
                # The same page under other unread counters or spinners moves with it.
                same = {row[0] for row in store.conn.execute("SELECT DISTINCT title FROM spans WHERE app = ? AND is_afk = 0", (app,))
                        if ml.window_key(app, row[0]) == key} | {title}
                if forget:
                    # Labelled while guessing was off, time is marked by hand and would be skipped.
                    store.conn.executemany(
                        "UPDATE spans SET override_group = NULL WHERE app = ? AND title = ? AND category NOT LIKE '% Session'",
                        [(app, t) for t in same],
                    )
                    relabeled += sum(store.rescore_uncertain(clf, ml, cfg.get("ml"), 0.0, (app, t)) for t in same)
                else:
                    decision = clf.decide(app, title, ml_model=ml, ml_config=cfg.get("ml"))
                    kept = decision["category"] if decision["source"] == "taught" else None
                    relabeled += sum(store.relabel_events(app, t, label, kept, decision["activity"]) for t in same)
                relabeled += store.rescore_uncertain(clf, ml, cfg.get("ml"), store.rescore_from(now_dt.timestamp()))
            stats = ml.stats()
            undo = self.server.remember_undo(log.changes())

        self._send_json({"ok": True, "relabeled": relabeled, "previous": previous, "undo": undo, "ml": stats})

    def _undo_teach(self, app: str, changes: Dict[str, Any]) -> None:
        """Take one label back: exactly what it changed, and nothing decided again."""
        if "rule" in changes:
            before, after = changes["rule"]
            with config_lock():
                cfg = ensure_config()
                # Labelled again since? Then that later label stays.
                if _app_rule(cfg, app) == after:
                    key = APP_LABEL_ID + app.lower()
                    own_list(cfg, "categories")
                    cfg["categories"] = [c for c in cfg["categories"] if not (isinstance(c, dict) and c.get("id") == key)]
                    if before is not None:
                        cfg["categories"].append(before)
                    save_config(cfg)
        with ActivityStore() as store:
            restored = TeachLog.undo(store, changes)
            ml = _make_ml(store)
            stats = ml.stats() if ml is not None else None
        self._send_json({"ok": True, "relabeled": restored, "previous": None, "undo": None, "ml": stats})

    def _teach_app(self, app: str, label: Optional[str], relabel_history: bool = True) -> None:
        """One label for all of an app, from now on and for its past time.

        It is saved as an app rule, because a word vote could still lose to a
        title. Pages the user labelled one by one keep their own label.
        """
        if not app:
            raise ValueError("'app' is required to label a whole app.")
        if is_browser(app):
            raise ValueError("A browser shows many different pages, so label the page instead.")
        with ActivityStore() as store:
            ml = _make_ml(store)
            is_game = ml is not None and ml.known_game(app)
        with config_lock():
            cfg = ensure_config()
            rule = _app_rule(cfg, app)
            # The raw label, as the page only sends it back to undo this.
            previous = None if rule is None else normalize_activity(rule.get("activity")) or normalize_group(rule.get("group"))
            _set_app_label(cfg, app, label, is_game)
            new_rule = _app_rule(cfg, app)
            save_config(cfg)

        relabeled = kept = 0
        with ActivityStore() as store:
            ml = _make_ml(store)
            clf = _make_classifier(cfg, ml)
            log = TeachLog(store)
            for (title,) in store.conn.execute("SELECT DISTINCT title FROM spans WHERE app = ? AND is_afk = 0", (app,)).fetchall():
                if relabel_history:
                    relabeled += store.rescore_uncertain(clf, ml, cfg.get("ml"), 0.0, (app, title))
                kept += int(bool(title) and ml is not None and ml.has_user_label(app, title))
            stats = ml.stats() if ml is not None else None
            changes = log.changes()
        if rule != new_rule:
            changes["rule"] = (rule, new_rule)
        undo = self.server.remember_undo(changes)
        self._send_json(
            {"ok": True, "relabeled": relabeled, "previous": previous, "keptPages": kept, "undo": undo, "ml": stats}
        )

    def _handle_ml_test(self, body: Any) -> None:
        if not isinstance(body, dict):
            raise ValueError("Body must be a JSON object.")

        app = str(body.get("app") or "")
        title = str(body.get("title") or "")

        cfg = ensure_config()
        with ActivityStore() as store:
            ml = _make_ml(store)
            clf = _make_classifier(cfg, ml)

            decision = clf.decide(app, title, ml_model=ml, ml_config=cfg.get("ml"))
        self._send_json({**decision, "activity": shown_activity(decision["activity"], decision["group"])})

    def _handle_ml_settings(self, body: Any) -> None:
        if not isinstance(body, dict):
            raise ValueError("Body must be a JSON object.")

        changed: Dict[str, Any] = {}
        if "enabled" in body:
            if not isinstance(body["enabled"], bool):
                raise ValueError("'enabled' must be a boolean.")
            changed["enabled"] = body["enabled"]

        if "confidenceThreshold" in body:
            val = body["confidenceThreshold"]
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not (0.0 <= val <= 1.0):
                raise ValueError("'confidenceThreshold' must be between 0.0 and 1.0.")
            changed["confidenceThreshold"] = round(float(val), 4)

        with config_lock():
            cfg = ensure_config()
            ml_cfg = {**(cfg.get("ml") if isinstance(cfg.get("ml"), dict) else {}), **changed}
            cfg["ml"] = ml_cfg
            save_config(cfg)
        self._send_json({"ok": True, "ml": ml_cfg})

    def _handle_ml_reset(self) -> None:
        with ActivityStore() as store:
            ml = _make_ml(store)
            if ml is None:
                self._send_error_json(HTTPStatus.SERVICE_UNAVAILABLE, "Personal ML module is unavailable.")
                return
            _forget_labels(ml)
            stats = ml.stats()
        self._send_json({"ok": True, "ml": stats})

    def _handle_data_clear(self, body: Any) -> None:
        if not isinstance(body, dict):
            raise ValueError("Body must be a JSON object.")
        target = str(body.get("target") or "").strip().lower()
        if target not in ("today", "history", "model", "all"):
            raise ValueError("Invalid 'target'; expected today, history, model, or all.")

        deleted_spans = 0
        with ActivityStore() as store:
            ml = _make_ml(store)
            if target in ("model", "all") and ml is None:
                self._send_error_json(HTTPStatus.SERVICE_UNAVAILABLE, "Personal ML module is unavailable.")
                return
            if target == "today":
                deleted_spans = store.clear_history("today")
            elif target == "history":
                deleted_spans = store.clear_history("all")
            elif target == "model":
                _forget_labels(ml)
            elif target == "all":
                deleted_spans = store.clear_history("all")
                _forget_labels(ml)
            ml_stats = ml.stats() if ml is not None else None

        self._send_json(
            {
                "ok": True,
                "target": target,
                "deletedSpans": int(deleted_spans),
                "ml": ml_stats,
            }
        )

    def _handle_config_save(self, body: Any) -> None:
        # {"changes": {...}} holds only the settings that were edited, and
        # {"edit": {...}} one list item, so whatever changed elsewhere since the
        # page opened (the popup, another window) survives.
        new_label = None
        with config_lock():
            in_file = ensure_config()
            if isinstance(body, dict) and ("changes" in body or "edit" in body):
                changes = body.get("changes", {})
                if not isinstance(changes, dict):
                    raise ValueError("'changes' must be an object.")
                # Only new values are checked, so an odd hand-written one does not stop other saves.
                err_msg = _validate_new_values(changes)
                if err_msg is not None:
                    raise ValueError(err_msg)
                config = ensure_config()
                for key, value in changes.items():
                    if key in CONFIG_LISTS:
                        raise ValueError(f"'{key}' is edited one item at a time. Reload the Dashboard and try again.")
                    # Only a new choice is checked: a saved profile may have lost its folder since.
                    if key == "coach" and isinstance(value, dict) and "soundProfile" in value:
                        if value["soundProfile"] not in [p["id"] for p in focusguard_sound.profiles()]:
                            raise ValueError("This sound profile was not found. Press Refresh to see the ones you have.")
                    if isinstance(value, dict) and isinstance(config.get(key), dict):
                        # One output's volume is sent at a time; the others stay.
                        volumes, saved = value.get("soundVolumes"), config[key].get("soundVolumes")
                        if key == "coach" and isinstance(volumes, dict) and isinstance(saved, dict):
                            value = {**value, "soundVolumes": {**saved, **volumes}}
                        config[key] = {**config[key], **value}
                    else:
                        config[key] = value
                if "edit" in body:
                    new_label = _apply_config_edit(config, body["edit"])
                body = config
            elif isinstance(body, dict):
                err_msg = _validate_new_values(body)
                if err_msg is not None:
                    raise ValueError(err_msg)
                use_labels(body)
                for category in objects_in(body.get("categories")):
                    _check_category_activity(category, category.get("activity"))
            err_msg = _validate_config_payload(body, in_file)
            if err_msg is not None:
                raise ValueError(err_msg)
            save_config(body)
        self._send_json({"ok": True, "config": body, "skippedLimits": skipped_limits(body), **({"activity": {"id": new_label}} if new_label else {})})

    def _handle_export(self, qs: Dict[str, List[str]]) -> None:
        fmt = (qs.get("format", ["aw-json"])[0] or "aw-json").strip().lower()
        if fmt not in ("aw-json", "csv"):
            raise ValueError("Invalid 'format'; expected aw-json or csv.")
        range_name = (qs.get("range", ["today"])[0] or "today").strip().lower()
        if range_name not in ("today", "week", "month", "all"):
            raise ValueError("Invalid 'range'; expected today, week, month, or all.")

        ensure_config()  # Reads the names of the user's labels.
        start_ts, end_ts = _bounds_for_export(range_name)
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        ext = "json" if fmt == "aw-json" else "csv"
        filename = f"focusguard-{range_name}-{stamp}.{ext}"
        content_type = "application/json; charset=utf-8" if fmt == "aw-json" else "text/csv; charset=utf-8"

        if not self.server.export_lock.acquire(timeout=EXPORT_WAIT_SEC):
            raise Busy("Another export is still being made. Try again in a moment.")
        try:
            self.server.allow_seconds(self.connection, EXPORT_SEC)
            self.until = time.monotonic() + EXPORT_SEC
            # A file without a name, beside the history: on disk, private, and gone by itself.
            with self._store_to_read() as store, tempfile.TemporaryFile(dir=store.db_path.parent) as spool:
                text = io.TextIOWrapper(spool, encoding="utf-8", newline="")
                if fmt == "aw-json":
                    store.write_aw_json(start_ts, end_ts, text)
                else:
                    store.write_csv(start_ts, end_ts, text)
                text.detach()  # Writes the rest, and leaves the file open.
                length = spool.tell()
                spool.seek(0)
                self._send_head(
                    HTTPStatus.OK,
                    length,
                    content_type,
                    {"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"},
                )
                while part := spool.read(EXPORT_PART_BYTES):
                    self.server.touch()  # A download goes on when the page is closed.
                    self.wfile.write(part)
        finally:
            self.server.export_lock.release()


def _health_check(port: int, timeout: float = 0.4) -> bool:
    """Whether this user's Dashboard answers there. Somebody else's program may have taken the port."""
    if _socket_owner((DEFAULT_HOST, port), ("0.0.0.0", 0)) != os.getuid():
        return False
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # Never through a proxy.
    try:
        with opener.open(f"http://{DEFAULT_HOST}:{port}/api/health", timeout=timeout) as resp:
            return json.loads(resp.read(1024)) == {"ok": True}
    except (OSError, ValueError, HTTPException):
        return False


def _launch_webapp_window(url: str) -> None:
    """Open the dashboard URL as a standalone webapp window."""
    omarchy_launcher = shutil.which("omarchy-launch-webapp")
    if omarchy_launcher:
        subprocess.Popen(
            [omarchy_launcher, url],
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return

    for browser in (
        "brave",
        "brave-browser",
        "chromium",
        "chromium-browser",
        "google-chrome",
        "google-chrome-stable",
        "vivaldi",
        "microsoft-edge",
    ):
        exe = shutil.which(browser)
        if exe:
            subprocess.Popen(
                [exe, f"--app={url}"],
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return

    xdg_open = shutil.which("xdg-open")
    if xdg_open:
        subprocess.Popen(
            [xdg_open, url],
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return

    print(f"FocusGuard Dashboard running at {url}", file=sys.stderr)


def run_launch(port: int, no_auto_exit: bool = False) -> int:
    url = f"http://{DEFAULT_HOST}:{port}"
    if not _health_check(port, timeout=0.4):
        cmd = [sys.executable, str(Path(__file__).resolve()), "--serve", "--port", str(port)]
        if no_auto_exit:
            cmd.append("--no-auto-exit")
        subprocess.Popen(
            cmd,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 3.0
        ready = False
        while time.monotonic() < deadline:
            if _health_check(port, timeout=0.3):
                ready = True
                break
            time.sleep(0.1)
        if not ready:
            print(f"Failed to start FocusGuard Dashboard server on {url}", file=sys.stderr)
            return 1

    _launch_webapp_window(url)
    return 0


def run_serve(port: int, no_auto_exit: bool = False) -> int:
    try:
        server = DashboardServer((DEFAULT_HOST, port), auto_exit=not no_auto_exit)
    except OSError as exc:
        # Another instance is already listening on this port
        if _health_check(port, timeout=0.4):
            return 0
        print(f"Could not bind {DEFAULT_HOST}:{port}: {exc}", file=sys.stderr)
        return 1

    def _shutdown_async() -> None:
        server.stop_event.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    def _handle_signal(_signum: int, _frame: Any) -> None:
        _shutdown_async()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    if not no_auto_exit:
        def _watchdog() -> None:
            while not server.stop_event.wait(WATCHDOG_POLL_SEC):
                if server.idle_seconds() > IDLE_TIMEOUT_SEC:
                    server.stop_event.set()
                    server.shutdown()
                    return

        threading.Thread(target=_watchdog, name="focusguard-watchdog", daemon=True).start()

    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.stop_event.set()
        server.server_close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="focusguard-dashboard",
        description="On-demand local HTTP server and webapp launcher for FocusGuard Dashboard",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--launch", action="store_true", help="Ensure server is running and open webapp window")
    mode.add_argument("--serve", action="store_true", help="Run the local HTTP server")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"TCP port (default: {DEFAULT_PORT})")
    parser.add_argument(
        "--no-auto-exit",
        action="store_true",
        help="Disable automatic shutdown after 45s of inactivity",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.serve:
        return run_serve(args.port, no_auto_exit=args.no_auto_exit)
    return run_launch(args.port, no_auto_exit=args.no_auto_exit)


if __name__ == "__main__":
    raise SystemExit(main())
