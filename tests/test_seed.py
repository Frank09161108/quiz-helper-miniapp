import json
import tempfile
import unittest
from pathlib import Path

from wechat_quiz_bot.database import QuestionBank, question_key


class SeedTests(unittest.TestCase):
    def test_first_result_seed_has_20_valid_unique_questions(self) -> None:
        seed_path = (
            Path(__file__).resolve().parents[1]
            / "seed"
            / "first_result_verified.json"
        )
        if not seed_path.exists():
            self.skipTest("本地真实题库种子未包含在公开仓库中")
        items = json.loads(seed_path.read_text(encoding="utf-8"))
        self.assertEqual(len(items), 20)
        self.assertEqual(len({question_key(item["question"]) for item in items}), 20)
        for expected_number, item in enumerate(items, start=1):
            self.assertEqual(item["number"], expected_number)
            self.assertTrue(item["question"])
            self.assertTrue(item["explanation"])
            self.assertTrue(item["correct_labels"])
            self.assertTrue(
                all(label in item["options"] for label in item["correct_labels"])
            )

        with tempfile.TemporaryDirectory() as directory:
            with QuestionBank(Path(directory) / "bank.sqlite3") as bank:
                for item in items:
                    bank.upsert_verified(
                        item["question"],
                        item["options"],
                        item["correct_labels"],
                        item["explanation"],
                    )
                self.assertEqual(bank.count(), 20)


if __name__ == "__main__":
    unittest.main()
