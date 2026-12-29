"""Core library for FocusGuard (abdo.focusguard).

Pure Python 3 standard library implementation providing:
- Configuration loading/saving with automatic default bootstrap
- SQLite (WAL) activity span storage, merging, querying, and exports
- Regex-based ActivityWatch-style window classifier
- Leisure Bank calculation (ratio and fixed modes)
- Schedule evaluation (including overnight windows)
- Limit evaluation with exact next-wakeup computation for zero-polling sleep
"""

from __future__ import annotations

import csv
import datetime as _dt
import json
import os
import re
import shutil
import socket
import sqlite3
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple, Union


CONFIG_DIR = Path.home() / ".config" / "focusguard"
CONFIG_PATH = CONFIG_DIR / "config.json"
DATA_DIR = Path.home() / ".local" / "share" / "focusguard"
DB_PATH = DATA_DIR / "activity.db"
EXPORTS_DIR = DATA_DIR / "exports"
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "default-config.json"

VALID_GROUPS = ("work", "play", "neutral")
GROUP_ALIASES = {"focus": "work", "productivity": "work", "leisure": "play"}

# Category prefixes used before 1.3.0, and what they are called now.
LEGACY_CATEGORY_PREFIXES = (("Productivity > ", "Focus > "), ("Play > ", "Leisure > "))
VALID_ENFORCEMENT_MODES = ("enforce", "remind")
VALID_RULE_MODES = ("remind", "timer", "block")
VALID_MATCH_TYPES = ("app", "title", "category")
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
    """Redact title to PRIVATE_WINDOW_TITLE when private-window redaction is enabled."""
    priv = (config or {}).get("privacy")
    redact_enabled = True if not isinstance(priv, dict) else bool(priv.get("redactPrivateWindows", True))
    if redact_enabled and is_private_window(app, title):
        return PRIVATE_WINDOW_TITLE, True
    return title, False


def normalize_group(group: Optional[str]) -> Optional[str]:
    """Normalize a group name or alias (e.g. 'productivity' -> 'work')."""
    if group is None:
        return None
    norm = str(group).strip().lower()
    norm = GROUP_ALIASES.get(norm, norm)
    return norm if norm in VALID_GROUPS else None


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
    """Rename pre-1.3.0 category names, and the rules that match them, in place."""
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
    if not migrating and isinstance(categories, list):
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


