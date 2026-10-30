"""Майнинг: ассоциативные правила (FP-Growth), пары навыков для графа, зарплатная статистика."""

import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from statistics import median

import numpy as np
import pandas as pd
from mlxtend.frequent_patterns import association_rules, fpgrowth
from scipy import sparse

from ..normalize.fields import GRADES

_SCHEMA = """
DROP TABLE IF EXISTS skill_rules;
DROP TABLE IF EXISTS skill_pairs;
DROP TABLE IF EXISTS salary_stats;
CREATE TABLE skill_rules (
    antecedent TEXT NOT NULL,   -- JSON-список имён навыков
    consequent TEXT NOT NULL,
    support REAL NOT NULL, confidence REAL NOT NULL, lift REAL NOT NULL
);
CREATE TABLE skill_pairs (
    a INTEGER NOT NULL, b INTEGER NOT NULL,      -- a < b
    n INTEGER NOT NULL,                          -- совместных вакансий
    conf_ab REAL NOT NULL, conf_ba REAL NOT NULL, lift REAL NOT NULL,
    PRIMARY KEY (a, b)
);
CREATE TABLE salary_stats (
    skill_id INTEGER NOT NULL, grade TEXT NOT NULL,   -- grade = 'all' для всех грейдов
    n INTEGER NOT NULL, median INTEGER NOT NULL, p25 INTEGER NOT NULL, p75 INTEGER NOT NULL,
    PRIMARY KEY (skill_id, grade)
);
"""


@dataclass(frozen=True)
class MiningStats:
    transactions: int
    itemsets: int
    rules: int
    pairs: int
    salary_cells: int


def load_transactions(connection: sqlite3.Connection) -> dict[int, set[int]]:
    transactions: dict[int, set[int]] = defaultdict(set)
    for vid, sid in connection.execute(
        "SELECT vs.vacancy_id, vs.skill_id FROM vacancy_skills vs "
        "JOIN skills s ON s.id = vs.skill_id WHERE s.category = 'hard'"
    ):
        transactions[vid].add(sid)
    return transactions


def mine_rules(
    transactions: list[set[str]],
    min_support: float = 0.01,
    min_confidence: float = 0.25,
    min_lift: float = 1.2,
    max_len: int = 3,
) -> tuple[int, pd.DataFrame]:
    items = sorted({item for t in transactions for item in t})
    index = {item: i for i, item in enumerate(items)}
    matrix = np.zeros((len(transactions), len(items)), dtype=bool)
    for row, transaction in enumerate(transactions):
        matrix[row, [index[i] for i in transaction]] = True
    frame = pd.DataFrame(matrix, columns=items)
    itemsets = fpgrowth(frame, min_support=min_support, use_colnames=True, max_len=max_len)
    if itemsets.empty:
        return 0, pd.DataFrame(columns=["antecedents", "consequents", "support", "confidence", "lift"])
    rules = association_rules(itemsets, metric="confidence", min_threshold=min_confidence)
    rules = rules[rules["lift"] >= min_lift].sort_values("lift", ascending=False)
    return len(itemsets), rules


def mine_pairs(transactions: list[set[int]], min_count: int = 20, min_lift: float = 1.0) -> list[tuple]:
    """Попарная совместная встречаемость через разреженное произведение XᵀX — для графа навыков."""
    items = sorted({i for t in transactions for i in t})
    col = {item: j for j, item in enumerate(items)}
    rows, cols = [], []
    for r, t in enumerate(transactions):
        rows.extend([r] * len(t))
        cols.extend(col[i] for i in t)
    x = sparse.csr_matrix((np.ones(len(rows), dtype=np.int32), (rows, cols)), shape=(len(transactions), len(items)))
    co = (x.T @ x).tocoo()
    freq = np.asarray(x.sum(axis=0)).ravel()
    n = len(transactions)
    pairs = []
    for i, j, c in zip(co.row, co.col, co.data):
        if i >= j or c < min_count:
            continue
        lift = c * n / (freq[i] * freq[j])
        if lift < min_lift:
            continue
        pairs.append((items[i], items[j], int(c), c / freq[i], c / freq[j], float(lift)))
    return pairs


def _quantile(values: list[int], q: float) -> int:
    return int(np.percentile(values, q))


def salary_stats(connection: sqlite3.Connection, min_n: int = 5) -> list[tuple]:
    by_cell: dict[tuple[int, str], list[int]] = defaultdict(list)
    for sid, grade, salary in connection.execute(
        "SELECT vs.skill_id, v.grade, v.salary_rub_mid FROM vacancy_skills vs "
        "JOIN vacancies v ON v.id = vs.vacancy_id WHERE v.salary_rub_mid IS NOT NULL"
    ):
        by_cell[(sid, "all")].append(salary)
        if grade in GRADES:
            by_cell[(sid, grade)].append(salary)
    return [
        (sid, grade, len(v), int(median(v)), _quantile(v, 25), _quantile(v, 75))
        for (sid, grade), v in by_cell.items()
        if len(v) >= min_n
    ]


def mine_all(database: str | Path, min_support: float = 0.01, min_pair_count: int = 20) -> MiningStats:
    with closing(sqlite3.connect(database)) as connection:
        connection.executescript(_SCHEMA)
        names = dict(connection.execute("SELECT id, name FROM skills"))
        by_vacancy = load_transactions(connection)
        id_transactions = [t for t in by_vacancy.values() if t]

        n_itemsets, rules = mine_rules([{names[i] for i in t} for t in id_transactions], min_support=min_support)
        connection.executemany(
            "INSERT INTO skill_rules VALUES (?, ?, ?, ?, ?)",
            [
                (
                    json.dumps(sorted(r.antecedents), ensure_ascii=False),
                    json.dumps(sorted(r.consequents), ensure_ascii=False),
                    float(r.support), float(r.confidence), float(r.lift),
                )
                for r in rules.itertuples()
            ],
        )
        pairs = mine_pairs(id_transactions, min_count=min_pair_count)
        connection.executemany("INSERT INTO skill_pairs VALUES (?, ?, ?, ?, ?, ?)", pairs)
        cells = salary_stats(connection)
        connection.executemany("INSERT INTO salary_stats VALUES (?, ?, ?, ?, ?, ?)", cells)
        connection.commit()
    return MiningStats(len(id_transactions), n_itemsets, len(rules), len(pairs), len(cells))
