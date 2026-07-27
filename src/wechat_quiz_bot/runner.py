from __future__ import annotations

import hashlib
import logging
import time
from datetime import datetime
from pathlib import Path

from PIL import Image

from .config import Settings
from .database import QuestionBank, match_answer_labels, question_key
from .models import Action, Option, Page, Point
from .qwen import QwenClient
from .windows import WindowController, WindowInfo


LOGGER = logging.getLogger("quizbot")


class AutomationError(RuntimeError):
    pass


class QuizRunner:
    def __init__(
        self,
        settings: Settings,
        client: QwenClient,
        bank: QuestionBank,
        controller: WindowController,
    ):
        self.settings = settings
        self.client = client
        self.bank = bank
        self.controller = controller
        self.run_dir = settings.artifacts_path / datetime.now().strftime(
            "%Y%m%d-%H%M%S"
        )
        self.last_question_key = ""
        self.repeat_count = 0
        self.expected_total: int | None = None
        self.last_page_signature = ""
        self.same_page_count = 0
        self.login_submitted = False
        self.expecting_quiz_cover = False
        self.question_ready_attempts = 0
        self.selection_capture_count = 0
        self.low_confidence_attempts = 0
        self.submission_in_progress = False
        self.submission_wait_attempts = 0

    def run(self) -> int:
        LOGGER.info("开始运行；当前题库有 %d 道平台确认题目", self.bank.count())
        for step in range(1, self.settings.max_steps + 1):
            window, image = self.controller.capture()
            self._save_image(image, f"{step:03d}-screen.jpg")
            if should_cancel_logout_dialog(self.login_submitted, image):
                cancel = fixed_logout_cancel_point(window.width, window.height)
                LOGGER.warning(
                    "检测到退出登录确认框，固定坐标点击取消 @ (%d, %d)",
                    cancel.x,
                    cancel.y,
                )
                self.controller.click(window, cancel)
                time.sleep(self.settings.page_wait_seconds)
                continue
            page = self.client.analyze_page(image)
            model_page = page.page
            page = correct_page_by_header(page)
            page = correct_login_page(page)
            page = correct_quiz_cover_page(page, self.expecting_quiz_cover)
            if page.page != model_page:
                LOGGER.info(
                    "依据页面抬头“%s”或导航上下文，将 %s 纠正为 %s",
                    page.header_title or "未识别",
                    model_page,
                    page.page,
                )
            LOGGER.info(
                "步骤 %d：页面=%s，识别置信度=%.2f",
                step,
                page.page,
                page.confidence,
            )
            if page.confidence < 0.55:
                self.low_confidence_attempts += 1
                if (
                    self.low_confidence_attempts
                    <= self.settings.low_confidence_retries
                ):
                    LOGGER.warning(
                        "页面识别置信度过低（%.2f），等待 %.1f 秒后重新截图"
                        "（%d/%d），不执行点击",
                        page.confidence,
                        self.settings.page_wait_seconds,
                        self.low_confidence_attempts,
                        self.settings.low_confidence_retries,
                    )
                    time.sleep(self.settings.page_wait_seconds)
                    continue
                if not page_structure_is_valid(page):
                    raise AutomationError(
                        f"页面连续低置信度且结构不完整（{page.confidence:.2f}），"
                        "已停止以避免误点"
                    )
                LOGGER.warning(
                    "页面连续低置信度，但抬头、题干、选项和动作结构完整；"
                    "按结构校验结果继续"
                )
            else:
                self.low_confidence_attempts = 0
            if self.settings.dry_run:
                LOGGER.info("dry_run=true：只识别不点击，本次结束")
                return 0
            if self.submission_in_progress and page.page != "result":
                self.submission_wait_attempts += 1
                if (
                    self.submission_wait_attempts
                    > self.settings.question_ready_max_attempts
                ):
                    raise AutomationError(
                        "已确认交卷，但未进入答题结果页；已停止且不会返回上一题"
                    )
                LOGGER.info(
                    "已确认交卷，等待结果页（%d/%d），不再执行题目页动作",
                    self.submission_wait_attempts,
                    self.settings.question_ready_max_attempts,
                )
                time.sleep(self.settings.page_wait_seconds)
                continue
            if page.page == "question" and not question_is_ready(page):
                self.question_ready_attempts += 1
                if (
                    self.question_ready_attempts
                    > self.settings.question_ready_max_attempts
                ):
                    raise AutomationError(
                        "题目初始化超时：连续 "
                        f"{self.settings.question_ready_max_attempts} 次仍无题干或选项"
                    )
                LOGGER.info(
                    "题目仍在准备（%d/%d），等待 %.1f 秒后重试，不执行点击",
                    self.question_ready_attempts,
                    self.settings.question_ready_max_attempts,
                    self.settings.question_load_wait_seconds,
                )
                time.sleep(self.settings.question_load_wait_seconds)
                continue
            self.question_ready_attempts = 0
            self._guard_repeated_page(page)
            if page.page == "result":
                count = self._sync_results(window, page, image, step)
                LOGGER.info(
                    "答题完成，本次从成绩页确认并处理 %d 道；题库共 %d 道",
                    count,
                    self.bank.count(),
                )
                return 0
            self._handle_page(window, page)
            time.sleep(self.settings.page_wait_seconds)
        raise AutomationError(
            f"已达到最大步骤数 {self.settings.max_steps}，仍未进入成绩页"
        )

    def _handle_page(self, window: WindowInfo, page: Page) -> None:
        if page.page == "login_entry":
            if self.login_submitted:
                raise AutomationError("登录已提交，但页面返回登录入口；请检查账号或密码")
            self._perform_fixed_login(window, click_employee_entry=True)
        elif page.page == "login_form":
            self._perform_fixed_login(window, click_employee_entry=False)
        elif page.page == "profile":
            self.login_submitted = False
            quiz_tab = fixed_profile_quiz_point(window.width, window.height)
            LOGGER.info(
                "固定坐标点击底部答题入口 @ (%d, %d)",
                quiz_tab.x,
                quiz_tab.y,
            )
            self.controller.click(window, quiz_tab)
        elif page.page == "quiz_list":
            self._click_action(window, page, "enter_quiz")
            self.expecting_quiz_cover = True
        elif page.page == "quiz_cover":
            self._start_quiz_from_cover(window)
        elif page.page == "question":
            self._answer(window, page)
        elif page.page == "submission_confirm":
            confirm = fixed_submit_confirm_point(window.width, window.height)
            LOGGER.info(
                "固定坐标点击确认交卷 @ (%d, %d)",
                confirm.x,
                confirm.y,
            )
            self.controller.click(window, confirm)
        elif page.page == "unknown":
            raise AutomationError("无法识别当前页面，已停止以避免误点")
        else:
            raise AutomationError(f"暂不支持页面状态：{page.page}")

    def _start_quiz_from_cover(self, window: WindowInfo) -> None:
        LOGGER.info("答题封面向下滚动，以显示“开始答题”按钮")
        self.controller.scroll_down(window, notches=4)
        time.sleep(self.settings.page_wait_seconds)
        start = fixed_start_quiz_point(window.width, window.height)
        LOGGER.info(
            "固定坐标点击开始答题 @ (%d, %d)",
            start.x,
            start.y,
        )
        self.controller.click(window, start)
        self.expecting_quiz_cover = False
        LOGGER.info(
            "等待题目初始化 %.1f 秒", self.settings.question_load_wait_seconds
        )
        time.sleep(self.settings.question_load_wait_seconds)

    def _perform_fixed_login(
        self, window: WindowInfo, click_employee_entry: bool
    ) -> None:
        if self.login_submitted:
            LOGGER.info("登录已经提交，忽略过期的登录页识别结果并等待页面跳转")
            return
        points = fixed_login_points(window.width, window.height)
        if click_employee_entry:
            point = points["employee_login"]
            LOGGER.info(
                "固定坐标点击员工登录 @ (%d, %d)", point.x, point.y
            )
            self.controller.click(window, point)
            time.sleep(self.settings.page_wait_seconds)

        LOGGER.info(
            "固定坐标填写登录姓名 @ (%d, %d)",
            points["name_input"].x,
            points["name_input"].y,
        )
        self.controller.replace_text(
            window, points["name_input"], self.settings.employee_name
        )
        LOGGER.info(
            "固定坐标填写登录密码 @ (%d, %d)",
            points["password_input"].x,
            points["password_input"].y,
        )
        self.controller.replace_text(
            window, points["password_input"], self.settings.employee_password
        )
        LOGGER.info(
            "固定坐标点击登录 @ (%d, %d)",
            points["login"].x,
            points["login"].y,
        )
        self.controller.click(window, points["login"])
        self.login_submitted = True

    def _answer(self, window: WindowInfo, page: Page) -> None:
        if not page.question or not page.options:
            raise AutomationError("题目页缺少题干或选项")
        if page.total_questions:
            self.expected_total = page.total_questions
        current_key = question_key(page.question)
        if current_key == self.last_question_key:
            self.repeat_count += 1
            if self.repeat_count > 2:
                raise AutomationError("同一题连续出现超过 3 次，下一题按钮可能未生效")
            LOGGER.warning("题目未切换，第 %d 次重试“下一题”", self.repeat_count)
            self._click_action(window, page, "next")
            return
        self.last_question_key = current_key
        self.repeat_count = 0

        option_map = {option.label: option.text for option in page.options}
        known = self.bank.lookup(page.question)
        if known:
            labels = match_answer_labels(known.answer_texts, option_map)
            if labels:
                source = "database"
                LOGGER.info(
                    "第 %s 题：题库命中（相似度 %.3f），选择 %s",
                    page.question_number or "?",
                    known.match_score,
                    ",".join(labels),
                )
            else:
                LOGGER.warning("题库命中但答案文字无法映射到本期选项，改用模型")
                labels, explanation, confidence = self.client.answer_question(
                    page.question, page.question_type, option_map
                )
                source = "qwen"
                LOGGER.info(
                    "第 %s 题：模型选择 %s（置信度 %.2f，%s）",
                    page.question_number or "?",
                    ",".join(labels),
                    confidence,
                    explanation,
                )
        else:
            labels, explanation, confidence = self.client.answer_question(
                page.question, page.question_type, option_map
            )
            source = "qwen"
            LOGGER.info(
                "第 %s 题：题库未命中，模型选择 %s（置信度 %.2f，%s）",
                page.question_number or "?",
                ",".join(labels),
                confidence,
                explanation,
            )

        options = options_to_click_in_safe_order(page.options, labels)
        missing_labels = set(labels) - {option.label for option in page.options}
        if missing_labels:
            raise AutomationError(
                f"当前页面找不到选项 {','.join(sorted(missing_labels))}"
            )
        for index, option in enumerate(options):
            LOGGER.info(
                "点击选项 %s @ (%d, %d)",
                option.label,
                option.center.x,
                option.center.y,
            )
            self.controller.click(window, option.center)
            if index == 0 and len(options) > 1:
                LOGGER.info(
                    "多选题首个选项点击后等待 %.1f 秒",
                    self.settings.multi_first_option_wait_seconds,
                )
                time.sleep(self.settings.multi_first_option_wait_seconds)
        window, page = self._verify_and_repair_selection(window, page, labels)
        self.bank.record_attempt(page.question, labels, source)
        if is_last_question(page, self.expected_total):
            self._submit_last_question(window, page)
        else:
            self._click_action(window, page, "next")

    def _submit_last_question(self, window: WindowInfo, page: Page) -> None:
        action = page.actions.get("submit")
        if (
            action is not None
            and action.center.x < round(page.width * 0.50)
        ):
            LOGGER.warning(
                "忽略位于左半边的错误交卷坐标 @ (%d, %d)",
                action.center.x,
                action.center.y,
            )
            action = None
        if action is None:
            mislabeled_next = page.actions.get("next")
            if (
                mislabeled_next is not None
                and mislabeled_next.center.x >= round(page.width * 0.50)
            ):
                action = mislabeled_next
                LOGGER.warning(
                    "最后一题的右下角交卷按钮被识别为 next，按交卷处理"
                )
        point = (
            action.center
            if action is not None
            else fixed_submit_point(window.width, window.height)
        )
        LOGGER.info("最后一题点击交卷 @ (%d, %d)", point.x, point.y)
        self.controller.click(window, point)
        time.sleep(self.settings.page_wait_seconds)

        window, image = self.controller.capture()
        self._save_image(image, "submission-confirm.jpg")
        if not looks_like_logout_confirmation(image):
            confirmation_page = self.client.analyze_page(image)
            if confirmation_page.page == "result":
                self.submission_in_progress = True
                return
            if confirmation_page.page != "submission_confirm":
                raise AutomationError(
                    "点击交卷后未检测到“确认交卷”弹窗；"
                    "已停止且不会点击“上一题”"
                )

        confirm = fixed_submit_confirm_point(window.width, window.height)
        LOGGER.info(
            "固定坐标点击确认交卷 @ (%d, %d)",
            confirm.x,
            confirm.y,
        )
        self.controller.click(window, confirm)
        self.submission_in_progress = True
        self.submission_wait_attempts = 0

    def _verify_and_repair_selection(
        self,
        window: WindowInfo,
        original_page: Page,
        desired_labels: list[str],
    ) -> tuple[WindowInfo, Page]:
        desired = set(desired_labels)
        page = original_page
        for attempt in range(1, self.settings.selection_verify_attempts + 1):
            time.sleep(self.settings.option_click_wait_seconds)
            window, image = self.controller.capture()
            self.selection_capture_count += 1
            self._save_image(
                image,
                f"selection-{self.selection_capture_count:03d}.jpg",
            )
            page = self.client.analyze_page(image)
            page = correct_page_by_header(page)
            if page.page != "question":
                raise AutomationError(
                    f"选择答案后页面变成 {page.page}，已停止以避免误操作"
                )
            if (
                original_page.question_number
                and page.question_number
                and original_page.question_number != page.question_number
            ):
                raise AutomationError("选择答案后题号意外变化，已停止")

            selected = {option.label for option in page.options if option.selected}
            if selected == desired:
                LOGGER.info(
                    "选中状态校验通过：%s",
                    ",".join(sorted(selected)),
                )
                return window, page

            if attempt >= self.settings.selection_verify_attempts:
                break
            toggles = selection_labels_to_toggle(
                original_page.question_type, desired, selected
            )
            LOGGER.warning(
                "选中状态不一致：目标=%s，实际=%s；"
                "第 %d 次待补点 %s，本轮仅补一个并重新定位",
                ",".join(sorted(desired)),
                ",".join(sorted(selected)) or "无",
                attempt,
                ",".join(sorted(toggles)),
            )
            repair_options = options_to_click_in_safe_order(page.options, toggles)
            if not repair_options:
                break
            option = repair_options[0]
            LOGGER.info(
                "补点选项 %s @ (%d, %d)；补点后将重新截图定位",
                option.label,
                option.center.x,
                option.center.y,
            )
            self.controller.click(window, option.center)

        selected_text = ",".join(
            sorted(option.label for option in page.options if option.selected)
        )
        raise AutomationError(
            "选项点击校验失败："
            f"目标={','.join(sorted(desired))}，实际={selected_text or '无'}"
        )

    def _sync_results(
        self,
        window: WindowInfo,
        first_page: Page,
        first_image: Image.Image,
        step: int,
    ) -> int:
        stored_keys: set[str] = set()
        previous_hash = ""
        page = first_page
        image = first_image
        max_scrolls = max(12, (self.expected_total or 20) * 2)

        if should_expand_answers(page):
            show_answers = fixed_show_answers_point(window.width, window.height)
            LOGGER.info(
                "固定坐标点击查看答案解析 @ (%d, %d)",
                show_answers.x,
                show_answers.y,
            )
            self.controller.click(window, show_answers)
            LOGGER.info(
                "等待答案解析展开 %.1f 秒",
                self.settings.result_expand_wait_seconds,
            )
            time.sleep(self.settings.result_expand_wait_seconds)
            window, image = self.controller.capture()
            self._save_image(image, f"{step:03d}-result-expanded.jpg")
            page = self.client.analyze_page(image)
            page = correct_page_by_header(page)
            if page.page != "result":
                raise AutomationError(
                    f"点击查看答案解析后识别成 {page.page}，已停止结果采集"
                )

        for scroll_index in range(max_scrolls):
            for item in page.result_items:
                if not item.complete:
                    continue
                key = question_key(item.question)
                if key in stored_keys:
                    continue
                try:
                    outcome = self.bank.upsert_verified(
                        item.question,
                        item.options,
                        item.correct_labels,
                        item.explanation,
                    )
                except ValueError as error:
                    LOGGER.warning("跳过不完整的第 %s 题：%s", item.number, error)
                    continue
                stored_keys.add(key)
                if outcome == "inserted":
                    LOGGER.info("成绩页确认第 %s 题，新增到题库", item.number)
                elif outcome == "pending":
                    LOGGER.warning(
                        "成绩页确认第 %s 题答案与题库不同；"
                        "题库保持不变，已输出待人工确认 JSON",
                        item.number,
                    )
                else:
                    LOGGER.info(
                        "成绩页确认第 %s 题已存在且答案一致，不操作",
                        item.number,
                    )

            if self.expected_total and len(stored_keys) >= self.expected_total:
                break
            fingerprint = hashlib.sha256(image.tobytes()).hexdigest()
            if fingerprint == previous_hash:
                break
            previous_hash = fingerprint
            self.controller.scroll_down(window, notches=4)
            time.sleep(self.settings.page_wait_seconds)
            window, image = self.controller.capture()
            self._save_image(
                image, f"{step:03d}-result-{scroll_index + 1:02d}.jpg"
            )
            page = self.client.analyze_page(image)
            page = correct_page_by_header(page)
            if page.page != "result":
                raise AutomationError(
                    f"滚动成绩页后识别成 {page.page}，已停止结果采集"
                )

        if self.expected_total and len(stored_keys) < self.expected_total:
            LOGGER.warning(
                "成绩页只确认了 %d/%d 道；不完整题目未写入，可稍后使用 import-result-image 补录",
                len(stored_keys),
                self.expected_total,
            )
        return len(stored_keys)

    def _click_action(self, window: WindowInfo, page: Page, name: str) -> None:
        action = self._action(page, name)
        LOGGER.info("点击动作：%s @ (%d, %d)", name, action.center.x, action.center.y)
        self.controller.click(window, action.center)

    @staticmethod
    def _action(page: Page, name: str) -> Action:
        action = page.actions.get(name)
        if action is None:
            raise AutomationError(f"{page.page} 页面缺少动作坐标：{name}")
        return action

    def _save_image(self, image: Image.Image, filename: str) -> None:
        if not self.settings.save_screenshots:
            return
        self.run_dir.mkdir(parents=True, exist_ok=True)
        image.convert("RGB").save(self.run_dir / filename, quality=90)

    def _guard_repeated_page(self, page: Page) -> None:
        signature = "|".join(
            (
                page.page,
                str(page.question_number or ""),
                ",".join(sorted(page.actions)),
            )
        )
        if signature == self.last_page_signature:
            self.same_page_count += 1
        else:
            self.last_page_signature = signature
            self.same_page_count = 0
        if self.same_page_count >= 3:
            raise AutomationError(
                f"页面状态连续 {self.same_page_count + 1} 次未变化（{page.page}），"
                "已停止以避免重复点击"
            )


