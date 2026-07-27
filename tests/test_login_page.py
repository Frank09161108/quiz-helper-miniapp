import unittest
from pathlib import Path
from types import SimpleNamespace

from PIL import Image, ImageDraw

from wechat_quiz_bot.models import Action, Option, Page, Point
from wechat_quiz_bot.runner import (
    correct_login_page,
    correct_page_by_header,
    correct_quiz_cover_page,
    fixed_login_points,
    fixed_logout_cancel_point,
    fixed_profile_quiz_point,
    fixed_start_quiz_point,
    fixed_submit_point,
    fixed_submit_confirm_point,
    fixed_show_answers_point,
    is_last_question,
    looks_like_logout_confirmation,
    question_is_ready,
    options_to_click_in_safe_order,
    page_structure_is_valid,
    selection_labels_to_toggle,
    should_cancel_logout_dialog,
    should_expand_answers,
    QuizRunner,
)
from wechat_quiz_bot.windows import WindowInfo


class FakeController:
    def __init__(self) -> None:
        self.operations: list[tuple[str, Point]] = []

    def click(self, _window: WindowInfo, point: Point) -> None:
        self.operations.append(("click", point))

    def replace_text(
        self, _window: WindowInfo, point: Point, _text: str
    ) -> None:
        self.operations.append(("replace_text", point))


