"""Lightweight self-training personal ML classifier for FocusGuard.

Pure Python 3 standard library implementation using Multinomial Naive Bayes
with Laplace smoothing and weighted log-likelihoods stored in SQLite.
Designed for <1 MB RAM and <5 ms training/inference.
"""

from __future__ import annotations

import math
import re
import sqlite3
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from focusguard_core import normalize_group

CLASSES: Tuple[str, ...] = ("work", "play", "neutral")
_WORD_RE = re.compile(r"[^\W_]{2,}", re.UNICODE)
_MAX_WORDS = 64
_MAX_CHAR3_TOTAL = 32
_MAX_CHAR3_PER_WORD = 4


def _hour_to_period(hour: int) -> str:
    h = int(hour) % 24
    if 5 <= h < 12:
        return "morning"
    if 12 <= h < 17:
        return "afternoon"
    if 17 <= h < 22:
        return "evening"
    return "night"


def extract_features(
    app: str,
    title: str,
    hour: Optional[int] = None,
    dow: Optional[int] = None,
) -> List[str]:
    """Extract compact Unicode-aware features from window metadata."""
    features: List[str] = []

    app_norm = (app or "").strip().lower()
    if app_norm:
        features.append(f"app:{app_norm}")

    words = _WORD_RE.findall((title or "").lower())[:_MAX_WORDS]
    if words:
        # Word unigrams
        features.extend(words)

        # Word bigrams for multi-word phrases (e.g. exam_review, organic_chemistry)
        for i in range(len(words) - 1):
            features.append(f"{words[i]}_{words[i + 1]}")

        # Capped character 3-grams on words >= 5 chars for morphology/stemming
        c3_count = 0
        for w in words:
            if len(w) < 5:
                continue
            added_for_word = 0
            for j in range(len(w) - 2):
                features.append(f"c3:{w[j:j + 3]}")
                added_for_word += 1
                c3_count += 1
                if added_for_word >= _MAX_CHAR3_PER_WORD or c3_count >= _MAX_CHAR3_TOTAL:
                    break
            if c3_count >= _MAX_CHAR3_TOTAL:
                break

    if hour is not None:
        features.append(f"period:{_hour_to_period(hour)}")

    # dow is accepted in the signature for future expansion / schema parity
    _ = dow
    return features


