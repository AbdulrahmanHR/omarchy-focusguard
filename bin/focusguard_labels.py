"""The activity labels FocusGuard knows, and which ones the user has now.

The ten built-in ones are fixed here. config["activities"] holds what the user
changed: other names, removed ones, and their own. Windows are always decided
and stored under a label's raw id. A removed label's time only counts as
another's where it is shown, counted, or matched, which is what resolve() is
for, so putting the label back brings its past time back too.
"""

from __future__ import annotations

import re
import threading
import unicodedata
from typing import Any, Dict, List, Optional, Set, Tuple

# What the user can say they are doing, and the group each one counts toward.
# Neutral ones are tracked but never earn, spend, or interrupt anything.
ACTIVITIES = {
    "coding": "work", "writing": "work", "studying": "work", "working": "work",
    "playing": "play", "watching": "play", "browsing": "play",
    "messaging": "neutral", "worship": "neutral", "errands": "neutral",
}
ACTIVITY_LABELS = {name: "Gaming" if name == "playing" else name.capitalize() for name in ACTIVITIES}
# What time counts as when only its group is known: the group's "anything else".
DEFAULT_ACTIVITY = {"work": "working", "play": "browsing"}
ACTIVITY_ALIASES = {"gaming": "playing"}

GROUPS = ("work", "play", "neutral")
MAX_PER_GROUP = 6
MAX_NAME = 18
# Words that mean a group, or no label at all, wherever a label can be typed.
RESERVED_NAMES = frozenset(
    ("work", "focus", "productivity", "play", "chill", "leisure", "neutral", "not counted", "neither", "auto")
)
_USER_ID_RE = re.compile(r"my-[a-z0-9-]+")
# Invisible characters that some scripts and emoji are written with.
_JOINERS = "\u200c\u200d"
# Letters and signs that look like nothing at all.
_BLANKS = "\u115f\u1160\u2800\u3164\uffa0"


def _is_flag_tag(char: str) -> bool:
    return "\U000e0020" <= char <= "\U000e007f"


def clean_name(raw: Any) -> str:
    """The name as it is stored, or ValueError with what is wrong with it."""
    name = unicodedata.normalize("NFC", raw.strip()) if isinstance(raw, str) else ""
    kinds = [unicodedata.category(c) for c in name]
    if any(k in ("Cc", "Cs", "Zl", "Zp") or k == "Cf" and c not in _JOINERS and not _is_flag_tag(c) for c, k in zip(name, kinds)):
        raise ValueError("A label's name cannot have invisible control characters in it.")
    if not any((k[0] in "LNPS" or k in ("Co", "Cn")) and c not in _BLANKS for c, k in zip(name, kinds)):
        raise ValueError("Give the label a name.")
    name = " ".join(name.split())
    if len(name) > MAX_NAME:
        raise ValueError(f"A label's name can have at most {MAX_NAME} characters.")
    return name


def name_key(name: str) -> str:
    """Names with the same key look the same to the user."""
    plain = unicodedata.normalize("NFKC", str(name)).casefold()
    return " ".join("".join(c for c in plain if unicodedata.category(c) != "Cf").split())


