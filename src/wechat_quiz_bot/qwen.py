from __future__ import annotations

import base64
import http.client
import json
import logging
import random
import re
import time
import urllib.error
import urllib.request
from io import BytesIO
from typing import Any

from PIL import Image

from .models import Page


LOGGER = logging.getLogger("quizbot.qwen")


PAGE_PROMPT = """
你是微信答题小程序的视觉解析器。只做忠实识别，不回答题目。
图片尺寸为 {width}x{height} 像素。所有坐标使用 0-1000 归一化坐标：
左上角为 [0,0]，右下角为 [1000,1000]。
请只输出一个 JSON 对象，不要 Markdown，不要解释，结构如下：
{{
  "page": "login_entry|login_form|profile|quiz_list|quiz_cover|question|submission_confirm|result|unknown",
  "header_title": "页面顶部正中间抬头的原文",
  "confidence": 0.0,
  "question_number": null,
  "total_questions": null,
  "question_type": "single|multiple|true_false|",
  "question": "",
  "answers_expanded": null,
  "options": [
    {{"label":"A","text":"完整选项文字","center":[x,y],"selected":false}}
  ],
  "actions": [
    {{"name":"employee_login|name_input|password_input|remember_password|login|quiz_tab|enter_quiz|start_quiz|next|submit|confirm_submit|show_answers","center":[x,y]}}
  ],
  "result_items": [
    {{
      "number":1,
      "question":"完整题干",
      "options":{{"A":"选项文字"}},
      "correct_labels":["A"],
      "explanation":"平台显示的解析",
      "complete":true
    }}
  ]
}}

要求：
1. center 必须是按钮或输入框可点击区域的中心，并严格使用 0-1000 归一化坐标。
2. question 页面逐字识别题干和所有选项；选项可能是多选。
3. result 页面只抄录当前图片中可见的成绩卡。只有题干、全部选项、正确答案都完整可见时 complete 才为 true。
4. result_items.correct_labels 只能来自界面明确标出的“正确答案”，绝不能推测。
5. 登录后的“我的”页是 profile，未登录且显示员工登录入口的是 login_entry。
6. 非最后一题的右下角“下一题”使用 next；最后一题的右下角“交卷”必须使用
   submit；左下角“上一题”不得标记为 submit 或 next。只有按钮文字明确显示“交卷”
   时才返回 submit。确认弹窗的绿色确定按钮使用 confirm_submit。
7. 登录页仅当“记住密码”复选框当前未选中时，才返回 remember_password 动作。
8. 图片可能是从长成绩页裁出的一个或两个独立成绩卡；这种图片仍应识别为 result。
9. 只要页面出现“姓名”“密码”输入框，就必须判定为 login_form，并返回 name_input、
   password_input 和 login；不要因为标题中有“员工登录”而判为 login_entry。
10. 显示“答题说明”“活动信息”“答题规则”和“开始答题”的页面是 quiz_cover；
    即使它同时显示“我的成绩”或历史最高分，也绝不是 result。
11. header_title 只抄录页面最顶部正中间的短标题，例如“答题说明”“答题中”
    “答题结果”“答题活动”“登录”“我的”；不要抄录页面主体中的大标题。
12. question 页面中，蓝色边框、浅蓝底色且左侧有勾的选项，其 selected 必须为 true；
    白底且左侧只有字母的选项为 false。逐项检查，不能根据答案内容推测 selected。
13. 出现标题“确认交卷”和“确定提交本次答题吗？”的弹窗时，page 必须是
    submission_confirm；背景抬头“答题中”不能覆盖弹窗状态，并返回绿色确定按钮的
    confirm_submit 动作。
14. result 页面显示“查看答案解析”时 answers_expanded=false，并返回 show_answers；
    显示“收起答案”或已经出现逐题答案卡时 answers_expanded=true。
15. 图片若只有一张完整成绩卡，必须完整抄录这一题的题干、全部选项、正确答案和
    解析；不要因为没有页面抬头而省略字段。
""".strip()


ANSWER_PROMPT = """
你是工程建设、安全规范类考试的严谨答题助手。根据题干、题型和选项作答。
只输出 JSON，不要 Markdown：
{{"answer_labels":["A"],"explanation":"简短依据","confidence":0.0}}

规则：
- 单选/判断只给一个标签；多选给出所有正确标签。
- 标签必须来自提供的选项。
- 不确定时仍给最可能答案，但如实降低 confidence。

题型：{question_type}
题干：{question}
选项：
{options}
""".strip()


class QwenError(RuntimeError):
    pass