class PersonalClassifier:
    """Weighted Multinomial Naive Bayes classifier backed by SQLite."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        min_examples: int = 6,
        alpha: float = 1.0,
    ) -> None:
        self._conn = conn
        self.min_examples = max(2, int(min_examples))
        self.alpha = max(1e-6, float(alpha))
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
        self._conn.commit()

    def _reset_memory(self) -> None:
        self._total_examples: int = 0
        self._user_examples: int = 0
        self._class_doc_counts: Dict[str, int] = {c: 0 for c in CLASSES}
        self._class_doc_weights: Dict[str, float] = {c: 0.0 for c in CLASSES}
        self._class_token_counts: Dict[str, Dict[str, float]] = {c: {} for c in CLASSES}
        self._class_total_tokens: Dict[str, float] = {c: 0.0 for c in CLASSES}
        self._vocab: Set[str] = set()
        self._user_labeled_pairs: Set[Tuple[str, str]] = set()

    @staticmethod
    def extract_features(
        app: str,
        title: str,
        hour: Optional[int] = None,
        dow: Optional[int] = None,
    ) -> List[str]:
        return extract_features(app, title, hour=hour, dow=dow)

    def _apply_example(
        self,
        app: str,
        title: str,
        label: str,
        hour: Optional[int],
        dow: Optional[int],
        weight: float,
        source: str,
    ) -> None:
        norm = normalize_group(label)
        if norm is None or weight <= 0.0:
            return
        self._total_examples += 1
        if source == "user":
            self._user_examples += 1
            self._user_labeled_pairs.add(((app or "").strip().lower(), (title or "").strip()))

        self._class_doc_counts[norm] += 1
        self._class_doc_weights[norm] += weight

        feats = extract_features(app, title, hour=hour, dow=dow)
        tok_map = self._class_token_counts[norm]
        for f in feats:
            tok_map[f] = tok_map.get(f, 0.0) + weight
            self._vocab.add(f)
        self._class_total_tokens[norm] += weight * len(feats)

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
        """Persist a labeled example to SQLite and incrementally update model counts."""
        norm = normalize_group(label)
        if norm is None:
            raise ValueError(f"Invalid ML label: {label!r}")

        src = (source or "user").strip().lower()
        w = float(weight) if weight is not None else (3.0 if src == "user" else 1.0)
        now = float(ts) if ts is not None else time.time()
        app_s = (app or "").strip()
        title_s = (title or "").strip()

        self._conn.execute(
            """
            INSERT INTO ml_examples (ts, app, title, hour, dow, label, weight, source)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (now, app_s, title_s, hour, dow, norm, w, src),
        )
        self._conn.commit()
        self._apply_example(app_s, title_s, norm, hour, dow, w, src)
        return True

    def load_from_db(self) -> int:
        """Rebuild in-memory token/class counts from SQLite ml_examples."""
        self._reset_memory()
        rows = self._conn.execute(
            "SELECT app, title, hour, dow, label, weight, source FROM ml_examples ORDER BY id ASC"
        ).fetchall()
        for row in rows:
            self._apply_example(
                app=row[0],
                title=row[1],
                label=row[4],
                hour=row[2],
                dow=row[3],
                weight=float(row[5] if row[5] is not None else 1.0),
                source=str(row[6] or "user"),
            )
        return self._total_examples

    def retrain(self) -> int:
        """Alias for load_from_db() to rebuild model state from stored examples."""
        return self.load_from_db()

    def predict(
        self,
        app: str,
        title: str,
        hour: Optional[int] = None,
        dow: Optional[int] = None,
        min_examples: Optional[int] = None,
    ) -> Tuple[Optional[str], float, Dict[str, float]]:
        """Predict (best_label, confidence, probs_dict) for a window."""
        req_min = self.min_examples if min_examples is None else max(2, int(min_examples))
        seen_classes = [c for c in CLASSES if self._class_doc_counts[c] > 0]
        if self._total_examples < req_min or len(seen_classes) < 2 or not self._vocab:
            return None, 0.0, {}

        feats = extract_features(app, title, hour=hour, dow=dow)
        vocab_size = float(len(self._vocab))
        total_doc_weight = sum(self._class_doc_weights[c] for c in seen_classes)

        log_scores: Dict[str, float] = {}
        for c in seen_classes:
            # Smoothed class prior over seen classes
            prior = (self._class_doc_weights[c] + 1.0) / (total_doc_weight + len(seen_classes))
            score = math.log(prior)
            denom = self._class_total_tokens[c] + self.alpha * vocab_size
            tok_map = self._class_token_counts[c]
            for f in feats:
                if f not in self._vocab:
                    continue
                score += math.log((tok_map.get(f, 0.0) + self.alpha) / denom)
            log_scores[c] = score

        max_log = max(log_scores.values())
        exp_scores = {c: math.exp(log_scores[c] - max_log) for c in seen_classes}
        sum_exp = sum(exp_scores.values())

        probs: Dict[str, float] = {c: 0.0 for c in CLASSES}
        for c in seen_classes:
            probs[c] = exp_scores[c] / sum_exp

        best_label = max(seen_classes, key=lambda c: probs[c])
        confidence = float(probs[best_label])
        return (
            best_label,
            round(confidence, 4),
            {c: round(float(probs[c]), 4) for c in CLASSES},
        )

    def has_user_label(self, app: str, title: str) -> bool:
        """Return True if (app, title) has already been labeled by the user."""
        return ((app or "").strip().lower(), (title or "").strip()) in self._user_labeled_pairs

    def stats(self) -> Dict[str, Any]:
        """Return training counts and top 10 discriminative word tokens per class."""
        vocab_size = float(len(self._vocab))
        word_tokens = [
            tok
            for tok in self._vocab
            if not tok.startswith(("app:", "c3:", "period:")) and "_" not in tok
        ]

        top_tokens: Dict[str, List[Dict[str, Any]]] = {"work": [], "play": []}
        if vocab_size > 0:
            for target_cls in ("work", "play"):
                if self._class_doc_counts[target_cls] == 0:
                    continue
                in_map = self._class_token_counts[target_cls]
                in_denom = self._class_total_tokens[target_cls] + self.alpha * vocab_size
                other_total = sum(
                    self._class_total_tokens[o] for o in CLASSES if o != target_cls
                )
                other_denom = other_total + self.alpha * vocab_size

                scored: List[Tuple[float, str]] = []
                for tok in word_tokens:
                    in_cnt = in_map.get(tok, 0.0)
                    if in_cnt <= 0.0:
                        continue
                    other_cnt = sum(
                        self._class_token_counts[o].get(tok, 0.0)
                        for o in CLASSES
                        if o != target_cls
                    )
                    p_in = (in_cnt + self.alpha) / in_denom
                    p_out = (other_cnt + self.alpha) / other_denom
                    log_odds = math.log(p_in / p_out)
                    if log_odds > 0.0:
                        scored.append((log_odds, tok))

                scored.sort(key=lambda item: (-item[0], item[1]))
                top_tokens[target_cls] = [
                    {"token": tok, "weight": round(score, 3)}
                    for score, tok in scored[:10]
                ]

        return {
            "totalExamples": self._total_examples,
            "userExamples": self._user_examples,
            "classCounts": {c: self._class_doc_counts[c] for c in CLASSES},
            "topTokens": top_tokens,
        }

    def reset(self) -> None:
        """Delete all stored training examples and clear in-memory counts."""
        self._conn.execute("DELETE FROM ml_examples")
        self._conn.commit()
        self._reset_memory()