class Labels:
    """The labels one config gives. Never changed once made, so any thread may read it.

    Entries that make no sense are skipped. One that only does not fit (a name
    in use, or one too many in its group) counts as removed, so it can be fixed
    and put back.
    """

    def __init__(self, entries: Any = None) -> None:
        self.group: Dict[str, str] = dict(ACTIVITIES)  # Every id ever used, removed ones too.
        self.custom: Dict[str, str] = {}  # The names the user gave.
        self.entries: Dict[str, Dict[str, Any]] = {}  # The config's own entry for each id.
        self._into: Dict[str, Optional[str]] = {}  # Removed label -> what its time counts as.
        for entry in entries if isinstance(entries, list) else []:
            self._read(entry)
        self._drop_misfits()
        for group, fallback in DEFAULT_ACTIVITY.items():
            ids = [a for a, g in self.group.items() if g == group]
            if ids and all(a in self._into for a in ids):
                del self._into[fallback if fallback in ids else ids[0]]
        self.known_in = {g: tuple(a for a, parent in self.group.items() if parent == g) for g in GROUPS}
        self.visible_in = {g: tuple(a for a in ids if a not in self._into) for g, ids in self.known_in.items()}
        # In the order they are shown: by group, the user's own last.
        self.visible: Tuple[str, ...] = tuple(a for g in GROUPS for a in self.visible_in[g])
        self._shown = {a: self._follow(a) for a in self.group}

    def _read(self, entry: Any) -> None:
        act = entry.get("id") if isinstance(entry, dict) else None
        if not isinstance(act, str) or act in self.entries:
            return
        try:
            name = clean_name(entry.get("label"))
        except ValueError:
            name = None
        if act not in ACTIVITIES:
            if not _USER_ID_RE.fullmatch(act) or name is None or entry.get("group") not in GROUPS:
                return
            self.group[act] = entry["group"]
        self.entries[act] = entry
        if name is not None:
            self.custom[act] = name
        if entry.get("removed") is True:
            into = entry.get("into")
            self._into[act] = into if isinstance(into, str) else None

    def _drop_misfits(self) -> None:
        visible = [a for a in self.group if a not in self._into]
        # Built-in ones under their own name come first, then renamed ones, then the user's.
        visible.sort(key=lambda a: (a not in ACTIVITIES, a in self.custom))
        taken: Set[str] = set(RESERVED_NAMES)
        count = dict.fromkeys(GROUPS, 0)
        for act in visible:
            if name_key(self.name(act)) in taken and act in ACTIVITIES:
                self.custom.pop(act, None)
            elif name_key(self.name(act)) in taken or act not in ACTIVITIES and count[self.group[act]] >= MAX_PER_GROUP:
                self._into[act] = None
                continue
            taken.add(name_key(self.name(act)))
            count[self.group[act]] += 1

    def _follow(self, act: str) -> Optional[str]:
        group, seen = self.group[act], set()
        while act in self._into:
            seen.add(act)
            into = self._into[act]
            if into in seen or self.group.get(into or "") != group:
                return self.default(group)
            act = str(into)
        return act

    def default(self, group: str) -> Optional[str]:
        """The visible label for time of which only the group is known; none in neutral."""
        act, seen = DEFAULT_ACTIVITY.get(group), set()
        if act is None:
            return None
        while act in self._into and act not in seen:
            seen.add(act)
            act = self._into[act]
        ids = self.visible_in[group]
        return act if act in ids else next(iter(ids), None)

    def resolve(self, act: Optional[str]) -> Optional[str]:
        """The visible label this one counts as now, or None for no label at all."""
        return self._shown.get(act or "")

    def is_removed(self, act: str) -> bool:
        return act in self._into

    def name(self, act: str) -> str:
        return self.custom.get(act) or ACTIVITY_LABELS.get(act) or act.replace("_", " ").capitalize()

    def text(self, act: Optional[str]) -> str:
        """A label in a file the user keeps: the name they gave it, or a built-in one's plain id."""
        return self.custom.get(act or "") or act or ""

    def named(self, name: Any) -> Optional[str]:
        """The visible label with this name."""
        key = name_key(str(name or ""))
        return next((a for a in self.visible if name_key(self.name(a)) == key), None)

    def removed(self) -> List[Dict[str, Any]]:
        """The labels that can be put back, and what each one's time counts as meanwhile."""
        return [
            {"id": a, "label": self.name(a), "group": self.group[a], "into": self.resolve(a), "builtin": a in ACTIVITIES}
            for g in GROUPS for a in self.known_in[g] if a in self._into
        ]


_built_in = Labels()
_in_use = threading.local()


def labels() -> Labels:
    """The labels in use, as this thread last read them.

    Each request to the Dashboard runs in a thread of its own, and one that
    began earlier must not bring an older list back for the others.
    """
    return getattr(_in_use, "labels", _built_in)


def use_labels(config: Any) -> Labels:
    """Take the labels from a config. ensure_config() does this, so whoever reads the config is up to date."""
    _in_use.labels = Labels(config.get("activities") if isinstance(config, dict) else None)
    return _in_use.labels
