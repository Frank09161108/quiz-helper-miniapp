from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Point:
    x: int
    y: int

    @classmethod
    def from_value(cls, value: Any) -> "Point | None":
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            return None
        try:
            return cls(int(value[0]), int(value[1]))
        except (TypeError, ValueError):
            return None

    @classmethod
    def from_normalized(
        cls, value: Any, width: int, height: int
    ) -> "Point | None":
        point = cls.from_value(value)
        if point is None:
            return None
        if not (0 <= point.x <= 1000 and 0 <= point.y <= 1000):
            return None
        return cls(
            x=min(width - 1, round(point.x * width / 1000)),
            y=min(height - 1, round(point.y * height / 1000)),
        )


@dataclass(frozen=True)
class Action:
    name: str
    center: Point


@dataclass(frozen=True)
class Option:
    label: str
    text: str
    center: Point
    selected: bool = False


@dataclass(frozen=True)
class ResultItem:
    number: int
    question: str
    options: dict[str, str]
    correct_labels: list[str]
    explanation: str
    complete: bool


@dataclass
class Page:
    page: str
    width: int
    height: int
    header_title: str = ""
    confidence: float = 0.0
    question_number: int | None = None
    total_questions: int | None = None
    question_type: str = ""
    question: str = ""
    options: list[Option] = field(default_factory=list)
    actions: dict[str, Action] = field(default_factory=dict)
    result_items: list[ResultItem] = field(default_factory=list)
    answers_expanded: bool | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any], width: int, height: int) -> "Page":
        actions: dict[str, Action] = {}
        for raw in data.get("actions", []):
            if not isinstance(raw, dict):
                continue
            point = Point.from_normalized(raw.get("center"), width, height)
            name = str(raw.get("name", "")).strip()
            if name and point:
                actions[name] = Action(name=name, center=point)

        options: list[Option] = []
        for raw in data.get("options", []):
            if not isinstance(raw, dict):
                continue
            point = Point.from_normalized(raw.get("center"), width, height)
            label = str(raw.get("label", "")).strip().upper()
            if label and point:
                options.append(
                    Option(
                        label=label,
                        text=str(raw.get("text", "")).strip(),
                        center=point,
                        selected=bool(raw.get("selected", False)),
                    )
                )

        result_items: list[ResultItem] = []
        for raw in data.get("result_items", []):
            if not isinstance(raw, dict):
                continue
            try:
                number = int(raw.get("number"))
            except (TypeError, ValueError):
                continue
            raw_options = raw.get("options", {})
            parsed_options = (
                {str(k).upper(): str(v).strip() for k, v in raw_options.items()}
                if isinstance(raw_options, dict)
                else {}
            )
            labels = raw.get("correct_labels", [])
            if not isinstance(labels, list):
                labels = []
            result_items.append(
                ResultItem(
                    number=number,
                    question=str(raw.get("question", "")).strip(),
                    options=parsed_options,
                    correct_labels=[str(v).strip().upper() for v in labels],
                    explanation=str(raw.get("explanation", "")).strip(),
                    complete=bool(raw.get("complete", False)),
                )
            )

        return cls(
            page=str(data.get("page", "unknown")).strip().lower(),
            width=width,
            height=height,
            header_title=str(data.get("header_title", "")).strip(),
            confidence=float(data.get("confidence", 0.0) or 0.0),
            question_number=_optional_int(data.get("question_number")),
            total_questions=_optional_int(data.get("total_questions")),
            question_type=str(data.get("question_type", "")).strip().lower(),
            question=str(data.get("question", "")).strip(),
            options=options,
            actions=actions,
            result_items=result_items,
            answers_expanded=(
                data.get("answers_expanded")
                if isinstance(data.get("answers_expanded"), bool)
                else None
            ),
        )


def _optional_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None
