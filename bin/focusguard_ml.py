"""Personal focus/chill model for FocusGuard.

Every word of a window title votes for focus, chill, or neutral. A vote's
strength is the log of how lopsided that word's history is, so the result can
be explained word by word. The model starts from small built-in word lists
(focusguard_seed.py) and learns from the user's own labels, which count far more.
Once the group is known, the same words decide between its activities.
Pure Python standard library: training is counting, so it takes milliseconds.
"""

from __future__ import annotations

import math
import re
import sqlite3
import time
import unicodedata
from typing import Any, Dict, List, Optional, Set, Tuple

from focusguard_apps import is_game_class
from focusguard_core import (
    ACTIVITIES,
    ACTIVITY_SURE,
    DEFAULT_ACTIVITY,
    FORMER_WORKING,
    LEGACY_ACTIVITIES,
    add_activity_column,
    labels,
    normalize_activity,
    normalize_group,
)
from focusguard_seed import NEUTRAL_TITLES, SEED_ACTIVITY_APPS, SEED_ACTIVITY_WORDS, SEED_APPS, SEED_VIEWER_APPS, SEED_WORDS

CLASSES: Tuple[str, ...] = ("work", "play", "neutral")
USER_WEIGHT = 4.0
# Strength of an app label; two agreeing labels are close to certain.
_APP_WEIGHT = 3.0
_ALPHA = 0.3
_STEM_WEIGHT = 0.5
_MAX_WORDS = 48

_WORD_RE = re.compile(r"[^\W_]{2,}", re.UNICODE)
_ARABIC_RE = re.compile(r"[\u0600-\u06ff]")
# Vowel marks and the stretching line, which would split a word in two.
_ARABIC_MARKS_RE = re.compile(r"[\u0610-\u061a\u064b-\u065f\u0670\u0640]")
# A browser says nothing about what is open in it, and neither does its name in the title.
_BROWSER_RE = re.compile(
    r"^(?!.*__)(.*[.\-_ ])?(brave|chrome|chromium|firefox\w*|librewolf|floorp|mullvad|zen|vivaldi|opera|edge|msedge|helium"
    r"|epiphany|qutebrowser|waterfox|palemoon|torbrowser|tor)([.\-_ ].*)?$",
    re.IGNORECASE,
)
# Spaces are matched from the first one on only, or a long row of them takes very long.
_SUFFIX_RE = re.compile(
    r"(?<!\s)\s+[-—–|]\s+(brave|chromium|google chrome|mozilla firefox|firefox|vivaldi|opera|librewolf|zen browser"
    r"|microsoft\W*edge|youtube|google search|google'da ara|بحث google)\s*$",
    re.IGNORECASE,
)
_READ_ONLY_FILE_RE = re.compile(r"(?i)\.(pdf|epub|djvu)\b")
_LOG_IN_RE = re.compile(r"(?i)\b(log|sign) ?(in|out)\b")
_PARTS_RE = re.compile(r"(?<!\s)\s+[-—–|·:]\s+")
_SITE_WEIGHT = 1.5
_COUNTER_RE = re.compile(r"^\s*(\(\d+\+?\)|[^\w\s(\[\"'«]+)\s*")
_STOPWORDS = frozenset(
    """
    the and for with from that this these those your you his her its our their are was were has have had not but
    why how what when where who which does did done can will would should could into over under about after before
    than then them they all any more most some just only one two new full part best free day time get got make made
    in on at to of is it by or an as be do if we my me he so up no vs ft feat
    من في على الى إلى عن مع هذا هذه ذلك التي الذي ما كيف لماذا هل كل او أو ان أن لا هو هي بعد قبل
    ve ile bir bu şu için nasıl neden ne mi mı da de çok en daha gibi kadar olan var yok
    """.split()
)


def shows_pages(app: str) -> bool:
    """Whether this app's window holds a different page from one title to the next."""
    app_s = (app or "").strip()
    return bool(_BROWSER_RE.match(app_s) or re.match(r"^[a-z]+-.+__.*-[^-]+$", app_s, re.IGNORECASE))


def _norm_word(word: str) -> str:
    """Fold spelling variants of one word together."""
    if _ARABIC_RE.search(word):
        word = "".join(ch for ch in unicodedata.normalize("NFKD", word) if not unicodedata.combining(ch))
        word = word.replace("ى", "ي").replace("ة", "ه")
        for prefix in ("وال", "بال", "ال", "لل"):
            if word.startswith(prefix) and len(word) - len(prefix) >= 3:
                return word[len(prefix):]
    # Capital I lowers to i in every language, so dotted and dotless are one letter here.
    return word.replace("ı", "i")