def correct_login_page(page: Page) -> Page:
    """纠正视觉模型把登录表单误标为登录入口的情况。"""
    employee_action = page.actions.get("employee_login")
    looks_like_form = (
        page.page == "login_form"
        or (
            page.page == "login_entry"
            and employee_action is not None
            and employee_action.center.y >= round(page.height * 0.60)
        )
    )
    if not looks_like_form:
        return page

    page.page = "login_form"
    page.actions.setdefault(
        "name_input",
        Action(
            name="name_input",
            center=Point(round(page.width * 0.50), round(page.height * 0.47)),
        ),
    )
    page.actions.setdefault(
        "password_input",
        Action(
            name="password_input",
            center=Point(round(page.width * 0.50), round(page.height * 0.575)),
        ),
    )
    if "login" not in page.actions:
        login_center = (
            employee_action.center
            if employee_action is not None
            else Point(round(page.width * 0.50), round(page.height * 0.717))
        )
        page.actions["login"] = Action(name="login", center=login_center)
    page.actions.pop("employee_login", None)
    return page


def correct_page_by_header(page: Page) -> Page:
    """页面顶部抬头优先于易混淆的主体内容。"""
    if page.page == "submission_confirm":
        return page
    title = "".join(page.header_title.split())
    header_mapping = {
        "答题活动": "quiz_list",
        "答题说明": "quiz_cover",
        "答题中": "question",
        "答题结果": "result",
        "登录": "login_form",
    }
    mapped_page = header_mapping.get(title)
    if mapped_page:
        page.page = mapped_page
    return page


