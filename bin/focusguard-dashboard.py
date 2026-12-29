#!/usr/bin/env python3
"""On-demand local HTTP server and webapp launcher for FocusGuard Dashboard.

Pure Python 3 standard library implementation:
- Zero idle RAM/CPU: spawns on demand via --launch, auto-exits after 45s idle.
- Strictly binds to 127.0.0.1 with Host header validation and body size cap.
- Serves static dashboard assets from ../web/ (strict allowlist) and JSON REST API.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import inspect
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = SCRIPT_DIR.parent
WEB_DIR = PLUGIN_DIR / "web"

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from focusguard_core import (  # noqa: E402
    DB_PATH,
    ActivityStore,
    Classifier,
    PlayBank,
    ensure_config,
    local_day_bounds,
    normalize_group,
    range_bounds,
    save_config,
)

try:
    from focusguard_ml import PersonalClassifier  # noqa: E402
except ImportError:
    PersonalClassifier = None  # type: ignore[assignment,misc]


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 47621
MAX_BODY_BYTES = 1024 * 1024  # 1 MiB
IDLE_TIMEOUT_SEC = 45.0
WATCHDOG_POLL_SEC = 10.0

STATIC_ROUTES: Dict[str, Tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}

THEME_PATH = Path.home() / ".config" / "omarchy" / "current" / "theme" / "colors.toml"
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
        return dict(DEFAULT_THEME)

    bg = parsed.get("background") or DEFAULT_THEME["bg"]
    surface = (
        parsed.get("lighter_background")
        or parsed.get("selection")
        or (_lighten_hex(bg, 0.07) if "background" in parsed else DEFAULT_THEME["surface"])
    )
    return {
        "bg": bg,
        "surface": surface,
        "fg": parsed.get("foreground") or DEFAULT_THEME["fg"],
        "muted": parsed.get("color8") or parsed.get("muted") or parsed.get("dark_foreground") or DEFAULT_THEME["muted"],
        "accent": parsed.get("accent") or parsed.get("blue") or DEFAULT_THEME["accent"],
        "green": parsed.get("color2") or parsed.get("green") or DEFAULT_THEME["green"],
        "red": parsed.get("color1") or parsed.get("red") or DEFAULT_THEME["red"],
        "yellow": parsed.get("color3") or parsed.get("yellow") or DEFAULT_THEME["yellow"],
    }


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


def _validate_config_payload(data: Any) -> Optional[str]:
    if not isinstance(data, dict):
        return "Config payload must be a JSON object."
    sv = data.get("schemaVersion")
    if not isinstance(sv, int) or isinstance(sv, bool):
        return "Config 'schemaVersion' must be an integer."
    cats = data.get("categories")
    if not isinstance(cats, list) or not all(isinstance(c, dict) for c in cats):
        return "Config 'categories' must be a list of objects."
    limits = data.get("limits")
    if not isinstance(limits, list) or not all(isinstance(r, dict) for r in limits):
        return "Config 'limits' must be a list of objects."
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
    return None


class DashboardServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: Tuple[str, int], auto_exit: bool = True) -> None:
        self.port = server_address[1]
        self.auto_exit = auto_exit
        self._activity_lock = threading.Lock()
        self._last_activity = time.monotonic()
        self.stop_event = threading.Event()
        super().__init__(server_address, DashboardRequestHandler)

    def touch(self) -> None:
        with self._activity_lock:
            self._last_activity = time.monotonic()

    def idle_seconds(self) -> float:
        with self._activity_lock:
            return time.monotonic() - self._last_activity


class DashboardRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: DashboardServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Quiet by default to avoid spamming journal/stderr
        return

    def _check_host(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        if not host:
            return True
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

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(
            status,
            raw,
            "application/json; charset=utf-8",
            extra_headers={"Cache-Control": "no-store"},
        )

    def _send_error_json(self, status: int, message: str) -> None:
        self._send_json({"ok": False, "error": message}, status=status)

    def _read_json_body(self) -> Tuple[Optional[Any], Optional[Tuple[int, str]]]:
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
            if path == "/api/health":
                self._send_json({"ok": True})
                return
            if path == "/api/theme":
                self._send_json(load_omarchy_theme())
                return
            if path == "/api/overview":
                self._handle_overview(qs)
                return
            if path == "/api/insights":
                self._handle_insights(qs)
                return
            if path == "/api/config":
                self._send_json(ensure_config())
                return
            if path == "/api/export":
                self._handle_export(qs)
                return
            self._send_error_json(HTTPStatus.NOT_FOUND, f"Not found: {path}")
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
        except Exception as exc:  # pragma: no cover - defensive API error boundary
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, f"Internal error: {exc}")

    def do_POST(self) -> None:  # noqa: N802
        self.server.touch()
        if not self._check_host():
            self._send_error_json(HTTPStatus.FORBIDDEN, "Forbidden Host header.")
            return

        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path

        try:
            if path == "/api/heartbeat":
                # Drain any small body without requiring valid JSON
                raw_len = self.headers.get("Content-Length")
                if raw_len:
                    try:
                        n = int(raw_len)
                        if n > MAX_BODY_BYTES:
                            self._send_error_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Request body exceeds 1 MB limit.")
                            return
                        if n > 0:
                            self.rfile.read(n)
                    except ValueError:
                        pass
                self._send_json({"ok": True})
                return

            body, err = self._read_json_body()
            if err is not None:
                self._send_error_json(err[0], err[1])
                return

            if path == "/api/ml/teach":
                self._handle_ml_teach(body)
                return
            if path == "/api/ml/test":
                self._handle_ml_test(body)
                return
            if path == "/api/ml/settings":
                self._handle_ml_settings(body)
                return
            if path == "/api/ml/reset":
                self._handle_ml_reset()
                return
            if path == "/api/data/clear":
                self._handle_data_clear(body)
                return
            if path == "/api/config":
                self._handle_config_save(body)
                return
            self._send_error_json(HTTPStatus.NOT_FOUND, f"Not found: {path}")
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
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
        if not target.is_file():
            self._send_error_json(HTTPStatus.NOT_FOUND, f"Dashboard asset missing: {filename}")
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

        with ActivityStore() as store:
            summary = store.query_summary(start_ts, end_ts)
            day_summary = summary if range_name == "today" else store.query_summary(day_start, day_end)
            pb = PlayBank.compute(day_summary["workSec"], day_summary["playSec"], cfg)
            categories = store.query_categories(start_ts, end_ts)
            top_apps = store.query_top_apps(start_ts, end_ts, limit=12)
            top_titles = store.query_top_titles(start_ts, end_ts, limit=12)
            hourly = store.query_hourly(start_ts, end_ts)
            timeline = _query_timeline(store, start_ts, end_ts)
            daily = _query_daily_series(store, daily_days, anchor_date)

        self._send_json(
            {
                "range": range_name,
                "date": anchor_date.isoformat(),
                "summary": summary,
                "playBank": _format_play_bank(pb),
                "categories": categories,
                "topApps": top_apps,
                "topTitles": top_titles,
                "timeline": timeline,
                "daily": daily,
                "hourly": hourly,
            }
        )

    def _handle_insights(self, qs: Dict[str, List[str]]) -> None:
        raw_days = qs.get("days", ["14"])[0]
        try:
            days = max(1, min(365, int(raw_days)))
        except ValueError:
            raise ValueError("Invalid 'days' parameter; expected integer.")

        cfg = ensure_config()
        ml_cfg = cfg.get("ml") if isinstance(cfg.get("ml"), dict) else None

        with ActivityStore() as store:
            ml = _make_ml(store)
            if hasattr(store, "query_insights"):
                result = store.query_insights(days=days, ml_model=ml, ml_config=ml_cfg)
            else:
                result = {
                    "days": days,
                    "ml": ml.stats() if ml is not None else None,
                    "suggestions": [],
                }
        self._send_json(result)

    def _handle_ml_teach(self, body: Any) -> None:
        if not isinstance(body, dict):
            raise ValueError("Body must be a JSON object.")

        app = str(body.get("app") or "").strip()
        title = str(body.get("title") or "").strip()
        if not app and not title:
            raise ValueError("At least one of 'app' or 'title' is required.")

        norm_label = normalize_group(body.get("label"))
        if norm_label is None:
            raise ValueError("Invalid 'label'; expected work, play, or neutral.")

        now_dt = _dt.datetime.now()
        hour = int(body.get("hour", now_dt.hour)) % 24
        dow = int(body.get("dow", now_dt.weekday())) % 7
        relabel_history = bool(body.get("relabelHistory", True))

        with ActivityStore() as store:
            ml = _make_ml(store)
            if ml is None:
                self._send_error_json(HTTPStatus.SERVICE_UNAVAILABLE, "Personal ML module is unavailable.")
                return

            ml.train_example(app, title, norm_label, hour, dow, source="user")

            relabeled = 0
            if relabel_history and hasattr(store, "relabel_events"):
                res = store.relabel_events(app, title, norm_label)
                if isinstance(res, int):
                    relabeled = res
            stats = ml.stats()

        self._send_json({"ok": True, "relabeled": relabeled, "ml": stats})

    def _handle_ml_test(self, body: Any) -> None:
        if not isinstance(body, dict):
            raise ValueError("Body must be a JSON object.")

        app = str(body.get("app") or "")
        title = str(body.get("title") or "")
        now_dt = _dt.datetime.now()
        hour = int(body.get("hour", now_dt.hour)) % 24
        dow = int(body.get("dow", now_dt.weekday())) % 7

        cfg = ensure_config()
        with ActivityStore() as store:
            ml = _make_ml(store)
            clf = _make_classifier(cfg, ml)

            if hasattr(clf, "classify_detailed"):
                fn = clf.classify_detailed
                try:
                    params = inspect.signature(fn).parameters
                    kwargs: Dict[str, Any] = {}
                    if "hour" in params:
                        kwargs["hour"] = hour
                    if "dow" in params:
                        kwargs["dow"] = dow
                    if "ml_model" in params:
                        kwargs["ml_model"] = ml
                    if "ml_config" in params:
                        kwargs["ml_config"] = cfg.get("ml")
                    res = fn(app, title, **kwargs)
                except TypeError:
                    res = fn(app, title)

                if isinstance(res, dict):
                    self._send_json(
                        {
                            "category": res.get("category", "Uncategorized"),
                            "group": res.get("group", "neutral"),
                            "source": res.get("source", "rule"),
                            "mlGroup": res.get("mlGroup", res.get("ml_group")),
                            "confidence": round(float(res.get("confidence", 0.0) or 0.0), 4),
                        }
                    )
                    return
                if isinstance(res, (tuple, list)) and len(res) >= 5:
                    self._send_json(
                        {
                            "category": str(res[0] or "Uncategorized"),
                            "group": str(res[1] or "neutral"),
                            "source": str(res[2] or "rule"),
                            "mlGroup": res[3],
                            "confidence": round(float(res[4] or 0.0), 4),
                        }
                    )
                    return

            cat, grp = clf.classify(app, title)
            ml_group: Optional[str] = None
            confidence = 0.0
            source = "rule" if cat != "Uncategorized" else "default"
            if ml is not None:
                pred = ml.predict(app, title, hour, dow)
                if isinstance(pred, dict):
                    ml_group = pred.get("group") or pred.get("label")
                    confidence = float(pred.get("confidence", 0.0) or 0.0)
                elif isinstance(pred, (tuple, list)) and len(pred) >= 2:
                    ml_group = pred[0]
                    confidence = float(pred[1] or 0.0)

        self._send_json(
            {
                "category": cat,
                "group": grp,
                "source": source,
                "mlGroup": ml_group,
                "confidence": confidence,
            }
        )

    def _handle_ml_settings(self, body: Any) -> None:
        if not isinstance(body, dict):
            raise ValueError("Body must be a JSON object.")

        cfg = ensure_config()
        ml_cfg = dict(cfg.get("ml")) if isinstance(cfg.get("ml"), dict) else {}

        if "enabled" in body:
            if not isinstance(body["enabled"], bool):
                raise ValueError("'enabled' must be a boolean.")
            ml_cfg["enabled"] = body["enabled"]

        if "confidenceThreshold" in body:
            val = float(body["confidenceThreshold"])
            if not (0.0 <= val <= 1.0):
                raise ValueError("'confidenceThreshold' must be between 0.0 and 1.0.")
            ml_cfg["confidenceThreshold"] = round(val, 4)

        cfg["ml"] = ml_cfg
        save_config(cfg)
        self._send_json({"ok": True, "ml": ml_cfg})

    def _handle_ml_reset(self) -> None:
        with ActivityStore() as store:
            ml = _make_ml(store)
            if ml is None:
                self._send_error_json(HTTPStatus.SERVICE_UNAVAILABLE, "Personal ML module is unavailable.")
                return
            ml.reset()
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
                ml.reset()
            elif target == "all":
                deleted_spans = store.clear_history("all")
                ml.reset()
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
        err_msg = _validate_config_payload(body)
        if err_msg is not None:
            raise ValueError(err_msg)
        save_config(body)
        self._send_json({"ok": True})

    def _handle_export(self, qs: Dict[str, List[str]]) -> None:
        fmt = (qs.get("format", ["aw-json"])[0] or "aw-json").strip().lower()
        if fmt not in ("aw-json", "csv"):
            raise ValueError("Invalid 'format'; expected aw-json or csv.")
        range_name = (qs.get("range", ["today"])[0] or "today").strip().lower()
        if range_name not in ("today", "week", "month", "all"):
            raise ValueError("Invalid 'range'; expected today, week, month, or all.")

        start_ts, end_ts = _bounds_for_export(range_name)
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        ext = "json" if fmt == "aw-json" else "csv"
        filename = f"focusguard-{range_name}-{stamp}.{ext}"
        content_type = "application/json; charset=utf-8" if fmt == "aw-json" else "text/csv; charset=utf-8"

        with tempfile.TemporaryDirectory(prefix="focusguard-export-") as tmpdir:
            out_path = Path(tmpdir) / filename
            with ActivityStore() as store:
                if fmt == "aw-json":
                    store.export_aw_json(start_ts, end_ts, out_path)
                else:
                    store.export_csv(start_ts, end_ts, out_path)
            payload = out_path.read_bytes()

        self._send_bytes(
            HTTPStatus.OK,
            payload,
            content_type,
            extra_headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )


def _health_check(port: int, timeout: float = 0.4) -> bool:
    url = f"http://{DEFAULT_HOST}:{port}/api/health"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8"))
            return bool(data.get("ok"))
    except (OSError, urllib.error.URLError, ValueError, TimeoutError):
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
