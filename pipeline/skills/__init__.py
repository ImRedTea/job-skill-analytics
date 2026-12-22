"""Построение словаря навыков и их извлечение из текста вакансий."""

import json
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .curated import CURATED_SKILLS
from .dictionary import ALIASES, CASE_SENSITIVE_VARIANTS, canonical, clean, is_soft, searchable_in_text

_SCHEMA = """
DROP TABLE IF EXISTS vacancy_skills;
DROP TABLE IF EXISTS skill_aliases;
DROP TABLE IF EXISTS skills;
CREATE TABLE skills (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,          -- 'hard' | 'soft'
    tag_count INTEGER NOT NULL,      -- в скольких вакансиях встречается тегом
    vacancy_count INTEGER NOT NULL DEFAULT 0  -- тег или найден в тексте
);
CREATE TABLE skill_aliases (alias TEXT PRIMARY KEY, skill_id INTEGER NOT NULL REFERENCES skills(id));
CREATE TABLE vacancy_skills (
    vacancy_id INTEGER NOT NULL,
    skill_id INTEGER NOT NULL,
    source TEXT NOT NULL,            -- 'tag' | 'text' | 'tag+text'
    PRIMARY KEY (vacancy_id, skill_id)
);
CREATE TABLE IF NOT EXISTS metrics (key TEXT PRIMARY KEY, value REAL NOT NULL);
"""


def _group_key(tag: str) -> str:
    alias = canonical(tag)
    return clean(alias) if alias else clean(tag)


def build_dictionary(
    tag_lists: Iterable[list[str]], min_count: int = 15, include_curated: bool = False
) -> tuple[dict[str, dict], dict[str, str]]:
    """По тегам вакансий строит {каноническое имя: {...}} и {вариант: каноническое имя}."""
    counts: Counter[str] = Counter()
    spellings: dict[str, Counter[str]] = defaultdict(Counter)
    variants: dict[str, set[str]] = defaultdict(set)
    canonical_names: dict[str, str] = {}
    for tags in tag_lists:
        for key in {_group_key(tag) for tag in tags if tag.strip()}:
            counts[key] += 1
        for tag in tags:
            if tag.strip():
                key = _group_key(tag)
                spellings[key][tag.strip()] += 1
                if alias := canonical(tag):
                    canonical_names[key] = alias
                variants[key].add(clean(tag))

    skills: dict[str, dict] = {}
    alias_map: dict[str, str] = {}
    for key, count in counts.items():
        if count < min_count:
            continue
        name = canonical_names.get(key) or spellings[key].most_common(1)[0][0]
        skills[name] = {"category": "soft" if is_soft(name) else "hard", "tag_count": count}
        for variant in variants[key] | {key}:
            alias_map[variant] = name
    if include_curated:
        for name in CURATED_SKILLS:
            skills.setdefault(name, {"category": "hard", "tag_count": 0})
            alias_map[clean(name)] = name
    for alias, name in ALIASES.items():
        if name in skills:
            alias_map[alias] = name
    return skills, alias_map


class SkillExtractor:
    """Ищет в тексте варианты написания hard-навыков (словарный NER)."""

    _LEFT = r"(?<![\w+#/])"
    _RIGHT = r"(?![\w+#])"

    def __init__(self, alias_map: dict[str, str], hard_skills: set[str]) -> None:
        self.lookup: dict[str, str] = {}
        insensitive, sensitive = [], []
        for variant, name in alias_map.items():
            if name not in hard_skills or len(variant) < 2 or len(variant) > 60:
                continue
            if not searchable_in_text(variant):
                continue
            if variant in CASE_SENSITIVE_VARIANTS:
                exact = CASE_SENSITIVE_VARIANTS[variant]
                if exact:
                    self.lookup[exact] = name
                    sensitive.append(exact)
                continue
            self.lookup[variant] = name
            insensitive.append(variant)
        self._ci = self._compile(insensitive, re.IGNORECASE)
        self._cs = self._compile(sensitive, 0)

    def _compile(self, variants: list[str], flags: int) -> re.Pattern | None:
        if not variants:
            return None
        parts = [re.escape(v).replace(r"\ ", r"\s+") for v in sorted(set(variants), key=len, reverse=True)]
        return re.compile(self._LEFT + "(?:" + "|".join(parts) + ")" + self._RIGHT, flags)

    def extract(self, text: str) -> set[str]:
        found: set[str] = set()
        if self._ci:
            for match in self._ci.finditer(text):
                name = self.lookup.get(clean(match.group(0)))
                if name:
                    found.add(name)
        if self._cs:
            for match in self._cs.finditer(text):
                found.add(self.lookup[match.group(0)])
        return found

    @classmethod
    def from_db(cls, connection: sqlite3.Connection) -> "SkillExtractor":
        alias_map = dict(connection.execute(
            "SELECT a.alias, s.name FROM skill_aliases a JOIN skills s ON s.id = a.skill_id"
        ))
        hard = {name for (name,) in connection.execute("SELECT name FROM skills WHERE category = 'hard'")}
        return cls(alias_map, hard)


@dataclass(frozen=True)
class SkillStats:
    skills: int
    hard_skills: int
    links: int
    eval_vacancies: int
    precision: float
    recall: float
    f1: float


def extract_all(database: str | Path, min_count: int = 15) -> SkillStats:
    with closing(sqlite3.connect(database)) as connection:
        connection.executescript(_SCHEMA)
        rows = connection.execute("SELECT id, title, key_skills, description FROM vacancies").fetchall()
        tag_lists = {vid: json.loads(tags) for vid, _, tags, _ in rows}

        skills, alias_map = build_dictionary(tag_lists.values(), min_count=min_count, include_curated=True)
        hard = {name for name, info in skills.items() if info["category"] == "hard"}
        connection.executemany(
            "INSERT INTO skills (name, category, tag_count) VALUES (?, ?, ?)",
            [(name, info["category"], info["tag_count"]) for name, info in skills.items()],
        )
        ids = dict(connection.execute("SELECT name, id FROM skills"))
        connection.executemany(
            "INSERT INTO skill_aliases (alias, skill_id) VALUES (?, ?)",
            [(alias, ids[name]) for alias, name in alias_map.items()],
        )

        extractor = SkillExtractor(alias_map, hard)
        links = []
        tp = fp = fn = evaluated = 0
        for vid, title, _, description in rows:
            tagged = {alias_map[clean(t)] for t in tag_lists[vid] if clean(t) in alias_map}
            from_text = extractor.extract(f"{title}\n{description}")
            # Оценка словарного NER: теги работодателя — неполный «эталон» для hard-навыков.
            gold = tagged & hard
            if gold:
                evaluated += 1
                tp += len(from_text & gold)
                fp += len(from_text - gold)
                fn += len(gold - from_text)
            for name in tagged | from_text:
                source = "tag+text" if name in tagged and name in from_text else ("tag" if name in tagged else "text")
                links.append((vid, ids[name], source))
        connection.executemany("INSERT INTO vacancy_skills VALUES (?, ?, ?)", links)
        connection.execute(
            "UPDATE skills SET vacancy_count = (SELECT COUNT(*) FROM vacancy_skills vs WHERE vs.skill_id = skills.id)"
        )

        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        connection.executemany(
            "INSERT OR REPLACE INTO metrics VALUES (?, ?)",
            [("ner_precision", precision), ("ner_recall", recall), ("ner_f1", f1), ("ner_eval_vacancies", evaluated)],
        )
        connection.commit()
    return SkillStats(len(skills), len(hard), len(links), evaluated, precision, recall, f1)