def question_is_ready(page: Page) -> bool:
    return bool(page.question.strip() and page.options)


def is_last_question(page: Page, expected_total: int | None) -> bool:
    total = page.total_questions or expected_total
    return bool(
        page.question_number is not None
        and total is not None
        and page.question_number == total
    )


def page_structure_is_valid(page: Page) -> bool:
    if page.page == "question":
        return question_is_ready(page) and (
            "next" in page.actions or "submit" in page.actions
        )
    if page.page == "quiz_list":
        return "enter_quiz" in page.actions
    if page.page in {
        "login_entry",
        "login_form",
        "profile",
        "quiz_cover",
        "submission_confirm",
        "result",
    }:
        return True
    return False


def selection_labels_to_toggle(
    question_type: str, desired: set[str], selected: set[str]
) -> set[str]:
    if question_type in {"single", "true_false"}:
        return desired - selected
    return desired.symmetric_difference(selected)


def options_to_click_in_safe_order(
    options: list[Option], labels: set[str] | list[str]
) -> list[Option]:
    wanted = set(labels)
    return sorted(
        (
            option
            for option in options
            if option.label in wanted and not option.selected
        ),
        key=lambda option: option.center.y,
        reverse=True,
    )


def correct_quiz_cover_page(page: Page, expecting_quiz_cover: bool) -> Page:
    """进入活动后，避免把含历史成绩的答题封面误判为本次结果页。"""
    if page.page == "result" and (
        expecting_quiz_cover or "start_quiz" in page.actions
    ):
        page.page = "quiz_cover"
        page.result_items.clear()
    return page