class LoginPageCorrectionTests(unittest.TestCase):
    def test_lower_employee_action_is_corrected_to_login_form(self) -> None:
        page = Page(
            page="login_entry",
            width=414,
            height=780,
            actions={
                "employee_login": Action(
                    name="employee_login", center=Point(207, 560)
                )
            },
        )
        corrected = correct_login_page(page)
        self.assertEqual(corrected.page, "login_form")
        self.assertEqual(corrected.actions["name_input"].center, Point(207, 367))
        self.assertEqual(corrected.actions["password_input"].center, Point(207, 448))
        self.assertEqual(corrected.actions["login"].center, Point(207, 560))
        self.assertNotIn("employee_login", corrected.actions)

    def test_real_login_entry_is_not_changed(self) -> None:
        page = Page(
            page="login_entry",
            width=414,
            height=780,
            actions={
                "employee_login": Action(
                    name="employee_login", center=Point(206, 298)
                )
            },
        )
        corrected = correct_login_page(page)
        self.assertEqual(corrected.page, "login_entry")
        self.assertEqual(
            corrected.actions["employee_login"].center, Point(206, 298)
        )

    def test_fixed_login_points_follow_window_size(self) -> None:
        points = fixed_login_points(width=414, height=780)
        self.assertEqual(points["employee_login"], Point(207, 298))
        self.assertEqual(points["name_input"], Point(207, 367))
        self.assertEqual(points["password_input"], Point(207, 448))
        self.assertEqual(points["login"], Point(207, 560))

    def test_fixed_profile_and_cancel_points_follow_window_size(self) -> None:
        self.assertEqual(fixed_profile_quiz_point(414, 780), Point(75, 741))
        self.assertEqual(fixed_start_quiz_point(414, 780), Point(207, 727))
        self.assertEqual(fixed_submit_point(414, 780), Point(310, 743))
        self.assertEqual(fixed_logout_cancel_point(414, 780), Point(137, 437))
        self.assertEqual(fixed_submit_confirm_point(398, 727), Point(267, 412))
        self.assertEqual(fixed_show_answers_point(414, 735), Point(207, 603))

    def test_detects_logout_confirmation_buttons(self) -> None:
        image = Image.new("RGB", (400, 800), "white")
        draw = ImageDraw.Draw(image)
        draw.rectangle((72, 420, 192, 476), fill=(240, 240, 240))
        draw.rectangle((208, 420, 324, 476), fill=(0, 200, 90))
        self.assertTrue(looks_like_logout_confirmation(image))
        self.assertFalse(
            looks_like_logout_confirmation(Image.new("RGB", (400, 800), "white"))
        )
        self.assertFalse(should_cancel_logout_dialog(False, image))
        self.assertTrue(should_cancel_logout_dialog(True, image))

    def test_login_is_never_submitted_twice(self) -> None:
        controller = FakeController()
        settings = SimpleNamespace(
            artifacts_path=Path("."),
            employee_name="测试用户",
            employee_password="123456",
            page_wait_seconds=0,
        )
        runner = QuizRunner(settings, None, None, controller)
        window = WindowInfo(
            handle=1,
            title="答题",
            left=0,
            top=0,
            right=414,
            bottom=780,
        )
        runner._perform_fixed_login(window, click_employee_entry=False)
        first_operations = list(controller.operations)
        runner._perform_fixed_login(window, click_employee_entry=False)
        self.assertEqual(controller.operations, first_operations)
        self.assertEqual(
            first_operations,
            [
                ("replace_text", Point(207, 367)),
                ("replace_text", Point(207, 448)),
                ("click", Point(207, 560)),
            ],
        )

    def test_expected_cover_is_not_treated_as_result(self) -> None:
        page = Page(page="result", width=414, height=780)
        corrected = correct_quiz_cover_page(page, expecting_quiz_cover=True)
        self.assertEqual(corrected.page, "quiz_cover")

    def test_real_result_is_kept_after_quiz_has_started(self) -> None:
        page = Page(page="result", width=414, height=780)
        corrected = correct_quiz_cover_page(page, expecting_quiz_cover=False)
        self.assertEqual(corrected.page, "result")

    def test_header_title_overrides_confusing_history_score(self) -> None:
        page = Page(
            page="result",
            width=414,
            height=780,
            header_title="答题说明",
        )
        corrected = correct_page_by_header(page)
        self.assertEqual(corrected.page, "quiz_cover")

    def test_question_and_result_headers_are_distinct(self) -> None:
        question = Page(
            page="unknown",
            width=414,
            height=780,
            header_title="答题中",
        )
        result = Page(
            page="unknown",
            width=414,
            height=780,
            header_title="答题结果",
        )
        self.assertEqual(correct_page_by_header(question).page, "question")
        self.assertEqual(correct_page_by_header(result).page, "result")

    def test_submission_dialog_is_not_overridden_by_background_header(self) -> None:
        page = Page(
            page="submission_confirm",
            width=398,
            height=727,
            header_title="答题中",
        )
        self.assertEqual(correct_page_by_header(page).page, "submission_confirm")

    def test_loading_question_is_not_ready(self) -> None:
        loading = Page(
            page="question",
            width=414,
            height=780,
            header_title="答题中",
        )
        ready = Page(
            page="question",
            width=414,
            height=780,
            header_title="答题中",
            question="示例题目",
            options=[
                Option(
                    label="A",
                    text="正确",
                    center=Point(207, 300),
                )
            ],
        )
        self.assertFalse(question_is_ready(loading))
        self.assertTrue(question_is_ready(ready))

    def test_selection_repair_handles_multiple_and_single_choice(self) -> None:
        self.assertEqual(
            selection_labels_to_toggle(
                "multiple", {"A", "B", "C", "D"}, {"A", "C"}
            ),
            {"B", "D"},
        )
        self.assertEqual(
            selection_labels_to_toggle("single", {"B"}, {"A"}),
            {"B"},
        )

    def test_last_question_uses_question_number_only(self) -> None:
        numbered = Page(
            page="question",
            width=414,
            height=780,
            question_number=20,
            total_questions=20,
        )
        submit_action = Page(
            page="question",
            width=414,
            height=780,
            question_number=6,
            total_questions=20,
            actions={"submit": Action("submit", Point(108, 743))},
        )
        earlier = Page(
            page="question",
            width=414,
            height=780,
            question_number=19,
            total_questions=20,
        )
        self.assertTrue(is_last_question(numbered, None))
        self.assertFalse(is_last_question(submit_action, None))
        self.assertFalse(is_last_question(earlier, None))

    def test_last_question_never_uses_left_previous_action(self) -> None:
        controller = FakeController()
        settings = SimpleNamespace(
            artifacts_path=Path("."),
            save_screenshots=False,
            page_wait_seconds=0,
        )
        runner = QuizRunner(settings, None, None, controller)
        window = WindowInfo(
            handle=1,
            title="答题",
            left=0,
            top=0,
            right=414,
            bottom=780,
        )
        image = Image.new("RGB", (414, 780), "white")
        draw = ImageDraw.Draw(image)
        draw.rectangle((75, 410, 198, 464), fill=(240, 240, 240))
        draw.rectangle((215, 410, 335, 464), fill=(0, 200, 90))
        controller.capture = lambda: (window, image)
        page = Page(
            page="question",
            width=414,
            height=780,
            question_number=20,
            total_questions=20,
            actions={"submit": Action("submit", Point(89, 743))},
        )

        runner._submit_last_question(window, page)

        self.assertEqual(
            controller.operations,
            [
                ("click", Point(310, 743)),
                ("click", Point(277, 442)),
            ],
        )

    def test_options_are_clicked_bottom_up_to_avoid_layout_shift(self) -> None:
        options = [
            Option("A", "选项 A", Point(207, 300)),
            Option("B", "选项 B", Point(207, 360), selected=True),
            Option("C", "选项 C", Point(207, 420)),
            Option("D", "选项 D", Point(207, 480)),
        ]
        ordered = options_to_click_in_safe_order(
            options, ["A", "B", "C", "D"]
        )
        self.assertEqual([option.label for option in ordered], ["D", "C", "A"])

    def test_low_confidence_question_can_be_validated_by_structure(self) -> None:
        page = Page(
            page="question",
            width=414,
            height=735,
            confidence=0.0,
            question="完整题干",
            options=[
                Option("A", "正确", Point(207, 300)),
                Option("B", "错误", Point(207, 370)),
            ],
            actions={
                "next": Action("next", Point(300, 695))
            },
        )
        self.assertTrue(page_structure_is_valid(page))

    def test_unexpanded_result_requires_show_answers(self) -> None:
        page = Page(
            page="result",
            width=414,
            height=735,
            answers_expanded=False,
        )
        self.assertTrue(should_expand_answers(page))
        page.answers_expanded = True
        self.assertFalse(should_expand_answers(page))


if __name__ == "__main__":
    unittest.main()
