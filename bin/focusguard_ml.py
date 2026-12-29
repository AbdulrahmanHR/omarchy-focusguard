"""Personal focus/chill model for FocusGuard.

Every word of a window title votes for focus, chill, or neutral. A vote's
strength is the log of how lopsided that word's history is, so the result can
be explained word by word. The model starts from small built-in word lists
(focusguard_seed.py) and learns from the user's own labels, which count far more.
Once the group is known, the same words decide between its two activities.
Pure Python standard library: training is counting, so it takes milliseconds.
"""

from __future__ import annotations

import math
import re
import sqlite3
import time
import unicodedata
from typing import Any, Dict, List, Optional, Set, Tuple

from focusguard_core import ACTIVITIES, add_activity_column, normalize_activity, normalize_group
from focusguard_seed import NEUTRAL_TITLES, SEED_ACTIVITY_APPS, SEED_ACTIVITY_WORDS, SEED_APPS, SEED_WORDS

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
_SUFFIX_RE = re.compile(
    r"\s+[-—–|]\s+(brave|chromium|google chrome|mozilla firefox|firefox|vivaldi|opera|librewolf|zen browser"
    r"|microsoft\W*edge|youtube|google search|google'da ara|بحث google)\s*$",
    re.IGNORECASE,
)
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
    words = _words(clean_title(title))
    for i, word in enumerate(words):
        feats.append((word, 1.0))
        stem = _stem(word)
        if stem:
            feats.append((stem, _STEM_WEIGHT))
        if i + 1 < len(words):
            feats.append((f"{word}_{words[i + 1]}", 1.0))
    return feats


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


_SEED_COUNTS = _build_seed(SEED_WORDS)
_SEED_ACTIVITY_COUNTS = _build_seed(SEED_ACTIVITY_WORDS)
_SEED_APP_ACTIVITY = {name: act for act, names in SEED_ACTIVITY_APPS.items() for name in names.split()}
_SEED_APP_GROUP = {name: group for group, names in SEED_APPS.items() for name in names.split()}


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
        self._loaded_state: Optional[Tuple[int, int]] = None

    @staticmethod
    def _key(app: str, title: str) -> Tuple[str, str]:
        return (app or "").strip().lower(), (clean_title(title) or (title or "").strip()).lower()

    window_key = _key

    def _db_state(self) -> Tuple[int, int]:
        row = self._conn.execute("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM ml_examples").fetchone()
        return int(row[0]), int(row[1])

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
        for app, title, label, activity in self._conn.execute(
            "SELECT app, title, label, activity FROM ml_examples ORDER BY id"
        ):
            norm = normalize_group(label)
            if norm is not None:
                self._learn(app, title, norm)
                self._learn_activity(app, title, normalize_activity(activity))
        self._loaded_state = self._db_state()
        return len(self._taught)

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
            user = self._user.get(name, {})
            seed = {} if any(v > 0 for v in user.values()) else _SEED_COUNTS.get(name, {})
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
        if not _BROWSER_RE.match(app_norm) and not any(self._user.get(f"app:{app_norm}", {}).values()):
            for token in re.split(r"[^a-z0-9]+", app_norm):
                group = _SEED_APP_GROUP.get(token)
                if group:
                    votes.append(("app:" + app_norm, {c: 1.2 if c == group else -0.6 for c in CLASSES}))
                    break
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
        # Few titles are truly neutral, so that takes clear evidence.
        scores["neutral"] -= 0.4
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
        """Which activity of a group this is, and how sure that is (0.5 is a coin toss)."""
        pair = [name for name, parent in ACTIVITIES.items() if parent == group]
        if len(pair) != 2:
            return None, 0.0
        taught = self._taught_activity.get(self._key(app, title))
        if taught in pair:
            return taught, 1.0
        # Positive leans to the first activity. A small lean settles a tie.
        lean = 0.0
        for name, part in extract_features(app, title):
            user = self._user_activity.get(name, {})
            counts = [user.get(a, 0.0) for a in pair]
            if not any(counts):
                seed = _SEED_ACTIVITY_COUNTS.get(name, {})
                counts = [seed.get(a, 0.0) for a in pair]
            if any(counts):
                if "_" in name and not name.startswith("app:"):
                    part *= 0.5
                lean += part * math.log((counts[0] + self.alpha) / (counts[1] + self.alpha))
        app_norm = (app or "").strip().lower()
        if not _BROWSER_RE.match(app_norm) and not any(self._user_activity.get(f"app:{app_norm}", {}).values()):
            known = [_SEED_APP_ACTIVITY.get(token) for token in re.split(r"[^a-z0-9]+", app_norm)]
            lean += next((1.5 if a == pair[0] else -1.5 for a in known if a in pair), 0.0)
        if hint in pair:
            lean += hint_strength if hint == pair[0] else -hint_strength
        first = 1.0 / (1.0 + math.exp(-max(-50.0, min(50.0, lean))))
        if abs(lean) < 1e-9:
            return ("working" if group == "work" else "chilling"), 0.5
        return (pair[0], round(first, 4)) if lean > 0 else (pair[1], round(1.0 - first, 4))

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
        return {
            "totalExamples": total_examples,
            "userExamples": total_examples,
            "classCounts": dict(self._class_counts),
            "activityCounts": {a: list(self._taught_activity.values()).count(a) for a in ACTIVITIES},
            "topTokens": top,
            "knownWords": sum(1 for w in _SEED_COUNTS if not w.startswith("s:")),
        }

    def reset(self) -> None:
        """Forget every label; the built-in words remain."""
        self._conn.execute("DELETE FROM ml_examples")
        self._conn.commit()
        self._reset_memory()
        self._loaded_state = self._db_state()