def fixed_login_points(width: int, height: int) -> dict[str, Point]:
    """返回相对于小程序窗口的固定登录坐标。"""
    ratios = {
        "employee_login": (0.50, 0.382),
        "name_input": (0.50, 0.470),
        "password_input": (0.50, 0.575),
        "login": (0.50, 0.718),
    }
    return {
        name: Point(
            x=min(width - 1, round(width * x_ratio)),
            y=min(height - 1, round(height * y_ratio)),
        )
        for name, (x_ratio, y_ratio) in ratios.items()
    }


def fixed_profile_quiz_point(width: int, height: int) -> Point:
    return Point(
        x=min(width - 1, round(width * 0.18)),
        y=min(height - 1, round(height * 0.95)),
    )


def fixed_start_quiz_point(width: int, height: int) -> Point:
    return Point(
        x=min(width - 1, round(width * 0.50)),
        y=min(height - 1, round(height * 0.932)),
    )


def fixed_submit_point(width: int, height: int) -> Point:
    return Point(
        x=min(width - 1, round(width * 0.75)),
        y=min(height - 1, round(height * 0.953)),
    )


def fixed_submit_confirm_point(width: int, height: int) -> Point:
    return Point(
        x=min(width - 1, round(width * 0.67)),
        y=min(height - 1, round(height * 0.567)),
    )


