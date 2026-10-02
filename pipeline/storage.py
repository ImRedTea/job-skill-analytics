"""Сохранение сырых вакансий в SQLite."""

import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .collectors.base import BaseCollector

_SCHEMA = """
CREATE TABLE IF NOT EXISTS raw_vacancies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    UNIQUE(source, external_id)
)
"""

_UPSERT = """
INSERT INTO raw_vacancies (source, external_id, payload, fetched_at)
VALUES (?, ?, ?, ?)
ON CONFLICT(source, external_id) DO UPDATE SET
    payload = excluded.payload,
    fetched_at = excluded.fetched_at
"""


@dataclass(frozen=True)
class CollectStats:
    processed: int


def _batched(rows: Iterable[dict[str, Any]], size: int) -> Iterator[list[dict[str, Any]]]:
    batch: list[dict[str, Any]] = []
    for row in rows:
        batch.append(row)
        if len(batch) == size:
            yield batch
            batch = []
    if batch:
        yield batch


def collect_vacancies(
    collector: BaseCollector,
    database: str | Path,
    *,
    batch_size: int = 1000,
    limit: int | None = None,
) -> CollectStats:
    """Потоково сохраняет записи и обновляет существующие при повторном импорте."""
    if batch_size < 1:
        raise ValueError("batch_size должен быть больше нуля")
    if limit is not None and limit < 1:
        raise ValueError("limit должен быть больше нуля")

    database = Path(database)
    database.parent.mkdir(parents=True, exist_ok=True)
    processed = 0

    with closing(sqlite3.connect(database)) as connection:
        connection.execute(_SCHEMA)
        rows = collector.fetch()
        for batch in _batched(rows, batch_size):
            values = []
            for row in batch:
                if limit is not None and processed >= limit:
                    break
                fetched_at = datetime.now(timezone.utc).isoformat()
                values.append(
                    (
                        collector.source,
                        str(row["id"]),
                        json.dumps(row, ensure_ascii=False),
                        fetched_at,
                    )
                )
                processed += 1

            if not values:
                break
            connection.executemany(_UPSERT, values)
            connection.commit()
            if limit is not None and processed >= limit:
                break

    return CollectStats(processed=processed)
