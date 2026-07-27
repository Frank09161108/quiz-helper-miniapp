from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path


_NOISE = re.compile(r"[\s\u3000，。！？；：、“”‘’（）()《》〈〉【】\[\]·…—_\-]")
LOGGER = logging.getLogger("quizbot.database")


def normalize_text(text: str) -> str:
    return _NOISE.sub("", text).casefold()


def question_key(question: str) -> str:
    return hashlib.sha256(normalize_text(question).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class KnownAnswer:
    question: str
    answer_texts: list[str]
    explanation: str
    match_score: float


class QuestionBank:
    def __init__(self, path: Path):
        self.path = path
        self.pending_updates_path = path.parent / "pending_answer_updates.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        self._create_schema()

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> "QuestionBank":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _create_schema(self) -> None:
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS questions (
                question_key TEXT PRIMARY KEY,
                question TEXT NOT NULL,
                normalized_question TEXT NOT NULL,
                options_json TEXT NOT NULL,
                correct_labels_json TEXT NOT NULL,
                correct_texts_json TEXT NOT NULL,
                explanation TEXT NOT NULL DEFAULT '',
                verified_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                seen_count INTEGER NOT NULL DEFAULT 1
            );
            CREATE INDEX IF NOT EXISTS idx_questions_normalized
                ON questions(normalized_question);

            CREATE TABLE IF NOT EXISTS attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                question_key TEXT NOT NULL,
                question TEXT NOT NULL,
                chosen_labels_json TEXT NOT NULL,
                source TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS question_update_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                question_key TEXT NOT NULL,
                question TEXT NOT NULL,
                old_correct_texts_json TEXT NOT NULL,
                new_correct_texts_json TEXT NOT NULL,
                old_correct_labels_json TEXT NOT NULL,
                new_correct_labels_json TEXT NOT NULL,
                old_options_json TEXT NOT NULL,
                new_options_json TEXT NOT NULL,
                old_explanation TEXT NOT NULL,
                new_explanation TEXT NOT NULL,
                reason TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        self.connection.commit()

    def lookup(self, question: str, fuzzy_threshold: float = 0.94) -> KnownAnswer | None:
        normalized = normalize_text(question)
        exact = self.connection.execute(
            "SELECT * FROM questions WHERE normalized_question = ?", (normalized,)
        ).fetchone()
        if exact:
            return _known_answer(exact, 1.0)

        best_row: sqlite3.Row | None = None
        best_score = 0.0
        rows = self.connection.execute("SELECT * FROM questions").fetchall()
        for row in rows:
            score = SequenceMatcher(
                None, normalized, str(row["normalized_question"])
            ).ratio()
            if score > best_score:
                best_score, best_row = score, row
        if best_row is not None and best_score >= fuzzy_threshold:
            return _known_answer(best_row, best_score)
        return None

    def record_attempt(
        self, question: str, chosen_labels: list[str], source: str
    ) -> None:
        self.connection.execute(
            """
            INSERT INTO attempts(question_key, question, chosen_labels_json, source)
            VALUES (?, ?, ?, ?)
            """,
            (
                question_key(question),
                question,
                json.dumps(chosen_labels, ensure_ascii=False),
                source,
            ),
        )
        self.connection.commit()

    def upsert_verified(
        self,
        question: str,
        options: dict[str, str],
        correct_labels: list[str],
        explanation: str,
    ) -> str:
        labels = [label.upper() for label in correct_labels if label.upper() in options]
        answer_texts = [options[label] for label in labels]
        if not question.strip() or not labels or not answer_texts:
            raise ValueError("平台确认结果缺少题干、正确选项或正确答案文本")
        options_json = json.dumps(options, ensure_ascii=False)
        labels_json = json.dumps(labels, ensure_ascii=False)
        answer_texts_json = json.dumps(answer_texts, ensure_ascii=False)
        existing = self._find_equivalent(question, options)

        if existing is None:
            self.connection.execute(
                """
                INSERT INTO questions(
                    question_key, question, normalized_question, options_json,
                    correct_labels_json, correct_texts_json, explanation
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    question_key(question),
                    question,
                    normalize_text(question),
                    options_json,
                    labels_json,
                    answer_texts_json,
                    explanation,
                ),
            )
            self.connection.commit()
            return "inserted"

        old_answer_texts = list(json.loads(existing["correct_texts_json"]))
        if _answer_signature(old_answer_texts) == _answer_signature(answer_texts):
            return "unchanged"

        self._queue_pending_update(
            existing,
            new_correct_texts_json=answer_texts_json,
            new_correct_labels_json=labels_json,
            new_options_json=options_json,
            new_explanation=explanation,
            reason="answer_changed",
        )
        LOGGER.warning(
            "检测到答案变化，题库未修改，已写入待确认 JSON：%s",
            existing["question"],
        )
        return "pending"

    def count(self) -> int:
        row = self.connection.execute("SELECT COUNT(*) AS n FROM questions").fetchone()
        return int(row["n"])

    def update_log_count(self) -> int:
        row = self.connection.execute(
            "SELECT COUNT(*) AS n FROM question_update_log"
        ).fetchone()
        return int(row["n"])

    def pending_update_count(self) -> int:
        return len(self._load_pending_updates())

    def rollback_logged_updates(self) -> tuple[int, int]:
        logs = self.connection.execute(
            "SELECT * FROM question_update_log ORDER BY id DESC"
        ).fetchall()
        restored = 0
        skipped = 0
        for log in logs:
            current = self.connection.execute(
                "SELECT * FROM questions WHERE question_key = ?",
                (log["question_key"],),
            ).fetchone()
            if (
                current is None
                or current["correct_texts_json"]
                != log["new_correct_texts_json"]
            ):
                skipped += 1
                continue
            self.connection.execute(
                """
                UPDATE questions
                SET options_json = ?,
                    correct_labels_json = ?,
                    correct_texts_json = ?,
                    explanation = ?,
                    verified_at = CURRENT_TIMESTAMP
                WHERE question_key = ?
                """,
                (
                    log["old_options_json"],
                    log["old_correct_labels_json"],
                    log["old_correct_texts_json"],
                    log["old_explanation"],
                    log["question_key"],
                ),
            )
            restored += 1
        self.connection.commit()
        return restored, skipped

    def deduplicate(self) -> tuple[int, int]:
        rows = self.connection.execute(
            "SELECT rowid, * FROM questions ORDER BY rowid"
        ).fetchall()
        removed_keys: set[str] = set()
        removed_count = 0
        answer_update_count = 0

        for index, original_keeper in enumerate(rows):
            keeper_key = str(original_keeper["question_key"])
            if keeper_key in removed_keys:
                continue
            keeper = self.connection.execute(
                "SELECT rowid, * FROM questions WHERE question_key = ?",
                (keeper_key,),
            ).fetchone()
            if keeper is None:
                continue
            keeper_options = dict(json.loads(keeper["options_json"]))

            for duplicate in rows[index + 1 :]:
                duplicate_key = str(duplicate["question_key"])
                if duplicate_key in removed_keys:
                    continue
                duplicate_options = dict(json.loads(duplicate["options_json"]))
                if not questions_equivalent(
                    str(keeper["question"]),
                    keeper_options,
                    str(duplicate["question"]),
                    duplicate_options,
                ):
                    continue

                keeper_answers = list(json.loads(keeper["correct_texts_json"]))
                duplicate_answers = list(
                    json.loads(duplicate["correct_texts_json"])
                )
                if _answer_signature(keeper_answers) != _answer_signature(
                    duplicate_answers
                ):
                    self._queue_pending_update(
                        keeper,
                        new_correct_texts_json=str(
                            duplicate["correct_texts_json"]
                        ),
                        new_correct_labels_json=str(
                            duplicate["correct_labels_json"]
                        ),
                        new_options_json=str(duplicate["options_json"]),
                        new_explanation=str(duplicate["explanation"]),
                        reason="deduplicate_newer_answer",
                    )
                    answer_update_count += 1
                self.connection.execute(
                    """
                    UPDATE questions
                    SET seen_count = seen_count + ?
                    WHERE question_key = ?
                    """,
                    (duplicate["seen_count"], keeper_key),
                )

                self.connection.execute(
                    "DELETE FROM questions WHERE question_key = ?",
                    (duplicate_key,),
                )
                removed_keys.add(duplicate_key)
                removed_count += 1
                LOGGER.info(
                    "合并重复题目：%s <- %s",
                    keeper["question"],
                    duplicate["question"],
                )
                keeper = self.connection.execute(
                    "SELECT rowid, * FROM questions WHERE question_key = ?",
                    (keeper_key,),
                ).fetchone()
                keeper_options = dict(json.loads(keeper["options_json"]))

        self.connection.commit()
        return removed_count, answer_update_count

    def _find_equivalent(
        self, question: str, options: dict[str, str]
    ) -> sqlite3.Row | None:
        normalized = normalize_text(question)
        exact = self.connection.execute(
            "SELECT rowid, * FROM questions WHERE normalized_question = ? "
            "ORDER BY rowid LIMIT 1",
            (normalized,),
        ).fetchone()
        if exact is not None:
            return exact
        rows = self.connection.execute(
            "SELECT rowid, * FROM questions ORDER BY rowid"
        ).fetchall()
        for row in rows:
            row_options = dict(json.loads(row["options_json"]))
            if questions_equivalent(
                str(row["question"]), row_options, question, options
            ):
                return row
        return None

    def _queue_pending_update(
        self,
        existing: sqlite3.Row,
        *,
        new_correct_texts_json: str,
        new_correct_labels_json: str,
        new_options_json: str,
        new_explanation: str,
        reason: str,
    ) -> None:
        pending = self._load_pending_updates()
        proposed_texts = list(json.loads(new_correct_texts_json))
        duplicate = any(
            item.get("question_key") == existing["question_key"]
            and _answer_signature(item["proposed"]["correct_texts"])
            == _answer_signature(proposed_texts)
            for item in pending
        )
        if duplicate:
            return
        pending.append(
            {
                "question_key": existing["question_key"],
                "question": existing["question"],
                "detected_at": datetime.now().astimezone().isoformat(
                    timespec="seconds"
                ),
                "reason": reason,
                "existing": {
                    "options": json.loads(existing["options_json"]),
                    "correct_labels": json.loads(
                        existing["correct_labels_json"]
                    ),
                    "correct_texts": json.loads(existing["correct_texts_json"]),
                    "explanation": existing["explanation"],
                },
                "proposed": {
                    "options": json.loads(new_options_json),
                    "correct_labels": json.loads(new_correct_labels_json),
                    "correct_texts": proposed_texts,
                    "explanation": new_explanation,
                },
            }
        )
        temporary_path = self.pending_updates_path.with_suffix(".tmp")
        temporary_path.write_text(
            json.dumps(pending, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary_path.replace(self.pending_updates_path)

    def _load_pending_updates(self) -> list[dict]:
        if not self.pending_updates_path.exists():
            return []
        try:
            raw = json.loads(
                self.pending_updates_path.read_text(encoding="utf-8-sig")
            )
        except (json.JSONDecodeError, OSError) as error:
            raise RuntimeError(
                f"无法读取待确认答案文件：{self.pending_updates_path}"
            ) from error
        if not isinstance(raw, list):
            raise RuntimeError(
                f"待确认答案文件顶层必须是数组：{self.pending_updates_path}"
            )
        return [item for item in raw if isinstance(item, dict)]


def match_answer_labels(
    answer_texts: list[str], current_options: dict[str, str], threshold: float = 0.88
) -> list[str]:
    labels: list[str] = []
    for answer in answer_texts:
        normalized_answer = normalize_text(answer)
        scored = [
            (
                SequenceMatcher(None, normalized_answer, normalize_text(text)).ratio(),
                label,
            )
            for label, text in current_options.items()
        ]
        if not scored:
            return []
        score, label = max(scored)
        if score < threshold:
            return []
        labels.append(label)
    return labels


def questions_equivalent(
    first_question: str,
    first_options: dict[str, str],
    second_question: str,
    second_options: dict[str, str],
    question_threshold: float = 0.94,
    options_threshold: float = 0.94,
) -> bool:
    first_normalized = normalize_text(first_question)
    second_normalized = normalize_text(second_question)
    if first_normalized == second_normalized:
        return True
    question_score = SequenceMatcher(
        None, first_normalized, second_normalized
    ).ratio()
    if question_score < question_threshold:
        return False
    first_option_text = "|".join(
        sorted(normalize_text(text) for text in first_options.values())
    )
    second_option_text = "|".join(
        sorted(normalize_text(text) for text in second_options.values())
    )
    option_score = SequenceMatcher(
        None, first_option_text, second_option_text
    ).ratio()
    return option_score >= options_threshold


def _answer_signature(answer_texts: list[str]) -> tuple[str, ...]:
    return tuple(sorted(normalize_text(text) for text in answer_texts))


def _known_answer(row: sqlite3.Row, score: float) -> KnownAnswer:
    return KnownAnswer(
        question=str(row["question"]),
        answer_texts=list(json.loads(row["correct_texts_json"])),
        explanation=str(row["explanation"]),
        match_score=score,
    )
