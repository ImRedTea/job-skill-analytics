import csv
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from pipeline.collectors import KaggleCsvCollector
from pipeline.run import main
from pipeline.storage import collect_vacancies


class KaggleCsvCollectorTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.csv_path = self.root / "vacancies.csv"
        self.db_path = self.root / "vacancies.db"

        with self.csv_path.open("w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=["id", "name", "description"])
            writer.writeheader()
            writer.writerows(
                [
                    {
                        "id": "42",
                        "name": "Пентестер",
                        "description": "<p>Python</p>\n<p>Новосибирск</p>",
                    },
                    {"id": "43", "name": "Аналитик", "description": "SQL"},
                ]
            )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_reads_unicode_and_multiline_fields(self) -> None:
        rows = list(KaggleCsvCollector(self.csv_path).fetch())

        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["id"], "42")
        self.assertEqual(rows[0]["name"], "Пентестер")
        self.assertIn("\n", rows[0]["description"])

    def test_import_is_idempotent_and_preserves_raw_json(self) -> None:
        collector = KaggleCsvCollector(self.csv_path)

        first = collect_vacancies(collector, self.db_path, batch_size=1)
        second = collect_vacancies(collector, self.db_path, batch_size=1)

        self.assertEqual(first.processed, 2)
        self.assertEqual(second.processed, 2)
        with closing(sqlite3.connect(self.db_path)) as connection:
            count = connection.execute("SELECT COUNT(*) FROM raw_vacancies").fetchone()[0]
            source, external_id, payload = connection.execute(
                "SELECT source, external_id, payload FROM raw_vacancies "
                "WHERE external_id = '42'"
            ).fetchone()

        self.assertEqual(count, 2)
        self.assertEqual(source, "kaggle")
        self.assertEqual(external_id, "42")
        self.assertEqual(json.loads(payload)["name"], "Пентестер")

    def test_cli_limit(self) -> None:
        exit_code = main(
            [
                "collect",
                "--input",
                str(self.csv_path),
                "--db",
                str(self.db_path),
                "--limit",
                "1",
            ]
        )

        self.assertEqual(exit_code, 0)
        with closing(sqlite3.connect(self.db_path)) as connection:
            count = connection.execute("SELECT COUNT(*) FROM raw_vacancies").fetchone()[0]
        self.assertEqual(count, 1)

    def test_missing_id_is_rejected(self) -> None:
        path = self.root / "broken.csv"
        path.write_text("name\nБез идентификатора\n", encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "колонка 'id'"):
            list(KaggleCsvCollector(path).fetch())


if __name__ == "__main__":
    unittest.main()
