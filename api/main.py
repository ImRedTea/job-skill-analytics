"""FastAPI-сервис: граф навыков, зарплаты, подбор вакансий под навыки или CV.

Запуск:  VACANCY_DB=data/raw/vacancies.db uvicorn api.main:app --reload
"""

import io
import os
import sqlite3
from collections import defaultdict
from contextlib import asynccontextmanager, closing
from pathlib import Path
from statistics import median

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from pipeline.normalize.fields import GRADES
from pipeline.skills.dictionary import clean

from .recommender import Recommender

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
MAX_CV_BYTES = 5 * 1024 * 1024


def _db_path() -> Path:
    return Path(os.environ.get("VACANCY_DB", "data/raw/vacancies.db"))


def _connect() -> sqlite3.Connection:
    return sqlite3.connect(f"file:{_db_path()}?mode=ro", uri=True, check_same_thread=False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not _db_path().is_file():
        raise RuntimeError(f"База не найдена: {_db_path()}. Запустите pipeline: collect, затем all.")
    with closing(_connect()) as connection:
        app.state.recommender = Recommender(connection)
    yield


app = FastAPI(title="Агрегатор вакансий и навыков", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


@app.get("/api/stats")
def stats() -> dict:
    with closing(_connect()) as c:
        metrics = dict(c.execute("SELECT key, value FROM metrics"))
        return {
            "vacancies": c.execute("SELECT COUNT(*) FROM vacancies").fetchone()[0],
            "with_salary": c.execute("SELECT COUNT(*) FROM vacancies WHERE salary_rub_mid IS NOT NULL").fetchone()[0],
            "skills": c.execute("SELECT COUNT(*) FROM skills WHERE category = 'hard'").fetchone()[0],
            "rules": c.execute("SELECT COUNT(*) FROM skill_rules").fetchone()[0],
            "ner": {k[4:]: round(v, 3) for k, v in metrics.items() if k.startswith("ner_")},
        }


def _summarize(buckets: dict[str, list], keys: list[str] | None = None) -> list[dict]:
    items = [(k, buckets[k]) for k in keys if k in buckets] if keys else list(buckets.items())
    return [
        {
            "key": k,
            "count": info[0],
            "median_salary": int(median(info[1])) if info[1] else None,
        }
        for k, info in items
    ]


@app.get("/api/overview")
def overview() -> dict:
    """Агрегированная статистика рынка: грейды, форматы работы, города и топ-навыки."""
    grades: dict[str, list] = defaultdict(lambda: [0, []])
    formats: dict[str, list] = defaultdict(lambda: [0, []])
    cities: dict[str, list] = defaultdict(lambda: [0, []])
    with closing(_connect()) as c:
        for grade, fmt, city, sal in c.execute("SELECT grade, work_format, city, salary_rub_mid FROM vacancies"):
            g_key = grade if grade in GRADES else "unspecified"
            grades[g_key][0] += 1
            formats[fmt][0] += 1
            if city:
                cities[city][0] += 1
            if sal is not None:
                grades[g_key][1].append(sal)
                formats[fmt][1].append(sal)
                if city:
                    cities[city][1].append(sal)
        top_skills = [
            {"name": n, "count": cnt, "median_salary": med}
            for n, cnt, med in c.execute(
                "SELECT s.name, s.vacancy_count, ss.median FROM skills s "
                "LEFT JOIN salary_stats ss ON ss.skill_id = s.id AND ss.grade = 'all' "
                "WHERE s.category = 'hard' ORDER BY s.vacancy_count DESC LIMIT 15"
            )
        ]
    top_cities = sorted(cities.items(), key=lambda kv: -kv[1][0])[:10]
    return {
        "grades": _summarize(grades, [*GRADES, "unspecified"]),
        "work_formats": sorted(_summarize(formats), key=lambda r: -r["count"]),
        "top_cities": _summarize(dict(top_cities)),
        "top_skills": top_skills,
    }


@app.get("/api/skills")
def skills(q: str = "", limit: int = Query(20, ge=1, le=200)) -> list[dict]:
    with closing(_connect()) as c:
        rows = c.execute(
            "SELECT name, vacancy_count FROM skills WHERE category = 'hard' AND name LIKE ? "
            "ORDER BY vacancy_count DESC LIMIT ?",
            (f"%{q}%", limit),
        ).fetchall()
    return [{"name": n, "count": cnt} for n, cnt in rows]


def _skill_id(c: sqlite3.Connection, name: str) -> int:
    row = c.execute("SELECT skill_id FROM skill_aliases WHERE alias = ?", (clean(name),)).fetchone()
    row = row or c.execute("SELECT id FROM skills WHERE lower(name) = ?", (name.lower(),)).fetchone()
    if not row:
        raise HTTPException(404, f"Навык не найден: {name}")
    return row[0]


@app.get("/api/skills/{name}/graph")
def skill_graph(
    name: str,
    limit: int = Query(15, ge=1, le=50),
    min_lift: float = Query(1.0, ge=1.0),
    min_conf: float = Query(0.0, ge=0.0, le=1.0),
) -> dict:
    """Центральный навык + соседи с наибольшей P(сосед | навык) при lift >= min_lift, и рёбра между соседями."""
    with closing(_connect()) as c:
        center = _skill_id(c, name)
        neighbours = c.execute(
            """
            SELECT CASE WHEN a = :s THEN b ELSE a END AS other,
                   CASE WHEN a = :s THEN conf_ab ELSE conf_ba END AS conf, lift, n
            FROM skill_pairs
            WHERE (a = :s OR b = :s) AND lift >= :min_lift
              AND (CASE WHEN a = :s THEN conf_ab ELSE conf_ba END) >= :min_conf
            ORDER BY conf DESC LIMIT :limit
            """,
            {"s": center, "limit": limit, "min_lift": min_lift, "min_conf": min_conf},
        ).fetchall()
        ids = [center] + [row[0] for row in neighbours]
        marks = ",".join("?" * len(ids))
        info = {
            sid: (n, cnt)
            for sid, n, cnt in c.execute(f"SELECT id, name, vacancy_count FROM skills WHERE id IN ({marks})", ids)
        }
        salary = {
            sid: (med, p25, p75)
            for sid, med, p25, p75 in c.execute(
                f"SELECT skill_id, median, p25, p75 FROM salary_stats WHERE grade = 'all' AND skill_id IN ({marks})", ids
            )
        }
        edges = [
            {"source": center, "target": other, "confidence": round(conf, 3), "lift": round(lift, 2), "n": n}
            for other, conf, lift, n in neighbours
        ]
        edges += [
            {"source": a, "target": b, "confidence": round(max(ca, cb), 3), "lift": round(lift, 2), "n": n}
            for a, b, n, ca, cb, lift in c.execute(
                f"SELECT a, b, n, conf_ab, conf_ba, lift FROM skill_pairs WHERE a IN ({marks}) AND b IN ({marks}) "
                f"AND a != ? AND b != ? AND lift > 1.5",
                [*ids, *ids, center, center],
            )
        ]
    nodes = [
        {
            "id": sid,
            "name": info[sid][0],
            "count": info[sid][1],
            "median_salary": salary[sid][0] if sid in salary else None,
            "p25": salary[sid][1] if sid in salary else None,
            "p75": salary[sid][2] if sid in salary else None,
            "center": sid == center,
        }
        for sid in ids
    ]
    return {"nodes": nodes, "edges": edges}


@app.get("/api/salaries")
def salaries(
    top: int = Query(25, ge=1, le=100),
    min_n: int = Query(5, ge=1),
    q: str = "",
    sort: str = Query("count", pattern="^(count|salary)$"),
) -> dict:
    """Тепловая карта «навык × грейд → медиана ₽ на руки»."""
    order_col = "ss.median DESC" if sort == "salary" else "ss.n DESC"
    with closing(_connect()) as c:
        top_skills = c.execute(
            f"SELECT s.id, s.name FROM salary_stats ss JOIN skills s ON s.id = ss.skill_id "
            f"WHERE ss.grade = 'all' AND s.category = 'hard' AND s.name LIKE ? AND ss.n >= ? "
            f"ORDER BY {order_col} LIMIT ?",
            (f"%{q.strip()}%", min_n, top),
        ).fetchall()
        if not top_skills:
            return {"grades": [*GRADES, "all"], "rows": []}
        ids = [sid for sid, _ in top_skills]
        marks = ",".join("?" * len(ids))
        cells = c.execute(
            f"SELECT skill_id, grade, n, median, p25, p75 FROM salary_stats WHERE skill_id IN ({marks}) AND n >= ?",
            [*ids, min_n],
        ).fetchall()
    grid = {(sid, g): {"n": n, "median": m, "p25": p25, "p75": p75} for sid, g, n, m, p25, p75 in cells}
    grades = [*GRADES, "all"]
    return {
        "grades": grades,
        "rows": [{"skill": name, "cells": [grid.get((sid, g)) for g in grades]} for sid, name in top_skills],
    }


@app.get("/api/vacancies/{vacancy_id}")
def vacancy(vacancy_id: int) -> dict:
    rec: Recommender = app.state.recommender
    item = rec.by_id.get(vacancy_id)
    if not item:
        raise HTTPException(404, "Вакансия не найдена")
    with closing(_connect()) as c:
        row = c.execute("SELECT description FROM vacancies WHERE id = ?", (vacancy_id,)).fetchone()
    return {
        **rec.vacancy_json(item),
        "skills": [rec.skill_name[s] for s in item.skills],
        "description": row[0] if row else "",
    }


class RecommendRequest(BaseModel):
    skills: list[str] = Field(default_factory=list, description="навыки списком")
    text: str = Field("", description="или свободный текст / текст резюме")
    grade: str | None = None
    work_format: str | None = None
    city: str | None = None
    min_salary: int | None = Field(None, ge=0)
    top_k: int = Field(10, ge=1, le=50)


def _recommend(
    rec: Recommender, skills: list[str], text: str, grade, work_format, city, min_salary, top_k
) -> dict:
    ids, unknown = rec.resolve(skills)
    if text.strip():
        ids = list(dict.fromkeys(ids + rec.skills_from_text(text)))
    if not ids:
        raise HTTPException(422, "Не удалось распознать ни одного навыка")
    result = rec.recommend(
        ids,
        grade=grade or None,
        work_format=work_format or None,
        city=city or None,
        min_salary=min_salary,
        top_k=top_k,
    )
    return {"recognized": [rec.skill_name[s] for s in ids], "unknown": unknown, **result}


@app.post("/api/recommend")
def recommend(body: RecommendRequest) -> dict:
    return _recommend(
        app.state.recommender,
        body.skills,
        body.text,
        body.grade,
        body.work_format,
        body.city,
        body.min_salary,
        body.top_k,
    )


@app.post("/api/recommend/cv")
async def recommend_cv(
    file: UploadFile = File(...),
    grade: str = Form(""),
    work_format: str = Form(""),
    city: str = Form(""),
    min_salary: int | None = Form(None),
    top_k: int = Form(10),
) -> dict:
    data = await file.read(MAX_CV_BYTES + 1)
    if len(data) > MAX_CV_BYTES:
        raise HTTPException(413, "Файл больше 5 МБ")
    name = (file.filename or "").lower()
    if name.endswith(".pdf"):
        import pdfplumber

        try:
            with pdfplumber.open(io.BytesIO(data)) as pdf:
                text = "\n".join(page.extract_text() or "" for page in pdf.pages)
        except Exception as error:  # битый PDF
            raise HTTPException(422, f"Не удалось прочитать PDF: {error}") from error
    else:
        text = data.decode("utf-8", errors="replace")
    return _recommend(
        app.state.recommender, [], text, grade, work_format, city, min_salary, max(1, min(top_k, 50))
    )
