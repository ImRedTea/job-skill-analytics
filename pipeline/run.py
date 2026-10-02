"""CLI пакетного пайплайна."""

import argparse
import csv
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

from .collectors import KaggleCsvCollector
from .storage import collect_vacancies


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
        default=Path("data/raw/vacancies.db"),
        help="путь к SQLite-базе",
    )
    collect.add_argument("--batch-size", type=_positive_int, default=1000)
    collect.add_argument(
        "--limit",
        type=_positive_int,
        help="ограничить число записей для проверки импорта",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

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
