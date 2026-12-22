"""Формирование и оценка независимой ручной разметки навыков."""

import argparse
import json
import random
import re
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

from . import SkillExtractor

CATEGORIES = {
    "data_ml": re.compile(r"data|данн|machine learning|\bml\b|нейрон|нейросет", re.I),
    "qa": re.compile(r"тест|quality assurance|\bqa\b", re.I),
    "devops_admin": re.compile(r"devops|sre|системн|сетев|администратор|инфраструкт", re.I),
    "analyst_bi": re.compile(r"аналитик|\bbi\b|business intelligence", re.I),
    "development": re.compile(r"разработ|developer|программ|frontend|backend|fullstack", re.I),
}


def category(title: str) -> str:
    for name, pattern in CATEGORIES.items():
        if pattern.search(title):
            return name
    return "other"


def make_sample(database: Path, output: Path, per_category: int, seed: int) -> None:
    groups: dict[str, list[dict]] = {name: [] for name in [*CATEGORIES, "other"]}
    with closing(sqlite3.connect(database)) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute("SELECT id, title, description FROM vacancies").fetchall()
    for row in rows:
        groups[category(row["title"])].append(
            {"vacancy_id": row["id"], "title": row["title"], "description": row["description"]}
        )

    rng = random.Random(seed)
    sample = []
    for name, records in groups.items():
        rng.shuffle(records)
        if len(records) < per_category:
            raise ValueError(f"Недостаточно вакансий категории {name}: {len(records)}")
        sample.extend({**record, "category": name} for record in records[:per_category])
    rng.shuffle(sample)

    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8") as file:
        for record in sample:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")

    batch_dir = output.parent / "batches"
    batch_dir.mkdir(exist_ok=True)
    for start in range(0, len(sample), 10):
        lines = []
        for record in sample[start:start + 10]:
            lines.extend([
                f"=== {record['vacancy_id']} | {record['category']} ===",
                f"TITLE: {record['title']}",
                record["description"],
                "",
            ])
        (batch_dir / f"batch_{start // 10 + 1:02d}.txt").write_text(
            "\n".join(lines), encoding="utf-8"
        )
    print(f"Выборка: {len(sample)} вакансий; категории: {dict(CategoryCounter(sample))}")


def CategoryCounter(records: list[dict]) -> Counter:
    return Counter(record["category"] for record in records)


def evaluate(database: Path, gold_path: Path, output: Path) -> None:
    labels = [json.loads(line) for line in gold_path.read_text(encoding="utf-8").splitlines() if line]
    ids = [row["vacancy_id"] for row in labels]
    if len(ids) != len(set(ids)):
        raise ValueError("Разметка содержит повторяющиеся vacancy_id")
    sample_path = gold_path.with_name("ner_sample.jsonl")
    samples = {
        row["vacancy_id"]: row
        for row in map(json.loads, sample_path.read_text(encoding="utf-8").splitlines())
    }
    if set(ids) != set(samples):
        raise ValueError("ID в разметке не совпадают с исходной выборкой")
    gold_rows = [{**samples[row["vacancy_id"]], **row} for row in labels]
    with closing(sqlite3.connect(database)) as connection:
        extractor = SkillExtractor.from_db(connection)

    tp = fp = fn = 0
    errors = []
    per_category = {}
    for row in gold_rows:
        gold = set(row["gold_skills"])
        predicted = extractor.extract(f"{row['title']}\n{row['description']}")
        tp += len(predicted & gold)
        fp += len(predicted - gold)
        fn += len(gold - predicted)
        stats = per_category.setdefault(row["category"], {"tp": 0, "fp": 0, "fn": 0})
        stats["tp"] += len(predicted & gold)
        stats["fp"] += len(predicted - gold)
        stats["fn"] += len(gold - predicted)
        if predicted != gold:
            errors.append({
                "vacancy_id": row["vacancy_id"],
                "title": row["title"],
                "false_positives": sorted(predicted - gold),
                "false_negatives": sorted(gold - predicted),
            })

    def metrics(stats: dict) -> dict:
        precision = stats["tp"] / (stats["tp"] + stats["fp"]) if stats["tp"] + stats["fp"] else 0.0
        recall = stats["tp"] / (stats["tp"] + stats["fn"]) if stats["tp"] + stats["fn"] else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        return {**stats, "precision": precision, "recall": recall, "f1": f1}

    result = {
        "vacancies": len(gold_rows),
        "gold_annotations": sum(len(row["gold_skills"]) for row in gold_rows),
        "overall": metrics({"tp": tp, "fp": fp, "fn": fn}),
        "by_category": {name: metrics(stats) for name, stats in sorted(per_category.items())},
        "false_positive_counts": Counter(
            skill for row in errors for skill in row["false_positives"]
        ).most_common(),
        "false_negative_counts": Counter(
            skill for row in errors for skill in row["false_negatives"]
        ).most_common(),
    }
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    errors_path = output.with_name(output.stem + "_errors.json")
    errors_path.write_text(json.dumps(errors, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result["overall"], ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    sample = commands.add_parser("sample")
    sample.add_argument("--db", type=Path, required=True)
    sample.add_argument("--output", type=Path, required=True)
    sample.add_argument("--per-category", type=int, default=25)
    sample.add_argument("--seed", type=int, default=20261221)
    score = commands.add_parser("evaluate")
    score.add_argument("--db", type=Path, required=True)
    score.add_argument("--gold", type=Path, required=True)
    score.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "sample":
        make_sample(args.db, args.output, args.per_category, args.seed)
    else:
        evaluate(args.db, args.gold, args.output)


if __name__ == "__main__":
    main()
