"""Контентные рекомендации вакансий по набору навыков + skill gap + подсказки из правил."""

import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np
from scipy import sparse
from sklearn.feature_extraction.text import TfidfTransformer
from sklearn.preprocessing import normalize

from pipeline.skills import SkillExtractor
from pipeline.skills.dictionary import clean

GRADE_BONUS = 0.05  # бонусы — небольшие сдвиги, а не фильтры: грейд и формат в данных шумные
FORMAT_BONUS = 0.03


@dataclass
class Vacancy:
    id: int
    title: str
    company: str | None
    city: str | None
    grade: str | None
    work_format: str
    salary_rub_mid: int | None
    salary_from_rub: int | None
    salary_to_rub: int | None
    url: str | None
    skills: list[int] = field(default_factory=list)


class Recommender:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.skill_name: dict[int, str] = {}
        self.skill_count: dict[int, int] = {}
        hard: set[int] = set()
        for sid, name, category, count in connection.execute(
            "SELECT id, name, category, vacancy_count FROM skills"
        ):
            self.skill_name[sid] = name
            self.skill_count[sid] = count
            if category == "hard":
                hard.add(sid)
        self.hard = hard
        self.alias_to_id = {alias: sid for alias, sid in connection.execute("SELECT alias, skill_id FROM skill_aliases")}
        for sid, name in self.skill_name.items():
            self.alias_to_id.setdefault(clean(name), sid)
        self.extractor = SkillExtractor.from_db(connection)

        skills_by_vacancy: dict[int, list[int]] = defaultdict(list)
        for vid, sid in connection.execute("SELECT vacancy_id, skill_id FROM vacancy_skills"):
            if sid in hard:
                skills_by_vacancy[vid].append(sid)

        self.vacancies: list[Vacancy] = []
        for row in connection.execute(
            "SELECT id, title, company, city, grade, work_format, salary_rub_mid, salary_from_rub, "
            "salary_to_rub, url FROM vacancies ORDER BY id"
        ):
            if row[0] in skills_by_vacancy:
                self.vacancies.append(Vacancy(*row, skills=skills_by_vacancy[row[0]]))
        self.by_id = {v.id: v for v in self.vacancies}

        # Матрица «вакансия × навык» с весами TF-IDF: редкие навыки весят больше частых (SQL, Git).
        self.columns = sorted(hard)
        self.col_index = {sid: j for j, sid in enumerate(self.columns)}
        rows, cols = [], []
        for i, vacancy in enumerate(self.vacancies):
            for sid in vacancy.skills:
                rows.append(i)
                cols.append(self.col_index[sid])
        binary = sparse.csr_matrix(
            (np.ones(len(rows)), (rows, cols)), shape=(len(self.vacancies), len(self.columns))
        )
        self.binary = binary
        self.tfidf = TfidfTransformer(norm=None, sublinear_tf=False).fit(binary)
        self.matrix = normalize(self.tfidf.transform(binary))

        self.rules = [
            (set(json.loads(a)), json.loads(c), conf, lift)
            for a, c, conf, lift in connection.execute(
                "SELECT antecedent, consequent, confidence, lift FROM skill_rules"
            )
        ]
        self.skill_salary = {
            self.skill_name[sid]: median
            for sid, median in connection.execute(
                "SELECT skill_id, median FROM salary_stats WHERE grade = 'all'"
            )
            if sid in self.skill_name
        }

    # --- разбор входа
    def resolve(self, names: list[str]) -> tuple[list[int], list[str]]:
        known, unknown = [], []
        for name in names:
            sid = self.alias_to_id.get(clean(name))
            if sid is None:
                found = self.extractor.extract(name)
                ids = [self.alias_to_id[clean(n)] for n in found if clean(n) in self.alias_to_id]
                if ids:
                    known.extend(ids)
                else:
                    unknown.append(name)
            else:
                known.append(sid)
        return list(dict.fromkeys(known)), unknown

    def skills_from_text(self, text: str) -> list[int]:
        return [self.alias_to_id[clean(n)] for n in self.extractor.extract(text) if clean(n) in self.alias_to_id]

    # --- рекомендации
    def recommend(
        self,
        skill_ids: list[int],
        grade: str | None = None,
        work_format: str | None = None,
        city: str | None = None,
        min_salary: int | None = None,
        top_k: int = 10,
    ) -> dict:
        user_hard = [sid for sid in skill_ids if sid in self.col_index]
        if not user_hard:
            return {"results": [], "suggestions": [], "salary_estimate": None}
        vector = sparse.csr_matrix(
            (np.ones(len(user_hard)), ([0] * len(user_hard), [self.col_index[s] for s in user_hard])),
            shape=(1, len(self.columns)),
        )
        vector = normalize(self.tfidf.transform(vector))
        cosine = (self.matrix @ vector.T).toarray().ravel()
        # Косинус завышает вакансии с 2–3 навыками, поэтому умножаем на долю навыков пользователя,
        # которые вакансия покрывает: score = cos · (0.5 + 0.5 · coverage).
        user_cols = [self.col_index[s] for s in user_hard]
        coverage = np.asarray(self.binary[:, user_cols].sum(axis=1)).ravel() / len(user_cols)
        scores = cosine * (0.5 + 0.5 * coverage)
        if grade:
            scores += GRADE_BONUS * np.array([v.grade == grade for v in self.vacancies])
        if work_format:
            scores += FORMAT_BONUS * np.array([v.work_format == work_format for v in self.vacancies])

        city_norm = city.strip().lower() if city and city.strip() else None
        user_set = set(user_hard)
        results = []
        matched_salaries: list[int] = []
        seen_titles = set()
        for i in np.argsort(-scores):
            if scores[i] <= 0 or (len(results) >= top_k and len(matched_salaries) >= 50):
                break
            vacancy = self.vacancies[i]
            if city_norm and (vacancy.city or "").lower() != city_norm:
                continue
            if min_salary is not None and (vacancy.salary_rub_mid is None or vacancy.salary_rub_mid < min_salary):
                continue
            key = (vacancy.title.lower(), vacancy.company)
            if key in seen_titles:  # одна и та же вакансия в разных городах
                continue
            seen_titles.add(key)
            if vacancy.salary_rub_mid is not None and len(matched_salaries) < 50:
                matched_salaries.append(vacancy.salary_rub_mid)
            if len(results) < top_k:
                matched = [s for s in vacancy.skills if s in user_set]
                missing = sorted((s for s in vacancy.skills if s not in user_set), key=lambda s: -self.skill_count[s])
                results.append({
                    **self.vacancy_json(vacancy),
                    "score": round(float(scores[i]), 3),
                    "matched": [self.skill_name[s] for s in matched],
                    "missing": [self.skill_name[s] for s in missing[:8]],
                })

        salary_estimate = None
        if matched_salaries:
            salary_estimate = {
                "n": len(matched_salaries),
                "median": int(np.median(matched_salaries)),
                "p25": int(np.percentile(matched_salaries, 25)),
                "p75": int(np.percentile(matched_salaries, 75)),
            }
        return {"results": results, "suggestions": self.suggest(user_set), "salary_estimate": salary_estimate}

    def suggest(self, user_ids: set[int], limit: int = 8) -> list[dict]:
        """«С вашим стеком чаще всего просят ещё X» — по правилам A → B, где A ⊆ навыки пользователя."""
        names = {self.skill_name[s] for s in user_ids}
        best: dict[str, dict] = {}
        for antecedent, consequent, confidence, lift in self.rules:
            if not antecedent <= names:
                continue
            for skill in consequent:
                if skill in names:
                    continue
                current = best.get(skill)
                if current is None or confidence > current["confidence"]:
                    best[skill] = {
                        "skill": skill,
                        "because": sorted(antecedent),
                        "confidence": round(confidence, 3),
                        "lift": round(lift, 2),
                        "median_salary": self.skill_salary.get(skill),
                    }
        return sorted(best.values(), key=lambda r: (-r["confidence"], -r["lift"]))[:limit]

    def vacancy_json(self, vacancy: Vacancy) -> dict:
        return {
            "id": vacancy.id,
            "title": vacancy.title,
            "company": vacancy.company,
            "city": vacancy.city,
            "grade": vacancy.grade,
            "work_format": vacancy.work_format,
            "salary_rub_mid": vacancy.salary_rub_mid,
            "salary_from_rub": vacancy.salary_from_rub,
            "salary_to_rub": vacancy.salary_to_rub,
            "url": vacancy.url,
        }
