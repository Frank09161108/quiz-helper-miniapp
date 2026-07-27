from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .config import ConfigError, load_api_key, load_settings, validate_for_run
from .database import QuestionBank
from .qwen import QwenClient
from .runner import QuizRunner, import_result_image
from .windows import WindowController, list_visible_windows


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="微信小程序每周答题助手")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("list-windows", help="列出可用于匹配的小程序窗口")
    for name, help_text in (
        ("check-api", "检查 DASHSCOPE_API_KEY 和模型连通性"),
        ("init-db", "初始化 SQLite 题库"),
        ("show-db", "显示题库统计"),
        ("deduplicate-db", "合并 SQLite 题库中的历史重复题目"),
        ("rollback-answer-updates", "用审计日志中的旧答案恢复题库"),
        ("run", "执行一次登录、答题和成绩回填"),
    ):
        command = subparsers.add_parser(name, help=help_text)
        command.add_argument(
            "--config", type=Path, default=Path("config.toml"), help="配置文件路径"
        )

    importer = subparsers.add_parser(
        "import-result-image", help="从一张长成绩截图导入平台正确答案"
    )
    importer.add_argument("image", type=Path, help="成绩截图路径")
    importer.add_argument(
        "--config", type=Path, default=Path("config.toml"), help="配置文件路径"
    )
    seed_importer = subparsers.add_parser(
        "import-seed", help="从已人工核对的 JSON 导入平台正确答案"
    )
    seed_importer.add_argument("seed", type=Path, help="种子 JSON 路径")
    seed_importer.add_argument(
        "--config", type=Path, default=Path("config.toml"), help="配置文件路径"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    args = build_parser().parse_args(argv)
    try:
        if args.command == "list-windows":
            windows = list_visible_windows()
            if not windows:
                print("没有发现尺寸大于 200x200 的可见窗口。")
                return 1
            for window in windows:
                print(
                    f"{window.title}\t{window.width}x{window.height}\t"
                    f"({window.left},{window.top})"
                )
            return 0

        settings = load_settings(args.config)
        if args.command == "init-db":
            with QuestionBank(settings.database_path) as bank:
                print(f"题库已初始化：{settings.database_path}（{bank.count()} 道）")
            return 0
        if args.command == "show-db":
            with QuestionBank(settings.database_path) as bank:
                print(
                    f"平台确认题目：{bank.count()} 道；"
                    f"历史答案更新日志：{bank.update_log_count()} 条；"
                    f"待人工确认：{bank.pending_update_count()} 条"
                )
            return 0
        if args.command == "deduplicate-db":
            with QuestionBank(settings.database_path) as bank:
                removed, answer_updates = bank.deduplicate()
                print(
                    f"已合并 {removed} 条重复记录，其中 {answer_updates} 条答案差异"
                    "已输出到待确认 JSON；"
                    f"题库现有 {bank.count()} 道。"
                )
            return 0
        if args.command == "rollback-answer-updates":
            with QuestionBank(settings.database_path) as bank:
                restored, skipped = bank.rollback_logged_updates()
                print(
                    f"已恢复 {restored} 道题的旧答案，跳过 {skipped} 条"
                    "当前状态不匹配的历史日志；历史日志已保留。"
                )
            return 0
        if args.command == "import-seed":
            if not args.seed.exists():
                raise ConfigError(f"找不到种子文件：{args.seed}")
            raw_items = json.loads(args.seed.read_text(encoding="utf-8-sig"))
            if not isinstance(raw_items, list):
                raise ConfigError("种子 JSON 顶层必须是数组")
            with QuestionBank(settings.database_path) as bank:
                for raw in raw_items:
                    if not isinstance(raw, dict):
                        raise ConfigError("种子 JSON 中存在非对象条目")
                    bank.upsert_verified(
                        str(raw.get("question", "")),
                        {
                            str(key).upper(): str(value)
                            for key, value in dict(raw.get("options", {})).items()
                        },
                        [str(value).upper() for value in raw.get("correct_labels", [])],
                        str(raw.get("explanation", "")),
                    )
                print(f"已校验 {len(raw_items)} 道；题库共 {bank.count()} 道。")
            return 0

        api_key, source = load_api_key(settings.project_root)
        print(f"API Key 来源：{source}")
        client = QwenClient(
            api_key=api_key,
            base_url=settings.base_url,
            vision_model=settings.vision_model,
            answer_model=settings.answer_model,
            timeout_seconds=settings.timeout_seconds,
            max_retries=settings.max_retries,
        )
        if args.command == "check-api":
            print(f"模型响应：{client.check()}")
            return 0
        if args.command == "import-result-image":
            if not args.image.exists():
                raise ConfigError(f"找不到成绩截图：{args.image}")
            with QuestionBank(settings.database_path) as bank:
                count, chunks = import_result_image(args.image, client, bank)
                print(
                    f"解析 {chunks} 个截图分片，完整识别 {count} 道平台确认题目；"
                    f"题库共 {bank.count()} 道。"
                )
            return 0
        if args.command == "run":
            validate_for_run(settings)
            with QuestionBank(settings.database_path) as bank:
                runner = QuizRunner(
                    settings,
                    client,
                    bank,
                    WindowController(
                        settings.window_title_keyword, dry_run=settings.dry_run
                    ),
                )
                return runner.run()
        raise ConfigError(f"未知命令：{args.command}")
    except (ConfigError, RuntimeError) as error:
        logging.error("%s", error)
        return 1
if __name__ == "__main__":
    sys.exit(main())
