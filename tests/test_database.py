import json
import tempfile
import unittest
from pathlib import Path

from wechat_quiz_bot.database import (
    QuestionBank,
    match_answer_labels,
    normalize_text,
    question_key,
    questions_equivalent,
)


class QuestionBankTests(unittest.TestCase):
    def test_normalization_ignores_spacing_and_common_punctuation(self) -> None:
        self.assertEqual(
            normalize_text("根据 SH 3009-2013，新建工程管道应采用自然补偿。"),
            normalize_text("根据SH 3009-2013 新建工程管道应采用自然补偿"),
        )

    def test_verified_answer_lookup_maps_by_text_after_reordering(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with QuestionBank(Path(directory) / "bank.sqlite3") as bank:
                bank.upsert_verified(
                    "新建工程管道应采用自然补偿。",
                    {"A": "正确", "B": "错误"},
                    ["A"],
                    "平台解析",
                )
                known = bank.lookup("新建工程管道应采用自然补偿")
                self.assertIsNotNone(known)
                labels = match_answer_labels(
                    known.answer_texts, {"A": "错误", "B": "正确"}
                )
                self.assertEqual(labels, ["B"])

    def test_model_attempt_is_not_a_verified_answer(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with QuestionBank(Path(directory) / "bank.sqlite3") as bank:
                bank.record_attempt("尚未确认的问题", ["C"], "qwen")
                self.assertEqual(bank.count(), 0)
                self.assertIsNone(bank.lookup("尚未确认的问题"))

    def test_equivalent_question_with_same_answer_is_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with QuestionBank(Path(directory) / "bank.sqlite3") as bank:
                first = bank.upsert_verified(
                    "关于原油和原料储罐的个数，下列哪些说法正确？",
                    {"A": "三个", "B": "四个"},
                    ["A"],
                    "首次解析",
                )
                second = bank.upsert_verified(
                    "关于原油和原料罐罐的个数，下列哪些说法正确？",
                    {"A": "三个", "B": "四个"},
                    ["A"],
                    "新的解析不应覆盖",
                )
                self.assertEqual(first, "inserted")
                self.assertEqual(second, "unchanged")
                self.assertEqual(bank.count(), 1)
                self.assertEqual(bank.update_log_count(), 0)
                row = bank.connection.execute(
                    "SELECT explanation, seen_count FROM questions"
                ).fetchone()
                self.assertEqual(row["explanation"], "首次解析")
                self.assertEqual(row["seen_count"], 1)

    def test_equivalent_question_with_changed_answer_is_queued_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with QuestionBank(Path(directory) / "bank.sqlite3") as bank:
                bank.upsert_verified(
                    "根据SH 3009-2013，高架火炬筒体应设氮气快速置换装置，"
                    "置换时间不宜超过多少分钟？",
                    {"A": "正确", "B": "错误"},
                    ["A"],
                    "旧解析",
                )
                outcome = bank.upsert_verified(
                    "根据SH 3009-2013，高架火炬筒体应设氮气快速置换设施，"
                    "置换时间不宜超过多少分钟？",
                    {"A": "正确", "B": "错误"},
                    ["B"],
                    "平台新解析",
                )
                repeated = bank.upsert_verified(
                    "根据SH 3009-2013，高架火炬筒体应设氮气快速置换设施，"
                    "置换时间不宜超过多少分钟？",
                    {"A": "正确", "B": "错误"},
                    ["B"],
                    "平台新解析",
                )
                self.assertEqual(outcome, "pending")
                self.assertEqual(repeated, "pending")
                self.assertEqual(bank.count(), 1)
                self.assertEqual(bank.update_log_count(), 0)
                self.assertEqual(bank.pending_update_count(), 1)
                known = bank.lookup(
                    "根据SH 3009-2013，高架火炬筒体应设氮气快速置换装置，"
                    "置换时间不宜超过多少分钟？"
                )
                self.assertEqual(known.answer_texts, ["正确"])
                pending = json.loads(
                    bank.pending_updates_path.read_text(encoding="utf-8")
                )
                self.assertEqual(
                    pending[0]["existing"]["correct_texts"], ["正确"]
                )
                self.assertEqual(
                    pending[0]["proposed"]["correct_texts"], ["错误"]
                )

    def test_question_equivalence_requires_similar_options(self) -> None:
        self.assertFalse(
            questions_equivalent(
                "关于原油和原料储罐的个数，下列哪些说法正确？",
                {"A": "甲", "B": "乙"},
                "关于原油和原料罐罐的个数，下列哪些说法正确？",
                {"A": "完全不同", "B": "另一答案"},
            )
        )

    def test_logged_answer_update_can_be_rolled_back_once(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with QuestionBank(Path(directory) / "bank.sqlite3") as bank:
                bank.upsert_verified(
                    "测试判断题",
                    {"A": "正确", "B": "错误"},
                    ["B"],
                    "旧解析",
                )
                row = bank.connection.execute(
                    "SELECT * FROM questions"
                ).fetchone()
                bank.connection.execute(
                    """
                    INSERT INTO question_update_log(
                        question_key, question,
                        old_correct_texts_json, new_correct_texts_json,
                        old_correct_labels_json, new_correct_labels_json,
                        old_options_json, new_options_json,
                        old_explanation, new_explanation, reason
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row["question_key"],
                        row["question"],
                        row["correct_texts_json"],
                        '["正确"]',
                        row["correct_labels_json"],
                        '["A"]',
                        row["options_json"],
                        row["options_json"],
                        row["explanation"],
                        "错误的新解析",
                        "answer_changed",
                    ),
                )
                bank.connection.execute(
                    """
                    UPDATE questions
                    SET correct_texts_json = '["正确"]',
                        correct_labels_json = '["A"]',
                        explanation = '错误的新解析'
                    """
                )
                bank.connection.commit()

                self.assertEqual(bank.rollback_logged_updates(), (1, 0))
                self.assertEqual(bank.lookup("测试判断题").answer_texts, ["错误"])
                self.assertEqual(bank.rollback_logged_updates(), (0, 1))

    def test_deduplicate_merges_legacy_rows(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with QuestionBank(Path(directory) / "bank.sqlite3") as bank:
                rows = [
                    (
                        "关于原油和原料储罐的个数，下列哪些说法正确？",
                        ["三个"],
                    ),
                    (
                        "关于原油和原料罐罐的个数，下列哪些说法正确？",
                        ["三个"],
                    ),
                ]
                options = {"A": "三个", "B": "四个"}
                for question, answers in rows:
                    bank.connection.execute(
                        """
                        INSERT INTO questions(
                            question_key, question, normalized_question,
                            options_json, correct_labels_json,
                            correct_texts_json, explanation
                        ) VALUES (?, ?, ?, ?, ?, ?, '')
                        """,
                        (
                            question_key(question),
                            question,
                            normalize_text(question),
                            json.dumps(options, ensure_ascii=False),
                            '["A"]',
                            json.dumps(answers, ensure_ascii=False),
                        ),
                    )
                bank.connection.commit()
                removed, updated = bank.deduplicate()
                self.assertEqual((removed, updated), (1, 0))
                self.assertEqual(bank.count(), 1)


if __name__ == "__main__":
    unittest.main()