def ensure_config(
    config_path: Optional[Path] = None,
    default_config_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Ensure config file exists (copying default-config.json if missing) and return parsed dict."""
    cfg_path = Path(config_path) if config_path else CONFIG_PATH
    def_path = Path(default_config_path) if default_config_path else DEFAULT_CONFIG_PATH

    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    if not cfg_path.exists():
        shutil.copyfile(def_path, cfg_path)

    defaults = load_default_config(def_path)
    try:
        with cfg_path.open("r", encoding="utf-8") as fh:
            user_cfg = json.load(fh)
        if not isinstance(user_cfg, dict):
            user_cfg = {}
    except (OSError, json.JSONDecodeError):
        user_cfg = {}

    if rename_legacy_categories(user_cfg):
        try:
            save_config(user_cfg, cfg_path)
        except OSError:
            pass  # Read-only config: the new names still apply in memory.

    merged = dict(defaults)
    merged.setdefault("minDwellSeconds", 3)
    merged.update(user_cfg)
    for key in ("categories", "limits"):
        if not isinstance(merged.get(key), list):
            merged[key] = defaults.get(key) or []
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
    if isinstance(defaults.get("privacy"), dict):
        priv_cfg = dict(defaults["privacy"])
        if isinstance(user_cfg.get("privacy"), dict):
            priv_cfg.update(user_cfg["privacy"])
        merged["privacy"] = priv_cfg
    return merged


def save_config(config: Dict[str, Any], config_path: Optional[Path] = None) -> None:
    """Atomically write configuration JSON to disk."""
    cfg_path = Path(config_path) if config_path else CONFIG_PATH
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cfg_path.with_suffix(cfg_path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as fh:
        json.dump(config, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp_path, cfg_path)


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


def _compile_regex(pattern: Optional[str], flags: int = 0) -> Optional[re.Pattern[str]]:
    if not pattern:
        return None
    try:
        return re.compile(pattern, flags)
    except re.error:
        return None


def rule_matches(rule: Dict[str, Any], app: str, title: str, category: str) -> bool:
    """Return True if the given limit rule matches (app, title, category)."""
    pattern = rule.get("pattern") or ""
    if not pattern:
        return False
    match_type = rule.get("matchType", "category")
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


def ai_category_for_group(group: str) -> str:
    """Return canonical AI Learned category name for a normalized group."""
    norm = normalize_group(group) or "neutral"
    if norm == "work":
        return "Focus > AI Learned"
    if norm == "play":
        return "Leisure > AI Learned"
    return "Neutral > AI Learned"


_BROWSER_APP_RE = re.compile(
    r"(?i)(firefox|brave|chromium|chrome|zen|vivaldi|librewolf|edge|helium|epiphany|qutebrowser|waterfox|opera)"
)
_AMBIGUOUS_CATEGORIES = frozenset({"Leisure > Video", "Leisure > Social", "Uncategorized"})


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
        sorted_cats = sorted(
            categories,
            key=lambda c: int(c.get("priority", 0)),
            reverse=True,
        )
        self._rules: List[
            Tuple[str, str, Optional[re.Pattern[str]], Optional[re.Pattern[str]], bool, bool]
        ] = []
        for cat in sorted_cats:
            name = str(cat.get("name") or "Uncategorized")
            group = normalize_group(cat.get("group")) or "neutral"
            app_re = _compile_regex(cat.get("appRegex"))
            title_re = _compile_regex(cat.get("titleRegex"))
            match_all = bool(cat.get("matchAll", False))
            ambiguous = bool(cat.get("ambiguous", False))
            if app_re is None and title_re is None:
                continue
            self._rules.append((name, group, app_re, title_re, match_all, ambiguous))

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
        app_s = app or ""
        title_s = title or ""
        norm_override = normalize_group(override_group)

        # (0) Redacted private/incognito windows never consult rules or ML
        if title_s == PRIVATE_WINDOW_TITLE:
            if norm_override is not None:
                return "Private Browsing", norm_override, "override", None, 0.0
            return "Private Browsing", "neutral", "privacy", None, 0.0

        # (2) Study keywords
        keyword_matched = False
        if self._study_keywords and title_s:
            title_lower = title_s.lower()
            for kw in self._study_keywords:
                if kw in title_lower:
                    keyword_matched = True
                    break

        if keyword_matched:
            if norm_override is not None:
                return "Focus > Study & Research", norm_override, "override", None, 0.0
            return "Focus > Study & Research", "work", "keyword", None, 0.0

        first_any: Optional[Tuple[str, str]] = None
        first_non_ambig: Optional[Tuple[str, str]] = None
        first_ambig: Optional[Tuple[str, str]] = None

        for name, group, app_re, title_re, match_all, ambiguous in self._rules:
            app_ok = bool(app_re.search(app_s)) if app_re is not None else False
            title_ok = bool(title_re.search(title_s)) if title_re is not None else False

            if app_re is not None and title_re is not None:
                matched = (app_ok and title_ok) if match_all else (app_ok or title_ok)
            elif app_re is not None:
                matched = app_ok
            else:
                matched = title_ok

            if not matched:
                continue
            if first_any is None:
                first_any = (name, group)
            if ambiguous:
                if first_ambig is None:
                    first_ambig = (name, group)
            else:
                if first_non_ambig is None:
                    first_non_ambig = (name, group)
                    if norm_override is None:
                        break

        # (1) Explicit override preserves matched category name
        if norm_override is not None:
            cat_name = first_any[0] if first_any is not None else "Uncategorized"
            return cat_name, norm_override, "override", None, 0.0

        # (3) Non-ambiguous regex categories
        if first_non_ambig is not None:
            return first_non_ambig[0], first_non_ambig[1], "rule", None, 0.0

        # (4) Personal ML classifier when enabled and confident
        ml_group: Optional[str] = None
        ml_conf: float = 0.0
        ml_cfg = ml_config if isinstance(ml_config, dict) else {}
        ml_enabled = bool(ml_cfg.get("enabled", True))
        threshold = float(ml_cfg.get("confidenceThreshold", 0.72))
        min_ex = ml_cfg.get("minExamples")

        if ml_model is not None and ml_enabled:
            try:
                pred_lbl, pred_conf, _probs = ml_model.predict(
                    app_s,
                    title_s,
                    hour=hour,
                    dow=dow,
                    min_examples=min_ex,
                )
            except TypeError:
                pred_lbl, pred_conf, _probs = ml_model.predict(
                    app_s, title_s, hour=hour, dow=dow
                )
            ml_group = pred_lbl
            ml_conf = float(pred_conf or 0.0)
            if ml_group is not None and ml_conf >= threshold:
                return ai_category_for_group(ml_group), ml_group, "ml", ml_group, ml_conf

        # (5) Ambiguous regex categories (e.g. Leisure > Video, Leisure > Social)
        if first_ambig is not None:
            return first_ambig[0], first_ambig[1], "rule", ml_group, ml_conf

        # (6) Fallback
        return "Uncategorized", "neutral", "default", ml_group, ml_conf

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
    """Computes daily Leisure Bank allowance in ratio or fixed mode."""

    @staticmethod
    def compute(work_sec: float, play_sec: float, config: Dict[str, Any]) -> Dict[str, Any]:
        pb = config.get("playBank") or {}
        enabled = bool(pb.get("enabled", True))
        mode = str(pb.get("mode", "ratio"))
        cap_sec = max(0.0, float(pb.get("dailyMaxPlayMinutes", 120)) * 60.0)
        work = max(0.0, float(work_sec))
        used = max(0.0, float(play_sec))

        if mode == "fixed":
            earned_sec = max(0.0, float(pb.get("fixedDailyPlayMinutes", 60)) * 60.0)
            effective_cap = earned_sec
        else:
            base_sec = max(0.0, float(pb.get("dailyBasePlayMinutes", 15)) * 60.0)
            earn_per_hour_min = max(0.0, float(pb.get("earnMinutesPerWorkHour", 20)))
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
    ) -> Dict[str, Any]:
        """Evaluate rules and return structured decision dict."""
        now_ts = now_dt.timestamp()
        snoozed_map = snoozed_until_map or {}
        warn_thresholds_sec = sorted(
            {float(m) * 60.0 for m in (warnings_minutes if warnings_minutes is not None else [5, 1]) if float(m) > 0},
            reverse=True,
        )
        max_warn_sec = warn_thresholds_sec[0] if warn_thresholds_sec else 0.0

        best: Optional[Dict[str, Any]] = None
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
            if not rule_matches(rule, app, title, category):
                continue
            if not is_in_schedule(rule.get("schedule"), now_dt):
                continue

            rule_id = str(rule.get("id") or "")
            rule_name = str(rule.get("name") or rule_id or "Limit")
            mode = str(rule.get("mode") or "remind")
            action = str(rule.get("action") or "notify")
            snoozed_until = float(snoozed_map.get(rule_id, 0.0))
            is_snoozed = snoozed_until > now_ts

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
                    should_close = (enforcement_mode == "enforce") and (action == "close")
                    cand = {
                        "status": "blocked",
                        "should_close": should_close,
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
                        should_close = (
                            (enforcement_mode == "enforce")
                            and (mode == "timer")
                            and (action == "close")
                        )
                        cand = {
                            "status": "exceeded",
                            "should_close": should_close,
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

            if best is None:
                best = cand
            else:
                cand_key = (
                    cls._SEVERITY[cand["status"]],
                    1 if cand["should_close"] else 0,
                    -(cand["remaining_sec"] if cand["remaining_sec"] is not None else float("inf")),
                )
                best_key = (
                    cls._SEVERITY[best["status"]],
                    1 if best["should_close"] else 0,
                    -(best["remaining_sec"] if best["remaining_sec"] is not None else float("inf")),
                )
                if cand_key > best_key:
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
            }

        best["next_wakeup_sec"] = min_wakeup
        return best


class ActivityStore:
    """SQLite (WAL) activity span store."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute("PRAGMA busy_timeout=5000;")
        self._init_schema()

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
                override_group TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_spans_time ON spans(start_ts, end_ts);
            CREATE INDEX IF NOT EXISTS idx_spans_end ON spans(end_ts);
            """
        )
        if self._conn.execute("PRAGMA user_version;").fetchone()[0] < 1:
            for old, new in LEGACY_CATEGORY_PREFIXES:
                self._conn.execute(
                    "UPDATE spans SET category = ? || substr(category, ?) WHERE substr(category, 1, ?) = ?",
                    (new, len(old) + 1, len(old), old),
                )
            self._conn.execute("PRAGMA user_version = 1;")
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

        last = self._conn.execute(
            "SELECT id, start_ts, end_ts, app, title, category, group_name, is_afk, override_group "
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
            and 0.0 <= (start_ts - float(last["end_ts"])) <= 2.0
            and end_ts >= float(last["end_ts"])
        ):
            self._conn.execute(
                "UPDATE spans SET end_ts = ? WHERE id = ?",
                (float(end_ts), last["id"]),
            )
        else:
            self._conn.execute(
                "INSERT INTO spans (start_ts, end_ts, app, title, category, group_name, is_afk, override_group) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (float(start_ts), float(end_ts), app_s, title_s, cat_s, grp_s, afk_int, ovr),
            )
        self._conn.commit()
        return True

    def _fetch_clamped_spans(self, start_ts: float, end_ts: float) -> List[sqlite3.Row]:
        return self._conn.execute(
            "SELECT start_ts, end_ts, app, title, category, group_name, is_afk, override_group "
            "FROM spans WHERE end_ts > ? AND start_ts < ? ORDER BY start_ts ASC",
            (float(start_ts), float(end_ts)),
        ).fetchall()

    def query_summary(self, start_ts: float, end_ts: float) -> Dict[str, int]:
        rows = self._conn.execute(
            """
            SELECT
                is_afk,
                group_name,
                SUM(MAX(0.0, MIN(end_ts, ?) - MAX(start_ts, ?))) AS dur
            FROM spans
            WHERE end_ts > ? AND start_ts < ?
            GROUP BY is_afk, group_name
            """,
            (float(end_ts), float(start_ts), float(start_ts), float(end_ts)),
        ).fetchall()

        totals = {"work": 0.0, "play": 0.0, "neutral": 0.0, "afk": 0.0}
        for row in rows:
            dur = float(row["dur"] or 0.0)
            if row["is_afk"]:
                totals["afk"] += dur
            else:
                grp = row["group_name"] if row["group_name"] in VALID_GROUPS else "neutral"
                totals[grp] += dur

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

    def query_top_apps(self, start_ts: float, end_ts: float, limit: int = 12) -> List[Dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT
                app,
                category,
                group_name,
                SUM(MAX(0.0, MIN(end_ts, ?) - MAX(start_ts, ?))) AS dur
            FROM spans
            WHERE is_afk = 0 AND end_ts > ? AND start_ts < ?
            GROUP BY app, category, group_name
            ORDER BY dur DESC
            """,
            (float(end_ts), float(start_ts), float(start_ts), float(end_ts)),
        ).fetchall()

        by_app: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            dur = float(row["dur"] or 0.0)
            if dur <= 0:
                continue
            app = row["app"]
            if app not in by_app:
                by_app[app] = {
                    "app": app,
                    "category": row["category"],
                    "group": row["group_name"],
                    "seconds": dur,
                    "_top_dur": dur,
                }
            else:
                by_app[app]["seconds"] += dur
                if dur > by_app[app]["_top_dur"]:
                    by_app[app]["category"] = row["category"]
                    by_app[app]["group"] = row["group_name"]
                    by_app[app]["_top_dur"] = dur

        ordered = sorted(by_app.values(), key=lambda x: x["seconds"], reverse=True)[:limit]
        return [
            {
                "app": item["app"],
                "category": item["category"],
                "group": item["group"],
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
                SUM(MAX(0.0, MIN(end_ts, ?) - MAX(start_ts, ?))) AS dur
            FROM spans
            WHERE is_afk = 0 AND end_ts > ? AND start_ts < ?
            GROUP BY app, title, category, group_name
            ORDER BY dur DESC
            LIMIT ?
            """,
            (float(end_ts), float(start_ts), float(start_ts), float(end_ts), int(limit)),
        ).fetchall()
        return [
            {
                "app": row["app"],
                "title": row["title"],
                "category": row["category"],
                "group": row["group_name"],
                "seconds": int(round(float(row["dur"] or 0.0))),
            }
            for row in rows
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
        ).fetchall()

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
        """Return chronological activity spans clamped to [start_ts, end_ts]."""
        rows = self._conn.execute(
            """
            SELECT start_ts, end_ts, app, title, category, group_name, is_afk
            FROM spans
            WHERE end_ts > ? AND start_ts < ?
            ORDER BY start_ts ASC
            LIMIT ?
            """,
            (float(start_ts), float(end_ts), max(1, int(limit))),
        ).fetchall()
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
                    "isAfk": bool(row["is_afk"]),
                }
            )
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
        rows = self._fetch_clamped_spans(start_ts, end_ts)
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
            ml_stats["minExamples"] = int(ml_cfg.get("minExamples", getattr(ml_model, "min_examples", 6)))
        else:
            ml_stats = {
                "enabled": False,
                "totalExamples": 0,
                "userExamples": 0,
                "classCounts": {"work": 0, "play": 0, "neutral": 0},
                "topTokens": {"work": [], "play": []},
            }

        # 5. Review queue: top recent browser/ambiguous/uncategorized titles not yet user-labeled
        review_start = (_dt.datetime.fromtimestamp(today_start) - _dt.timedelta(days=6)).timestamp()
        title_rows = self._conn.execute(
            """
            SELECT
                app,
                title,
                category,
                group_name,
                SUM(MAX(0.0, MIN(end_ts, ?) - MAX(start_ts, ?))) AS dur
            FROM spans
            WHERE is_afk = 0 AND end_ts > ? AND start_ts < ? AND title != '' AND title != ?
            GROUP BY app, title, category, group_name
            ORDER BY dur DESC
            LIMIT 120
            """,
            (float(end_ts), float(review_start), float(review_start), float(end_ts), PRIVATE_WINDOW_TITLE),
        ).fetchall()

        labeled_pairs = self._user_labeled_pairs()
        review_queue: List[Dict[str, Any]] = []
        seen_review_keys: set[Tuple[str, str]] = set()
        for r in title_rows:
            app_s = str(r["app"] or "")
            title_s = str(r["title"] or "")
            if title_s == PRIVATE_WINDOW_TITLE:
                continue
            cat_s = str(r["category"] or "")
            dur = float(r["dur"] or 0.0)
            if dur <= 0.0:
                continue
            is_candidate = (cat_s in _AMBIGUOUS_CATEGORIES) or bool(_BROWSER_APP_RE.search(app_s))
            if not is_candidate:
                continue
            pair_key = (app_s.strip().lower(), title_s.strip())
            if pair_key in seen_review_keys:
                continue
            if ml_model is not None and hasattr(ml_model, "has_user_label") and ml_model.has_user_label(app_s, title_s):
                continue
            if pair_key in labeled_pairs:
                continue
            seen_review_keys.add(pair_key)

            pred_group: Optional[str] = None
            pred_conf: float = 0.0
            if ml_model is not None:
                try:
                    pred_group, pred_conf, _ = ml_model.predict(app_s, title_s)
                except Exception:
                    pred_group, pred_conf = None, 0.0

            review_queue.append(
                {
                    "app": app_s,
                    "title": title_s,
                    "category": cat_s,
                    "group": r["group_name"],
                    "seconds": int(round(dur)),
                    "predictedGroup": pred_group,
                    "confidence": float(pred_conf or 0.0),
                }
            )
            if len(review_queue) >= 20:
                break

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

    def relabel_events(self, app: str, title: str, new_group: str) -> int:
        """Update past matching spans to the new group and AI Learned category."""
        norm = normalize_group(new_group)
        if norm is None:
            raise ValueError(f"Invalid group for relabel_events: {new_group!r}")
        new_cat = ai_category_for_group(norm)
        cur = self._conn.execute(
            """
            UPDATE spans
            SET group_name = ?, override_group = ?, category = ?
            WHERE app = ? AND title = ?
            """,
            (norm, norm, new_cat, app or "", title or ""),
        )
        self._conn.commit()
        return int(cur.rowcount)

    def clear_history(self, scope: str = "all", now_ts: Optional[float] = None) -> int:
        """Delete activity spans for 'today' or 'all'. Returns deleted row count."""
        if scope == "today":
            day_start, _ = local_day_bounds(now_ts)
            cur = self._conn.execute("DELETE FROM spans WHERE end_ts > ?", (float(day_start),))
            self._conn.commit()
            return int(cur.rowcount)
        if scope == "all":
            cur = self._conn.execute("DELETE FROM spans")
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
                SUM(MAX(0.0, MIN(end_ts, ?) - MAX(start_ts, ?))) AS dur
            FROM spans
            WHERE is_afk = 0 AND end_ts > ? AND start_ts < ?
            GROUP BY app, title, category
            """,
            (float(now_ts), float(day_start), float(day_start), float(now_ts)),
        ).fetchall()

        total = 0.0
        for row in rows:
            if rule_matches(rule, row["app"], row["title"], row["category"]):
                total += float(row["dur"] or 0.0)
        return total

    def export_aw_json(self, start_ts: float, end_ts: float, out_path: Union[str, Path]) -> Path:
        """Export activity in ActivityWatch bucket JSON format (window + afk buckets)."""
        out = Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        hostname = socket.gethostname()
        created = _dt.datetime.now(_dt.timezone.utc).isoformat()
        rows = self._fetch_clamped_spans(start_ts, end_ts)

        window_events: List[Dict[str, Any]] = []
        afk_events: List[Dict[str, Any]] = []

        for row in rows:
            s = max(float(row["start_ts"]), float(start_ts))
            e = min(float(row["end_ts"]), float(end_ts))
            dur = round(e - s, 3)
            if dur <= 0:
                continue
            ts_iso = _dt.datetime.fromtimestamp(s, tz=_dt.timezone.utc).isoformat()
            afk_events.append(
                {
                    "timestamp": ts_iso,
                    "duration": dur,
                    "data": {"status": "afk" if row["is_afk"] else "not-afk"},
                }
            )
            if not row["is_afk"]:
                window_events.append(
                    {
                        "timestamp": ts_iso,
                        "duration": dur,
                        "data": {
                            "app": row["app"],
                            "title": row["title"],
                            "category": row["category"],
                            "group": row["group_name"],
                        },
                    }
                )

        win_bucket_id = f"aw-watcher-window_{hostname}"
        afk_bucket_id = f"aw-watcher-afk_{hostname}"
        payload = {
            "buckets": {
                win_bucket_id: {
                    "id": win_bucket_id,
                    "type": "currentwindow",
                    "client": "focusguard",
                    "hostname": hostname,
                    "created": created,
                    "events": window_events,
                },
                afk_bucket_id: {
                    "id": afk_bucket_id,
                    "type": "afkstatus",
                    "client": "focusguard",
                    "hostname": hostname,
                    "created": created,
                    "events": afk_events,
                },
            }
        }
        with out.open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        return out

    def export_csv(self, start_ts: float, end_ts: float, out_path: Union[str, Path]) -> Path:
        """Export activity spans as CSV."""
        out = Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        rows = self._fetch_clamped_spans(start_ts, end_ts)

        with out.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(
                [
                    "start_iso",
                    "end_iso",
                    "duration_sec",
                    "app",
                    "title",
                    "category",
                    "group",
                    "is_afk",
                    "override_group",
                ]
            )
            for row in rows:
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
                        row["app"],
                        row["title"],
                        row["category"],
                        row["group_name"],
                        bool(row["is_afk"]),
                        row["override_group"] or "",
                    ]
                )
        return out
