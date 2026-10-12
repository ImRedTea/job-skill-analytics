"""Нормализация сырых записей raw_vacancies → vacancies."""

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .fields import detect_grade, detect_work_format, is_it_vacancy, strip_html
from .salary import normalize_salary

_SCHEMA = """
DROP TABLE IF EXISTS vacancies;
CREATE TABLE vacancies (
    id INTEGER PRIMARY KEY,
    raw_id INTEGER NOT NULL UNIQUE,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    title TEXT NOT NULL,
    company TEXT,
    city TEXT,
    salary_from_rub INTEGER,
    salary_to_rub INTEGER,
    salary_rub_mid INTEGER,
    grade TEXT,
    grade_source TEXT NOT NULL,
    work_format TEXT NOT NULL,
    key_skills TEXT NOT NULL,
    description TEXT NOT NULL,
    published_at TEXT,
    url TEXT
);
"""

_INSERT = """
INSERT INTO vacancies (
    raw_id, source, external_id, title, company, city,
    salary_from_rub, salary_to_rub, salary_rub_mid,
    grade, grade_source, work_format, key_skills, description, published_at, url
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


@dataclass(frozen=True)
class NormalizeStats:
    total: int
    kept: int
    with_salary: int


def normalize_row(payload: dict) -> tuple | None:
    """Одна сырая запись hh → кортеж полей vacancies (без raw_id/source/external_id) или None."""
    if not is_it_vacancy(payload.get("specializations")):
        return None
    title = (payload.get("name") or "").strip()
    description = strip_html(payload.get("description"))
    salary = normalize_salary(
        payload.get("salary_from"),
        payload.get("salary_to"),
        payload.get("salary_currency"),
        payload.get("salary_gross"),
    )
    grade, grade_source = detect_grade(title, payload.get("experience_id"))
    work_format = detect_work_format(payload.get("schedule_id"), title, description)
    key_skills = [s.strip() for s in (payload.get("key_skills") or "").splitlines() if s.strip()]
    return (
        title,
        payload.get("employer_name") or None,
        payload.get("area_name") or None,
        salary.from_rub,
        salary.to_rub,
        salary.mid_rub,
        grade,
        grade_source,
        work_format,
        json.dumps(key_skills, ensure_ascii=False),
        description,
        payload.get("published_at") or None,
        payload.get("alternate_url") or None,
    )


def normalize_all(database: str | Path, batch_size: int = 2000) -> NormalizeStats:
    total = kept = with_salary = 0
    with closing(sqlite3.connect(database)) as connection:
        connection.executescript(_SCHEMA)
        reader = connection.cursor()
        reader.execute("SELECT id, source, external_id, payload FROM raw_vacancies ORDER BY id")
        while True:
            rows = reader.fetchmany(batch_size)
            if not rows:
                break
            values = []
            for raw_id, source, external_id, payload in rows:
                total += 1
                normalized = normalize_row(json.loads(payload))
                if normalized is None:
                    continue
                kept += 1
                with_salary += normalized[5] is not None
                values.append((raw_id, source, external_id, *normalized))
            connection.executemany(_INSERT, values)
        connection.commit()
    return NormalizeStats(total=total, kept=kept, with_salary=with_salary)