class QwenClient:
    def __init__(
        self,
        api_key: str,
        base_url: str,
        vision_model: str,
        answer_model: str,
        timeout_seconds: int = 120,
        max_retries: int = 3,
    ):
        self.api_key = api_key
        self.endpoint = base_url.rstrip("/") + "/chat/completions"
        self.vision_model = vision_model
        self.answer_model = answer_model
        self.timeout_seconds = timeout_seconds
        self.max_retries = max(1, max_retries)

    def check(self) -> str:
        content = self._chat(
            model=self.answer_model,
            messages=[{"role": "user", "content": "只回复：连接成功"}],
            max_tokens=16,
        )
        return content.strip()

    def analyze_page(self, image: Image.Image) -> Page:
        image = image.convert("RGB")
        encoded = _image_data_url(image)
        prompt = PAGE_PROMPT.format(width=image.width, height=image.height)
        content = self._chat(
            model=self.vision_model,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": encoded}},
                        {"type": "text", "text": prompt},
                    ],
                }
            ],
            max_tokens=4096,
        )
        data = extract_json_object(content)
        return Page.from_dict(data, image.width, image.height)

    def answer_question(
        self, question: str, question_type: str, options: dict[str, str]
    ) -> tuple[list[str], str, float]:
        options_text = "\n".join(f"{label}. {text}" for label, text in options.items())
        content = self._chat(
            model=self.answer_model,
            messages=[
                {
                    "role": "user",
                    "content": ANSWER_PROMPT.format(
                        question_type=question_type or "未知",
                        question=question,
                        options=options_text,
                    ),
                }
            ],
            max_tokens=512,
        )
        data = extract_json_object(content)
        raw_labels = data.get("answer_labels", [])
        if not isinstance(raw_labels, list):
            raise QwenError("答题模型返回的 answer_labels 不是数组")
        labels = [str(label).strip().upper() for label in raw_labels]
        invalid = [label for label in labels if label not in options]
        if not labels or invalid:
            raise QwenError(f"答题模型返回了无效选项：{labels}")
        return (
            labels,
            str(data.get("explanation", "")).strip(),
            float(data.get("confidence", 0.0) or 0.0),
        )

    def _chat(
        self, model: str, messages: list[dict[str, Any]], max_tokens: int
    ) -> str:
        payload = json.dumps(
            {
                "model": model,
                "messages": messages,
                "temperature": 0.1,
                "max_tokens": max_tokens,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        request = urllib.request.Request(
            self.endpoint,
            data=payload,
            method="POST",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "X-DashScope-Wait-Timeout": "30",
            },
        )

        last_error: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                with urllib.request.urlopen(
                    request, timeout=self.timeout_seconds
                ) as response:
                    body = json.loads(response.read().decode("utf-8"))
                content = body["choices"][0]["message"]["content"]
                if isinstance(content, list):
                    content = "".join(
                        str(item.get("text", ""))
                        for item in content
                        if isinstance(item, dict)
                    )
                if not isinstance(content, str) or not content.strip():
                    raise QwenError("模型响应中没有文本内容")
                return content
            except urllib.error.HTTPError as error:
                response_text = error.read().decode("utf-8", errors="replace")[:1000]
                last_error = QwenError(
                    f"DashScope HTTP {error.code}: {response_text}"
                )
                if error.code not in {408, 429, 500, 502, 503, 504}:
                    break
            except (
                urllib.error.URLError,
                http.client.HTTPException,
                ConnectionError,
                TimeoutError,
                OSError,
                KeyError,
                ValueError,
            ) as error:
                last_error = error
            if attempt + 1 < self.max_retries:
                wait_seconds = (2**attempt) + random.random()
                LOGGER.warning(
                    "通义千问调用失败（%d/%d）：%s；%.1f 秒后重试",
                    attempt + 1,
                    self.max_retries,
                    last_error,
                    wait_seconds,
                )
                time.sleep(wait_seconds)
        raise QwenError(f"调用通义千问失败：{last_error}") from last_error


def extract_json_object(text: str) -> dict[str, Any]:
    cleaned = re.sub(r"^\s*```(?:json)?\s*", "", text.strip(), flags=re.I)
    cleaned = re.sub(r"\s*```\s*$", "", cleaned)
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        if start < 0:
            raise QwenError("模型响应不含 JSON 对象")
        decoder = json.JSONDecoder()
        try:
            value, _ = decoder.raw_decode(cleaned[start:])
        except json.JSONDecodeError as error:
            raise QwenError(f"无法解析模型 JSON：{error}") from error
    if not isinstance(value, dict):
        raise QwenError("模型 JSON 顶层不是对象")
    return value


def _image_data_url(image: Image.Image) -> str:
    buffer = BytesIO()
    image.save(buffer, format="JPEG", quality=90, optimize=True)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return "data:image/jpeg;base64," + encoded