def fixed_show_answers_point(width: int, height: int) -> Point:
    return Point(
        x=min(width - 1, round(width * 0.50)),
        y=min(height - 1, round(height * 0.82)),
    )


def should_expand_answers(page: Page) -> bool:
    return page.answers_expanded is False or "show_answers" in page.actions


def should_cancel_logout_dialog(
    login_submitted: bool, image: Image.Image
) -> bool:
    return login_submitted and looks_like_logout_confirmation(image)


def fixed_logout_cancel_point(width: int, height: int) -> Point:
    return Point(
        x=min(width - 1, round(width * 0.33)),
        y=min(height - 1, round(height * 0.56)),
    )


def looks_like_logout_confirmation(image: Image.Image) -> bool:
    """识别并排的灰色取消按钮和绿色确认按钮。"""
    image = image.convert("RGB")
    cancel_region = image.crop(
        (
            round(image.width * 0.18),
            round(image.height * 0.525),
            round(image.width * 0.48),
            round(image.height * 0.595),
        )
    )
    confirm_region = image.crop(
        (
            round(image.width * 0.52),
            round(image.height * 0.525),
            round(image.width * 0.81),
            round(image.height * 0.595),
        )
    )
    cancel_pixels = list(cancel_region.get_flattened_data())
    confirm_pixels = list(confirm_region.get_flattened_data())
    gray_ratio = sum(
        225 <= red <= 250
        and 225 <= green <= 250
        and 225 <= blue <= 250
        and max(red, green, blue) - min(red, green, blue) < 8
        for red, green, blue in cancel_pixels
    ) / max(1, len(cancel_pixels))
    green_ratio = sum(
        green > 145 and red < 80 and blue < 150
        for red, green, blue in confirm_pixels
    ) / max(1, len(confirm_pixels))
    return gray_ratio >= 0.50 and green_ratio >= 0.50


