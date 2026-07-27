import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from wechat_quiz_bot.database import QuestionBank
from wechat_quiz_bot.models import Page, ResultItem
from wechat_quiz_bot.runner import _detect_result_cards, import_result_image


class FakeResultClient:
    def __init__(self) -> None:
        self.calls = 0

    def analyze_page(self, image: Image.Image) -> Page:
        self.calls += 1
        numbers_by_call = {
            1: [1, 2],
            2: [3, 4],
            3: [5],
            4: [6],
        }
        items = [
            ResultItem(
                number=number,
                question=f"第{number}题",
                options={"A": "正确", "B": "错误"},
                correct_labels=["A"],
                explanation="平台解析",
                complete=True,
            )
            for number in numbers_by_call[self.calls]
        ]
        return Page(
            page="result",
            width=image.width,
            height=image.height,
            result_items=items,
        )


class ResultCardDetectionTests(unittest.TestCase):
    def test_detects_full_width_colored_card_borders(self) -> None:
        image = Image.new("RGB", (200, 700), "white")
        draw = ImageDraw.Draw(image)
        draw.line((5, 50, 194, 50), fill=(30, 190, 100), width=1)
        draw.line((5, 300, 194, 300), fill=(30, 190, 100), width=1)
        draw.line((5, 310, 194, 310), fill=(230, 70, 70), width=1)
        draw.line((5, 650, 194, 650), fill=(230, 70, 70), width=1)
        self.assertEqual(_detect_result_cards(image), [(50, 300), (310, 650)])

    def test_missing_grouped_card_is_retried_as_single_card(self) -> None:
        bounds = [
            (10, 100),
            (110, 200),
            (210, 300),
            (310, 400),
            (410, 500),
            (510, 600),
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image_path = root / "result.jpg"
            Image.new("RGB", (100, 620), "white").save(image_path)
            client = FakeResultClient()
            with (
                QuestionBank(root / "bank.sqlite3") as bank,
                patch(
                    "wechat_quiz_bot.runner._detect_result_cards",
                    return_value=bounds,
                ),
            ):
                stored, fragments = import_result_image(
                    image_path, client, bank
                )
                self.assertEqual(stored, 6)
                self.assertEqual(fragments, 4)
                self.assertEqual(bank.count(), 6)
            self.assertEqual(client.calls, 4)


if __name__ == "__main__":
    unittest.main()
