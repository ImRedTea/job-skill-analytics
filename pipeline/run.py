"""CLI пакетного пайплайна."""

import argparse
import csv
import sqlite3
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from .collectors import KaggleCsvCollector
from .mining import mine_all
from .normalize import normalize_all
from .skills import extract_all
from .storage import collect_vacancies

DEFAULT_DB = Path("data/raw/vacancies.db")


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("значение должно быть больше нуля")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Пайплайн аналитики вакансий")
    commands = parser.add_subparsers(dest="command", required=True)

    collect = commands.add_parser("collect", help="собрать сырые вакансии в SQLite")
    collect.add_argument("--source", choices=["kaggle"], default="kaggle")
    collect.add_argument("--input", type=Path, required=True, help="путь к CSV-файлу")
    collect.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB,
        help="путь к SQLite-базе",
    )
    collect.add_argument("--batch-size", type=_positive_int, default=1000)
    collect.add_argument(
        "--limit",
        type=_positive_int,
        help="ограничить число записей для проверки импорта",
    )

    for name, help_text in [
        ("normalize", "raw_vacancies → vacancies (зарплаты, грейд, формат, IT-фильтр)"),
        ("skills", "словарь навыков и извлечение из текста → vacancy_skills"),
        ("mine", "ассоциативные правила, пары навыков, зарплатная статистика"),
        ("all", "normalize + skills + mine"),
    ]:
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("--db", type=Path, default=DEFAULT_DB, help="путь к SQLite-базе")
        if name in {"skills", "all"}:
            sub.add_argument("--min-count", type=_positive_int, default=15,
                             help="минимум вакансий с тегом, чтобы навык попал в словарь")
        if name in {"mine", "all"}:
            sub.add_argument("--min-support", type=float, default=0.01)
            sub.add_argument("--min-pair-count", type=_positive_int, default=20,
                             help="минимум совместных вакансий для ребра графа")
    return parser


def _run_stage(args: argparse.Namespace, stage: str) -> None:
    started = time.perf_counter()
    if stage == "normalize":
        s = normalize_all(args.db)
        print(f"normalize: всего {s.total}, IT-вакансий {s.kept}, с зарплатой {s.with_salary}", end="")
    elif stage == "skills":
        s = extract_all(args.db, min_count=args.min_count)
        print(
            f"skills: навыков {s.skills} (hard {s.hard_skills}), связей {s.links}; "
            f"NER на {s.eval_vacancies} вакансиях: P={s.precision:.3f} R={s.recall:.3f} F1={s.f1:.3f}",
            end="",
        )
    elif stage == "mine":
        s = mine_all(args.db, min_support=args.min_support, min_pair_count=args.min_pair_count)
        print(
            f"mine: транзакций {s.transactions}, частых наборов {s.itemsets}, правил {s.rules}, "
            f"пар {s.pairs}, зарплатных ячеек {s.salary_cells}",
            end="",
        )
    print(f"  [{time.perf_counter() - started:.1f} с]")


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.command in {"normalize", "skills", "mine", "all"}:
        if not args.db.is_file():
            print(f"База не найдена: {args.db}. Сначала выполните collect.", file=sys.stderr)
            return 1
        stages = ["normalize", "skills", "mine"] if args.command == "all" else [args.command]
        try:
            for stage in stages:
                _run_stage(args, stage)
        except sqlite3.Error as error:
            print(f"Ошибка этапа: {error}", file=sys.stderr)
            return 1
        return 0

    if args.command == "collect":
        collector = KaggleCsvCollector(args.input, source=args.source)
        try:
            stats = collect_vacancies(
                collector,
                args.db,
                batch_size=args.batch_size,
                limit=args.limit,
            )
        except (OSError, ValueError, KeyError, csv.Error, sqlite3.Error) as error:
            print(f"Ошибка сбора: {error}", file=sys.stderr)
            return 1

        print(f"Готово: обработано записей — {stats.processed}. База: {args.db}")
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