def clean_title(title: str) -> str:
    """Drop the browser's and site's own name, and unread counters, from a title."""
    text = (title or "").strip()
    text = _COUNTER_RE.sub("", text)
    for _ in range(3):
        shorter = _SUFFIX_RE.sub("", text)
        if shorter == text:
            break
        text = shorter
    return text.strip()


def _words(text: str) -> List[str]:
    out: List[str] = []
    text = _ARABIC_MARKS_RE.sub("", text.replace("İ", "i").lower())
    for raw in _WORD_RE.findall(text)[:_MAX_WORDS]:
        if raw in _STOPWORDS or raw.isdigit():
            continue
        word = _norm_word(raw)
        if word not in out:
            out.append(word)
    return out


def _stem(word: str) -> Optional[str]:
    size = 4 if _ARABIC_RE.search(word) else 5
    return f"s:{word[:size]}" if len(word) > size else None


def extract_features(
    app: str, title: str, hour: Optional[int] = None, dow: Optional[int] = None
) -> List[Tuple[str, float]]:
    """Return (feature, share) pairs for a window. Time of day is not used: it
    only reflects when the user happened to label something."""
    feats: List[Tuple[str, float]] = []
    app_norm = (app or "").strip().lower()
    if app_norm and not _BROWSER_RE.match(app_norm):
        feats.append((f"app:{app_norm}", 1.0))
    text = _LOG_IN_RE.sub("login", clean_title(title))
    words = _words(text)
    if text.endswith(" / X"):
        words.append("twitter")
    # The last part of a title is mostly the site's or app's own name.
    parts = _PARTS_RE.split(text)
    site = _words(parts[-1]) if len(parts) > 1 else []
    if len(site) > 3:
        site = []
    for i, word in enumerate(words):
        feats.append((word, _SITE_WEIGHT if word in site else 1.0))
        stem = _stem(word)
        if stem:
            feats.append((stem, _STEM_WEIGHT))
        if i + 1 < len(words):
            feats.append((f"{word}_{words[i + 1]}", 1.0))
    return feats


def _group_words() -> Dict[str, str]:
    """The group lists, plus the words that activities of only one group use."""
    used_by: Dict[str, Set[str]] = {}
    for name, text in SEED_ACTIVITY_WORDS.items():
        for raw in text.split():
            used_by.setdefault(_norm_word(raw), set()).add(ACTIVITIES[name])
    for group, text in SEED_WORDS.items():
        for raw in text.split():
            used_by.setdefault(_norm_word(raw), set()).add(group)
    words = dict(SEED_WORDS)
    for word, groups in used_by.items():
        if len(groups) == 1:
            words[next(iter(groups))] += f" {word}"
    return words


def _build_seed(words_by_name: Dict[str, str]) -> Dict[str, Dict[str, float]]:
    counts: Dict[str, Dict[str, float]] = {}
    for group, text in words_by_name.items():
        for raw in set(text.split()):
            word = _norm_word(raw)
            counts.setdefault(word, {})[group] = 1.0
            stem = _stem(word)
            if stem:
                slot = counts.setdefault(stem, {})
                slot[group] = max(slot.get(group, 0.0), 0.6)
    return counts


_SEED_COUNTS = _build_seed(_group_words())
_SEED_ACTIVITY_COUNTS = _build_seed(SEED_ACTIVITY_WORDS)
_SEED_APP_ACTIVITY = {name: act for act, names in SEED_ACTIVITY_APPS.items() for name in names.split()}
_SEED_APP_GROUP = {
    **{name: ACTIVITIES[act] for name, act in _SEED_APP_ACTIVITY.items()},
    **{name: group for group, names in SEED_APPS.items() for name in names.split()},
}
# How strongly a known app speaks for its group, and a game for being one.
_APP_VOTE = 1.6
_VIEWER_VOTE = 0.8
_GAME_VOTE = 3.0
_ACTIVITY_APP_VOTE = 1.8


