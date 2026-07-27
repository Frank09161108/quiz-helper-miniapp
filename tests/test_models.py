import unittest

from wechat_quiz_bot.models import Page, Point


class CoordinateTests(unittest.TestCase):
    def test_normalized_coordinate_is_scaled_to_window_pixels(self) -> None:
        point = Point.from_normalized([492, 381], width=414, height=780)
        self.assertEqual(point, Point(204, 297))

    def test_page_scales_action_and_option_coordinates(self) -> None:
        page = Page.from_dict(
            {
                "page": "question",
                "actions": [{"name": "next", "center": [750, 950]}],
                "options": [
                    {"label": "A", "text": "正确", "center": [500, 400]}
                ],
            },
            width=400,
            height=800,
        )
        self.assertEqual(page.actions["next"].center, Point(300, 760))
        self.assertEqual(page.options[0].center, Point(200, 320))

    def test_out_of_protocol_coordinate_is_rejected(self) -> None:
        self.assertIsNone(
            Point.from_normalized([1001, 500], width=414, height=780)
        )

    def test_result_expansion_state_is_parsed(self) -> None:
        page = Page.from_dict(
            {
                "page": "result",
                "answers_expanded": False,
                "actions": [
                    {"name": "show_answers", "center": [500, 820]}
                ],
            },
            width=414,
            height=735,
        )
        self.assertFalse(page.answers_expanded)
        self.assertEqual(page.actions["show_answers"].center, Point(207, 603))


if __name__ == "__main__":
    unittest.main()
