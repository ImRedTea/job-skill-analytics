"""Потоковый импорт CSV-датасета вакансий, скачанного с Kaggle."""

import csv
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .base import BaseCollector


def _set_max_field_size() -> None:
    """Снимает стандартный лимит csv на длинные HTML-описания вакансий."""
    limit = sys.maxsize
    while True:
        try:
            csv.field_size_limit(limit)
            return
        except OverflowError:
            limit //= 10


class KaggleCsvCollector(BaseCollector):
    """Читает записи CSV как есть; обязательное поле ``id`` становится внешним ID."""

    def __init__(self, path: str | Path, source: str = "kaggle") -> None:
        self.path = Path(path)
        self.source = source

    def fetch(self) -> Iterator[dict[str, Any]]:
        if not self.path.is_file():
            raise FileNotFoundError(f"CSV-файл не найден: {self.path}")

        _set_max_field_size()
        with self.path.open("r", encoding="utf-8-sig", newline="") as file:
            reader = csv.DictReader(file)
            if not reader.fieldnames:
                raise ValueError("CSV-файл пуст или не содержит заголовок")
            if len(reader.fieldnames) != len(set(reader.fieldnames)):
                raise ValueError("CSV-файл содержит повторяющиеся названия колонок")
            if "id" not in reader.fieldnames:
                raise ValueError("В CSV-файле отсутствует обязательная колонка 'id'")

            for row in reader:
                if None in row:
                    raise ValueError(
                        f"Строка около позиции {reader.line_num} содержит "
                        "больше значений, чем колонок в заголовке"
                    )
                external_id = (row.get("id") or "").strip()
                if not external_id:
                    raise ValueError(
                        f"Пустой id в строке около позиции {reader.line_num}"
                    )

                # Сохраняем оригинальные названия колонок и значения без нормализации.
                row["id"] = external_id
                yield row
