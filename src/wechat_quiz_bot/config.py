from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    project_root: Path
    employee_name: str
    employee_password: str
    remember_password: bool
    window_title_keyword: str
    base_url: str
    vision_model: str
    answer_model: str
    timeout_seconds: int
    max_retries: int
    page_wait_seconds: float
    question_load_wait_seconds: float
    question_ready_max_attempts: int
    option_click_wait_seconds: float
    multi_first_option_wait_seconds: float
    selection_verify_attempts: int
    low_confidence_retries: int
    result_expand_wait_seconds: float
    max_steps: int
    dry_run: bool
    save_screenshots: bool
    database_path: Path
    artifacts_path: Path


def load_settings(config_path: Path) -> Settings:
    config_path = config_path.resolve()
    if not config_path.exists():
        raise ConfigError(
            f"找不到配置文件：{config_path}。请复制 config.example.toml 为 config.toml 后填写。"
        )
    with config_path.open("rb") as file:
        raw = tomllib.load(file)

    root = config_path.parent
    account = _section(raw, "account")
    window = _section(raw, "window")
    qwen = _section(raw, "qwen")
    automation = _section(raw, "automation")
    name = os.getenv("QUIZ_EMPLOYEE_NAME") or str(account.get("employee_name", "")).strip()
    password = os.getenv("QUIZ_EMPLOYEE_PASSWORD") or str(
        account.get("employee_password", "")
    ).strip()

    return Settings(
        project_root=root,
        employee_name=name,
        employee_password=password,
        remember_password=bool(account.get("remember_password", True)),
        window_title_keyword=str(window.get("title_keyword", "")).strip(),
        base_url=str(
            qwen.get(
                "base_url", "https://dashscope.aliyuncs.com/compatible-mode/v1"
            )
        ).rstrip("/"),
        vision_model=str(qwen.get("vision_model", "qwen3-vl-plus")).strip(),
        answer_model=str(qwen.get("answer_model", "qwen-plus")).strip(),
        timeout_seconds=int(qwen.get("timeout_seconds", 120)),
        max_retries=int(qwen.get("max_retries", 3)),
        page_wait_seconds=float(automation.get("page_wait_seconds", 2.0)),
        question_load_wait_seconds=float(
            automation.get("question_load_wait_seconds", 6.0)
        ),
        question_ready_max_attempts=int(
            automation.get("question_ready_max_attempts", 5)
        ),
        option_click_wait_seconds=float(
            automation.get("option_click_wait_seconds", 0.8)
        ),
        multi_first_option_wait_seconds=float(
            automation.get("multi_first_option_wait_seconds", 2.0)
        ),
        selection_verify_attempts=int(
            automation.get("selection_verify_attempts", 3)
        ),
        low_confidence_retries=int(
            automation.get("low_confidence_retries", 3)
        ),
        result_expand_wait_seconds=float(
            automation.get("result_expand_wait_seconds", 5.0)
        ),
        max_steps=int(automation.get("max_steps", 80)),
        dry_run=bool(automation.get("dry_run", False)),
        save_screenshots=bool(automation.get("save_screenshots", True)),
        database_path=root / "data" / "question_bank.sqlite3",
        artifacts_path=root / "artifacts",
    )


def load_api_key(project_root: Path) -> tuple[str, str]:
    env_file = project_root / ".env"
    if env_file.exists():
        for raw_line in env_file.read_text(encoding="utf-8-sig").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            if key.strip() == "DASHSCOPE_API_KEY":
                parsed = value.strip().strip('"').strip("'")
                if parsed and parsed != "sk-请替换":
                    return parsed, str(env_file)

    env_value = os.getenv("DASHSCOPE_API_KEY", "").strip()
    if env_value:
        return env_value, "环境变量 DASHSCOPE_API_KEY"
    raise ConfigError(
        "未读取到 DASHSCOPE_API_KEY。请设置环境变量，或复制 .env.example 为 .env 后填写。"
    )


def validate_for_run(settings: Settings) -> None:
    missing: list[str] = []
    if not settings.window_title_keyword:
        missing.append("window.title_keyword")
    if not settings.employee_name or settings.employee_name == "请填写姓名":
        missing.append("account.employee_name")
    if not settings.employee_password:
        missing.append("account.employee_password")
    if missing:
        raise ConfigError("以下配置尚未填写：" + "、".join(missing))


def _section(raw: dict[str, Any], name: str) -> dict[str, Any]:
    value = raw.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError(f"配置节 [{name}] 格式错误")
    return value