def import_result_image(
    image_path: Path,
    client: QwenClient,
    bank: QuestionBank,
    chunk_height: int = 1400,
    overlap: int = 250,
) -> tuple[int, int]:
    image = Image.open(image_path).convert("RGB")
    card_bounds = _detect_result_cards(image)
    has_card_bounds = len(card_bounds) >= 5
    if has_card_bounds:
        chunks = []
        for index in range(0, len(card_bounds), 2):
            group = card_bounds[index : index + 2]
            top = max(0, group[0][0] - 4)
            bottom = min(image.height, group[-1][1] + 5)
            chunks.append(image.crop((0, top, image.width, bottom)))
        LOGGER.info(
            "检测到 %d 个成绩卡边框，将按每片最多 2 题解析", len(card_bounds)
        )
    elif image.height <= chunk_height:
        chunks = [image]
    else:
        chunks = []
        top = 0
        while top < image.height:
            bottom = min(image.height, top + chunk_height)
            chunks.append(image.crop((0, top, image.width, bottom)))
            if bottom == image.height:
                break
            top = bottom - overlap

    stored: set[str] = set()
    stored_numbers: set[int] = set()
    analyzed_fragments = 0

    def store_page(page: Page, expected_number: int | None = None) -> None:
        items = page.result_items
        if expected_number is not None:
            exact = [item for item in items if item.number == expected_number]
            items = exact or items[:1]
        if not items and expected_number is not None:
            LOGGER.warning("单卡重试第 %d 题未识别到成绩卡", expected_number)
            return
        for item in items:
            number = expected_number or item.number
            if not item.complete:
                LOGGER.warning("第 %s 题识别结果不完整", number)
                continue
            key = question_key(item.question)
            if key in stored:
                stored_numbers.add(number)
                continue
            try:
                outcome = bank.upsert_verified(
                    item.question,
                    item.options,
                    item.correct_labels,
                    item.explanation,
                )
            except ValueError as error:
                LOGGER.warning("跳过不完整的第 %s 题：%s", number, error)
                continue
            stored.add(key)
            stored_numbers.add(number)
            if outcome == "pending":
                LOGGER.warning(
                    "第 %s 题答案变化；题库保持不变，已输出待人工确认 JSON",
                    number,
                )
            elif outcome == "inserted":
                LOGGER.info("第 %s 题为新题，已插入题库", number)

    for index, chunk in enumerate(chunks, start=1):
        LOGGER.info("解析成绩截图分片 %d/%d", index, len(chunks))
        page = client.analyze_page(chunk)
        analyzed_fragments += 1
        store_page(page)

    if has_card_bounds:
        missing_numbers = [
            number
            for number in range(1, len(card_bounds) + 1)
            if number not in stored_numbers
        ]
        if missing_numbers:
            LOGGER.warning(
                "两题分片首轮缺少题号：%s；改用完整单卡逐题重试",
                ",".join(map(str, missing_numbers)),
            )
        for retry_index, number in enumerate(missing_numbers, start=1):
            top, bottom = card_bounds[number - 1]
            card = image.crop(
                (
                    0,
                    max(0, top - 4),
                    image.width,
                    min(image.height, bottom + 5),
                )
            )
            LOGGER.info(
                "单卡重试第 %d 题（%d/%d，尺寸 %dx%d）",
                number,
                retry_index,
                len(missing_numbers),
                card.width,
                card.height,
            )
            page = client.analyze_page(card)
            analyzed_fragments += 1
            store_page(page, expected_number=number)

        unresolved = [
            number
            for number in range(1, len(card_bounds) + 1)
            if number not in stored_numbers
        ]
        if unresolved:
            LOGGER.warning(
                "单卡重试后仍未完整识别的题号：%s",
                ",".join(map(str, unresolved)),
            )
        else:
            LOGGER.info("20 道成绩卡均已完整识别")

    return len(stored), analyzed_fragments


def _detect_result_cards(image: Image.Image) -> list[tuple[int, int]]:
    """根据成绩页红/绿整卡边框定位题卡，避免把卡片从中间切断。"""
    minimum_colored = int(image.width * 0.90)
    border_rows: list[int] = []
    pixels = image.load()
    for y in range(image.height):
        colored = 0
        for x in range(image.width):
            red, green, blue = pixels[x, y]
            is_green = green > 135 and red < 150 and blue < 190 and green > red * 1.15
            is_red = red > 180 and green < 160 and blue < 180
            if is_green or is_red:
                colored += 1
        if colored >= minimum_colored:
            border_rows.append(y)

    collapsed: list[int] = []
    for row in border_rows:
        if not collapsed or row - collapsed[-1] > 3:
            collapsed.append(row)
        else:
            collapsed[-1] = (collapsed[-1] + row) // 2

    cards: list[tuple[int, int]] = []
    for top, bottom in zip(collapsed, collapsed[1:]):
        height = bottom - top
        if 180 <= height <= 1200:
            cards.append((top, bottom))
    return cards
