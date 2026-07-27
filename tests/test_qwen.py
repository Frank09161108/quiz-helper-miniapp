import http.client
import json
import unittest
from unittest.mock import patch

from wechat_quiz_bot.qwen import (
    ANSWER_PROMPT,
    QwenClient,
    QwenError,
    extract_json_object,
)


class FakeResponse:
    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def read(self) -> bytes:
        return json.dumps(
            {"choices": [{"message": {"content": "连接成功"}}]}
        ).encode("utf-8")


class QwenParsingTests(unittest.TestCase):
    def test_extracts_fenced_json(self) -> None:
        self.assertEqual(
            extract_json_object('```json\n{"answer_labels":["A"]}\n```'),
            {"answer_labels": ["A"]},
        )

    def test_extracts_json_after_short_prefix(self) -> None:
        self.assertEqual(
            extract_json_object('结果如下：{"page":"question"}'),
            {"page": "question"},
        )

    def test_rejects_non_json(self) -> None:
        with self.assertRaises(QwenError):
            extract_json_object("无法识别")

    def test_answer_prompt_formats_question_without_treating_json_as_field(
        self,
    ) -> None:
        prompt = ANSWER_PROMPT.format(
            question_type="single",
            question="示例题目",
            options="A. 正确\nB. 错误",
        )
        self.assertIn('{"answer_labels":["A"]', prompt)
        self.assertIn("题干：示例题目", prompt)

    def test_remote_disconnect_is_retried(self) -> None:
        client = QwenClient(
            api_key="test",
            base_url="https://example.invalid/v1",
            vision_model="vision",
            answer_model="text",
            max_retries=3,
        )
        with (
            patch(
                "urllib.request.urlopen",
                side_effect=[
                    http.client.RemoteDisconnected("closed"),
                    FakeResponse(),
                ],
            ) as urlopen,
            patch("wechat_quiz_bot.qwen.time.sleep"),
        ):
            self.assertEqual(client.check(), "连接成功")
        self.assertEqual(urlopen.call_count, 2)


if __name__ == "__main__":
    unittest.main()
