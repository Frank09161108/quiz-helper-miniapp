import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from wechat_quiz_bot.config import load_api_key


class ApiKeyLoadingTests(unittest.TestCase):
    def test_local_env_file_overrides_process_environment(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".env").write_text(
                "DASHSCOPE_API_KEY=sk-from-file\n", encoding="utf-8"
            )
            with patch.dict(
                os.environ, {"DASHSCOPE_API_KEY": "sk-from-process"}, clear=False
            ):
                value, source = load_api_key(root)
            self.assertEqual(value, "sk-from-file")
            self.assertEqual(source, str(root / ".env"))

    def test_empty_local_file_falls_back_to_environment(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".env").write_text("DASHSCOPE_API_KEY=\n", encoding="utf-8")
            with patch.dict(
                os.environ, {"DASHSCOPE_API_KEY": "sk-from-process"}, clear=False
            ):
                value, source = load_api_key(root)
            self.assertEqual(value, "sk-from-process")
            self.assertEqual(source, "环境变量 DASHSCOPE_API_KEY")


if __name__ == "__main__":
    unittest.main()