class PersonalClassifier:
    """Word-voting classifier whose user labels live in SQLite."""

    def __init__(self, conn: sqlite3.Connection, min_examples: int = 0, alpha: float = _ALPHA) -> None:
        # min_examples is accepted for older callers; the seed makes it unnecessary.
        self._conn = conn
        self.min_examples = max(0, int(min_examples))
        self.alpha = max(1e-3, float(alpha))
        self._init_schema()
        self._reset_memory()
        self.load_from_db()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS ml_examples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                app TEXT NOT NULL,
                title TEXT NOT NULL,
                hour INTEGER,
                dow INTEGER,
                label TEXT NOT NULL,
                weight REAL NOT NULL DEFAULT 3.0,
                source TEXT NOT NULL DEFAULT 'user'
            );
            CREATE INDEX IF NOT EXISTS idx_ml_examples_label ON ml_examples(label);
            CREATE INDEX IF NOT EXISTS idx_ml_examples_app_title ON ml_examples(app, title);
            CREATE TABLE IF NOT EXISTS app_hints (app TEXT PRIMARY KEY, activity TEXT NOT NULL);
            """
        )
        add_activity_column(self._conn, "ml_examples")
        self._conn.commit()

    def _reset_memory(self) -> None:
        self._user: Dict[str, Dict[str, float]] = {}
        self._taught: Dict[Tuple[str, str], str] = {}
        # The same two tables again, one level down.
        self._user_activity: Dict[str, Dict[str, float]] = {}
        self._taught_activity: Dict[Tuple[str, str], str] = {}
        self._class_counts: Dict[str, int] = {c: 0 for c in CLASSES}
        # App (lowercase) -> the activity the system says it is for.
        self._app_hints: Dict[str, str] = {}
        self._loaded_state: Optional[Tuple[int, int]] = None

    @staticmethod
    def _key(app: str, title: str) -> Tuple[str, str]:
        return (app or "").strip().lower(), (clean_title(title) or (title or "").strip()).lower()

    window_key = _key

    def _db_state(self) -> Tuple[int, ...]:
        row = self._conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0), (SELECT COUNT(*) FROM app_hints) FROM ml_examples"
        ).fetchone()
        return tuple(int(n) for n in row)

    def learn_app(self, app: str, activity: Optional[str]) -> bool:
        """Remember what the system says an app is for; return whether that is news."""
        key = (app or "").strip().lower()
        if not key or activity not in ACTIVITIES or self._app_hints.get(key) == activity:
            return False
        self._conn.execute("INSERT OR REPLACE INTO app_hints (app, activity) VALUES (?, ?)", (key, activity))
        self._conn.commit()
        self.load_from_db()
        return True

    def _taught_app(self, app_norm: str) -> bool:
        return any(self._user.get(f"app:{app_norm}", {}).values())

    def app_activity(self, app: str) -> Optional[str]:
        """What an app is known to be for, whatever its title. A browser is for anything."""
        app_norm = (app or "").strip().lower()
        if not app_norm or _BROWSER_RE.match(app_norm):
            return None
        hint = self._app_hints.get(app_norm)
        if hint == "playing" or is_game_class(app_norm):
            return "playing"
        name = self._known_name(app_norm)
        return _SEED_APP_ACTIVITY.get(name) if name else hint

    @staticmethod
    def _known_name(app_norm: str) -> Optional[str]:
        """The part of an app's class that the built-in lists know; the last one says most."""
        return next((t for t in reversed(re.split(r"[^a-z0-9]+", app_norm)) if t in _SEED_APP_GROUP), None)

    def known_game(self, app: str) -> bool:
        """Whether the system, not a word in a list, says this app is a game."""
        app_norm = (app or "").strip().lower()
        return bool(app_norm) and (self._app_hints.get(app_norm) == "playing" or is_game_class(app_norm))

    def _add(self, app: str, title: str, label: str, sign: float = 1.0, activity: bool = False) -> None:
        feats = extract_features(app, title)
        words = sum(1 for name, _ in feats if not name.startswith(("s:", "app:")) and "_" not in name)
        # A long title spreads its label over many words, most of them incidental.
        share = USER_WEIGHT / math.sqrt(max(1, words))
        for name, part in feats:
            weight = _APP_WEIGHT if name.startswith("app:") else share * part
            slot = (self._user_activity if activity else self._user).setdefault(name, {})
            slot[label] = max(0.0, slot.get(label, 0.0) + sign * weight)

    def _learn_activity(self, app: str, title: str, activity: Optional[str]) -> None:
        key = self._key(app, title)
        earlier = self._taught_activity.pop(key, None)
        if earlier is not None:
            self._add(app, title, earlier, -1.0, activity=True)
        if activity is not None:
            self._taught_activity[key] = activity
            self._add(app, title, activity, activity=True)

    def _learn(self, app: str, title: str, label: str) -> None:
        """Apply one label; a later label for the same window replaces the earlier one."""
        key = self._key(app, title)
        earlier = self._taught.get(key)
        if earlier == label:
            return
        if earlier is not None:
            self._add(app, title, earlier, -1.0)
            self._class_counts[earlier] -= 1
        self._taught[key] = label
        self._class_counts[label] += 1
        self._add(app, title, label)

    def train_example(
        self,
        app: str,
        title: str,
        label: str,
        hour: Optional[int] = None,
        dow: Optional[int] = None,
        source: str = "user",
        weight: Optional[float] = None,
        ts: Optional[float] = None,
    ) -> bool:
        """Store a label (a group or an activity) and learn from it."""
        norm, activity = normalize_group(label), normalize_activity(label)
        if norm is None:
            raise ValueError(f"Invalid ML label: {label!r}")
        app_s, title_s = (app or "").strip(), (title or "").strip()
        self.refresh()
        self._conn.execute(
            "INSERT INTO ml_examples (ts, app, title, hour, dow, label, weight, source, activity)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                float(ts) if ts is not None else time.time(),
                app_s,
                title_s,
                hour,
                dow,
                norm,
                float(weight) if weight is not None else 3.0,
                (source or "user").strip().lower(),
                activity,
            ),
        )
        self._conn.commit()
        self._learn(app_s, title_s, norm)
        self._learn_activity(app_s, title_s, activity)
        self._loaded_state = self._db_state()
        return True

    def forget(self, app: str, title: str) -> bool:
        """Drop the user's label for this window."""
        key = self._key(app, title)
        ids = [
            (row[0],)
            for row in self._conn.execute("SELECT id, app, title FROM ml_examples")
            if self._key(row[1], row[2]) == key
        ]
        if not ids:
            return False
        self._conn.executemany("DELETE FROM ml_examples WHERE id = ?", ids)
        self._conn.commit()
        self.load_from_db()
        return True

    def load_from_db(self) -> int:
        """Rebuild what was learned from the stored labels."""
        self._reset_memory()
        self._app_hints = {a: act for a, act in self._conn.execute("SELECT app, activity FROM app_hints") if act in ACTIVITIES}
        for app, title, label, activity in self._conn.execute(
            "SELECT app, title, label, activity FROM ml_examples ORDER BY id"
        ):
            norm = normalize_group(label)
            if norm is not None:
                self._learn(app, title, norm)
                self._learn_activity(app, title, normalize_activity(activity) or self._renamed(app, title, activity))
        self._loaded_state = self._db_state()
        return len(self._taught)

    def _renamed(self, app: str, title: str, old: Any) -> Optional[str]:
        """The best present name for a label stored under one no longer used."""
        names = LEGACY_ACTIVITIES.get(str(old or ""))
        return self._pick(app, title, names, learned=False)[0] or names[0] if names else None

    def update_legacy_labels(self) -> int:
        """Give labels from when there were four activities one of today's. Their group stays."""
        changed = 0
        rows = self._conn.execute(
            "SELECT id, app, title, activity FROM ml_examples WHERE activity IN ('working', 'chilling')"
        ).fetchall()
        for row_id, app, title, old in rows:
            new = self._renamed(app, title, old)
            if old == "working":
                best, sure = self._pick(app, title, FORMER_WORKING, learned=False)
                new = best if sure >= ACTIVITY_SURE else old
            if new != old:
                changed += self._conn.execute(
                    "UPDATE ml_examples SET activity = ? WHERE id = ? AND activity = ?", (new, row_id, old)
                ).rowcount
        self._conn.commit()
        if changed:
            self.load_from_db()
        return changed

    def refresh(self) -> bool:
        """Reload only if labels were added or cleared by another process."""
        if self._db_state() == self._loaded_state:
            return False
        self.load_from_db()
        return True

    def retrain(self) -> int:
        return self.load_from_db()

    def _votes(self, app: str, title: str) -> List[Tuple[str, Dict[str, float]]]:
        votes: List[Tuple[str, Dict[str, float]]] = []
        for name, part in extract_features(app, title):
            # Added up, so one label on a common word does not turn what it means.
            user, seed = self._user.get(name, {}), _SEED_COUNTS.get(name, {})
            counts = {c: user.get(c, 0.0) + seed.get(c, 0.0) for c in CLASSES}
            total = sum(counts.values())
            if total <= 0.0:
                continue
            if "_" in name and not name.startswith("app:"):
                part *= 0.5
            votes.append(
                (name, {c: part * math.log(3.0 * (counts[c] + self.alpha) / (total + 3.0 * self.alpha)) for c in CLASSES})
            )
        app_norm = (app or "").strip().lower()
        if app_norm and not _BROWSER_RE.match(app_norm) and not self._taught_app(app_norm):
            known = self.app_activity(app_norm)
            name = self._known_name(app_norm)
            group = ACTIVITIES[known] if known else _SEED_APP_GROUP.get(name or "")
            vote = _VIEWER_VOTE if name in SEED_VIEWER_APPS else _APP_VOTE
            vote = _GAME_VOTE if self.known_game(app_norm) else vote
            if group:
                votes.append(("app:" + app_norm, {c: vote if c == group else -vote / 2 for c in CLASSES}))
            elif app_norm.endswith(".exe"):
                # A Windows program is more often a game than not, but only just worth a guess.
                votes.append(("app:" + app_norm, {"work": -0.2, "play": 0.4, "neutral": -0.2}))
        return votes

    def judge(
        self, app: str, title: str, rule_group: Optional[str] = None, rule_strength: float = 0.0
    ) -> Dict[str, Any]:
        """Decide a window and say why.

        Returns group, confidence, probs, taught (the user labelled exactly this
        window), and because (the words that spoke most for the decision).
        """
        key = self._key(app, title)
        taught = self._taught.get(key)
        if taught is not None and key[1]:
            return {
                "group": taught,
                "confidence": 1.0,
                "probs": {c: 1.0 if c == taught else 0.0 for c in CLASSES},
                "taught": True,
                "because": [],
            }
        votes = self._votes(app, title)
        if clean_title(title).lower() in NEUTRAL_TITLES and _BROWSER_RE.match((app or "").strip().lower()):
            votes.append(("", {"work": -1.5, "play": -1.5, "neutral": 1.5}))
        scores = {c: sum(v[c] for _, v in votes) for c in CLASSES}
        # Fewer titles are neutral, so that takes a little more evidence.
        scores["neutral"] -= 0.2
        if rule_group in CLASSES:
            scores[rule_group] += rule_strength
        if not votes and rule_group is None:
            return {"group": None, "confidence": 0.0, "probs": {}, "taught": False, "because": []}
        top = max(scores.values())
        exp = {c: math.exp(scores[c] - top) for c in CLASSES}
        total = sum(exp.values())
        probs = {c: exp[c] / total for c in CLASSES}
        best = max(CLASSES, key=lambda c: probs[c])
        reasons = sorted(
            ((v[best], name) for name, v in votes if v[best] > 0.0 and name and not name.startswith("s:") and "_" not in name),
            reverse=True,
        )
        return {
            "group": best,
            "confidence": round(probs[best], 4),
            "probs": {c: round(probs[c], 4) for c in CLASSES},
            "taught": False,
            "because": [name for _, name in reasons if not name.startswith("app:")][:3],
        }

    def activity(
        self, app: str, title: str, group: Optional[str], hint: Optional[str] = None, hint_strength: float = 0.0
    ) -> Tuple[Optional[str], float]:
        """Which activity of a group this is, and how sure that is, from 0 to 1.

        With nothing to go on, Focus and Chill give their general activity and an
        even share. Neutral gives none unless it is sure: most neutral windows
        are no activity at all. This is the raw id, which the user may have removed.
        """
        now = labels()
        names = now.known_in.get(str(group), ())
        if not names:
            return None, 0.0
        taught = self._taught_activity.get(self._key(app, title))
        if taught in names:
            return taught, 1.0
        best, sure = self._pick(app, title, names, hint, hint_strength)
        if group not in DEFAULT_ACTIVITY and sure < ACTIVITY_SURE:
            return None, sure
        if best is None and len(now.visible_in[str(group)]) == 1:
            sure = 0.9999  # There is nothing else it could be.
        return best or DEFAULT_ACTIVITY[str(group)], sure

    def _pick(
        self, app: str, title: str, names: Tuple[str, ...], hint: Optional[str] = None, hint_strength: float = 0.0,
        learned: bool = True,
    ) -> Tuple[Optional[str], float]:
        """The likeliest of some activities and its share of the belief, or None without evidence."""
        scores = dict.fromkeys(names, 0.0)
        # The user's own labels do not count here: having more of them must not
        # make every guess less sure.
        usual = sum(1 for a in names if a in ACTIVITIES) or len(names)
        even = 1.0 / usual
        spoke = False
        for name, part in extract_features(app, title):
            user = self._user_activity.get(name, {}) if learned else {}
            seed = _SEED_ACTIVITY_COUNTS.get(name, {})
            counts = {a: user.get(a, 0.0) + seed.get(a, 0.0) for a in names}
            total = sum(counts.values())
            if total <= 0.0:
                continue
            spoke = True
            if "_" in name and not name.startswith("app:"):
                part *= 0.5
            for a in names:
                scores[a] += part * math.log((counts[a] + self.alpha) / (even * total + self.alpha))
        app_norm = (app or "").strip().lower()
        if not (learned and any(self._user_activity.get(f"app:{app_norm}", {}).values())):
            known = self.app_activity(app_norm)
            if known == "writing" and _READ_ONLY_FILE_RE.search(title or ""):
                known = "studying"  # An office app shows a PDF; it does not write one.
            if known in scores:
                spoke = True
                scores[known] += _GAME_VOTE if known == "playing" and self.known_game(app_norm) else _ACTIVITY_APP_VOTE
        if hint in scores and hint_strength > 0.0:
            spoke = True
            scores[hint] += hint_strength
        if not spoke:
            return None, round(even, 4)
        best = max(names, key=lambda a: scores[a])
        # Its share among all of them, so more choices make it harder to be sure.
        # Never 1, which means the user said so. Labels that now count as the same
        # one are no rivals, and only the strongest of the usual number speak.
        shown = labels().resolve
        rivals = sorted((math.exp(scores[a] - scores[best]) for a in names if shown(a) != shown(best)), reverse=True)
        return best, min(0.9999, round(1.0 / (1.0 + sum(rivals[:max(1, usual - 1)])), 4))

    def predict(
        self,
        app: str,
        title: str,
        hour: Optional[int] = None,
        dow: Optional[int] = None,
        min_examples: Optional[int] = None,
    ) -> Tuple[Optional[str], float, Dict[str, float]]:
        verdict = self.judge(app, title)
        return verdict["group"], verdict["confidence"], verdict["probs"]

    def has_user_label(self, app: str, title: str) -> bool:
        return self._key(app, title) in self._taught

    def self_check(self, limit: int = 200) -> Dict[str, int]:
        """Hide each label in turn and see whether the rest would have guessed it."""
        rows = [
            (a, t, normalize_group(lb))
            for a, t, lb in self._conn.execute(
                "SELECT app, title, label FROM ml_examples ORDER BY id DESC LIMIT ?", (int(limit),)
            )
        ]
        right = tested = 0
        seen: Set[Tuple[str, str]] = set()
        for app, title, _label in rows:
            key = self._key(app, title)
            label = self._taught.get(key)
            if label is None or key in seen or not key[1]:
                continue
            seen.add(key)
            del self._taught[key]
            self._add(app, title, label, -1.0)
            right += int(self.judge(app, title)["group"] == label)
            tested += 1
            self._add(app, title, label)
            self._taught[key] = label
        return {"right": right, "tested": tested}

    def stats(self) -> Dict[str, Any]:
        """Label counts, and the words the user's labels taught most strongly."""
        top: Dict[str, List[Dict[str, Any]]] = {"work": [], "play": []}
        for group in top:
            scored = []
            for name, counts in self._user.items():
                if name.startswith(("app:", "s:")) or "_" in name or counts.get(group, 0.0) <= 0.0:
                    continue
                total = sum(counts.values())
                strength = math.log(3.0 * (counts[group] + self.alpha) / (total + 3.0 * self.alpha))
                if strength > 0.0:
                    scored.append((strength * math.log1p(total), name))
            scored.sort(key=lambda item: (-item[0], item[1]))
            top[group] = [{"token": name, "weight": round(score, 3)} for score, name in scored[:10]]
        total_examples = len(self._taught)
        taught = [labels().resolve(a) for a in self._taught_activity.values()]
        return {
            "totalExamples": total_examples,
            "userExamples": total_examples,
            "classCounts": dict(self._class_counts),
            "activityCounts": {a: taught.count(a) for a in labels().visible},
            "topTokens": top,
            "knownWords": sum(1 for w in _SEED_COUNTS if not w.startswith("s:")),
        }

    def reset(self) -> None:
        """Forget every label; the built-in words remain."""
        self._conn.execute("DELETE FROM ml_examples")
        self._conn.commit()
        self._reset_memory()
        self._loaded_state = self._db_state()
