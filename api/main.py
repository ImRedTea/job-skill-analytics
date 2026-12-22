"""FastAPI-сервис: граф навыков, зарплаты, подбор вакансий под навыки или CV.

Запуск:  VACANCY_DB=data/raw/vacancies.db uvicorn api.main:app --reload
"""

import io
import os
import sqlite3
from contextlib import asynccontextmanager, closing
from pathlib import Path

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
def skill_graph(name: str, limit: int = Query(15, ge=1, le=50)) -> dict:
    """Центральный навык + соседи с наибольшей P(сосед | навык) при lift > 1, и рёбра между соседями."""
    with closing(_connect()) as c:
        center = _skill_id(c, name)
        neighbours = c.execute(
            """
            SELECT CASE WHEN a = :s THEN b ELSE a END AS other,
                   CASE WHEN a = :s THEN conf_ab ELSE conf_ba END AS conf, lift, n
            FROM skill_pairs WHERE (a = :s OR b = :s) AND lift > 1
            ORDER BY conf DESC LIMIT :limit
            """,
            {"s": center, "limit": limit},
        ).fetchall()
        ids = [center] + [row[0] for row in neighbours]
        marks = ",".join("?" * len(ids))
        info = {
            sid: (n, cnt)
            for sid, n, cnt in c.execute(f"SELECT id, name, vacancy_count FROM skills WHERE id IN ({marks})", ids)
        }
        salary = dict(c.execute(
            f"SELECT skill_id, median FROM salary_stats WHERE grade = 'all' AND skill_id IN ({marks})", ids
        ))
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
        {"id": sid, "name": info[sid][0], "count": info[sid][1], "median_salary": salary.get(sid), "center": sid == center}
        for sid in ids
    ]
    return {"nodes": nodes, "edges": edges}


@app.get("/api/salaries")
def salaries(top: int = Query(25, ge=1, le=100), min_n: int = Query(5, ge=1)) -> dict:
    """Тепловая карта «навык × грейд → медиана ₽ на руки»."""
    with closing(_connect()) as c:
        top_skills = c.execute(
            "SELECT s.id, s.name FROM salary_stats ss JOIN skills s ON s.id = ss.skill_id "
            "WHERE ss.grade = 'all' AND s.category = 'hard' ORDER BY ss.n DESC LIMIT ?",
            (top,),
        ).fetchall()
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
    return {**rec.vacancy_json(item), "skills": [rec.skill_name[s] for s in item.skills]}


class RecommendRequest(BaseModel):
    skills: list[str] = Field(default_factory=list, description="навыки списком")
    text: str = Field("", description="или свободный текст / текст резюме")
    grade: str | None = None
    work_format: str | None = None
    top_k: int = Field(10, ge=1, le=50)


def _recommend(rec: Recommender, skills: list[str], text: str, grade, work_format, top_k) -> dict:
    ids, unknown = rec.resolve(skills)
    if text.strip():
        ids = list(dict.fromkeys(ids + rec.skills_from_text(text)))
    if not ids:
        raise HTTPException(422, "Не удалось распознать ни одного навыка")
    result = rec.recommend(ids, grade=grade or None, work_format=work_format or None, top_k=top_k)
    return {"recognized": [rec.skill_name[s] for s in ids], "unknown": unknown, **result}


@app.post("/api/recommend")
def recommend(body: RecommendRequest) -> dict:
    return _recommend(app.state.recommender, body.skills, body.text, body.grade, body.work_format, body.top_k)


@app.post("/api/recommend/cv")
async def recommend_cv(
    file: UploadFile = File(...),
    grade: str = Form(""),
    work_format: str = Form(""),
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
    return _recommend(app.state.recommender, [], text, grade, work_format, max(1, min(top_k, 50)))
