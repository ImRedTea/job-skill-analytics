import csv
import os
import tempfile
import unittest
from pathlib import Path

from pipeline.normalize.fields import detect_grade, detect_work_format, is_it_vacancy, strip_html
from pipeline.normalize.salary import normalize_salary
from pipeline.run import main
from pipeline.skills import SkillExtractor, build_dictionary

IT = "1.221 Программирование, Разработка 1 Информационные технологии, интернет, телеком"
NOT_IT = "29.581 Монтажник 29 Рабочий персонал"


class SalaryTest(unittest.TestCase):
    def test_gross_rub_range(self) -> None:
        s = normalize_salary("100000", "200000", "RUR", "True")
        self.assertEqual((s.from_rub, s.to_rub, s.mid_rub), (87000, 174000, 130500))

    def test_net_usd_only_from(self) -> None:
        s = normalize_salary("2000", "", "USD", "False")
        self.assertEqual(s.mid_rub, 136000)

    def test_swapped_bounds(self) -> None:
        s = normalize_salary("200000", "100000", "RUR", "False")
        self.assertEqual((s.from_rub, s.to_rub), (100000, 200000))

    def test_rejects_unknown_currency_empty_and_outliers(self) -> None:
        self.assertIsNone(normalize_salary("1000", "", "XYZ", "").mid_rub)
        self.assertIsNone(normalize_salary("", "", "RUR", "").mid_rub)
        self.assertIsNone(normalize_salary("50", "", "RUR", "False").mid_rub)  # «50» вместо «50 000»


class FieldsTest(unittest.TestCase):
    def test_grade_from_title_has_priority(self) -> None:
        self.assertEqual(detect_grade("Senior Python Developer", "between1And3"), ("senior", "title"))
        self.assertEqual(detect_grade("Ведущий разработчик Go", None), ("senior", "title"))
        self.assertEqual(detect_grade("Team Lead (Python)", None), ("lead", "title"))
        self.assertEqual(detect_grade("Стажёр-аналитик", None), ("intern", "title"))

    def test_grade_from_experience(self) -> None:
        self.assertEqual(detect_grade("Python-разработчик", "noExperience"), ("junior", "experience"))
        self.assertEqual(detect_grade("Python-разработчик", ""), (None, "none"))

    def test_work_format(self) -> None:
        self.assertEqual(detect_work_format("remote", "Dev", ""), "remote")
        self.assertEqual(detect_work_format("fullDay", "Dev", "Гибридный формат работы"), "hybrid")
        self.assertEqual(detect_work_format("fullDay", "Dev (remote)", ""), "remote")
        self.assertEqual(detect_work_format("fullDay", "Dev", ""), "office")

    def test_it_filter_and_html(self) -> None:
        self.assertTrue(is_it_vacancy(f"{NOT_IT}\n{IT}"))
        self.assertFalse(is_it_vacancy(NOT_IT))
        self.assertEqual(strip_html("<p>Python &amp; Go</p><ul><li>SQL</li></ul>"), "Python & Go\nSQL")


class ExtractorTest(unittest.TestCase):
    def setUp(self) -> None:
        tags = [["Python", "C++", "C#", "Go", "Java", "JavaScript", "PostgreSQL", "Тестирование", "IT"]] * 3
        skills, aliases = build_dictionary(tags, min_count=1)
        self.extractor = SkillExtractor(aliases, {n for n, i in skills.items() if i["category"] == "hard"})

    def test_canonical_name_from_alias(self) -> None:
        skills, aliases = build_dictionary([["1C программирование"], ["1С программирование"]], min_count=1)
        self.assertEqual(list(skills), ["1С: Программирование"])
        self.assertEqual(aliases["1с программирование"], "1С: Программирование")

    def test_symbols_and_aliases(self) -> None:
        found = self.extractor.extract("Опыт с C++ и C#, базы: postgres. Знание javascript.")
        self.assertEqual(found, {"C++", "C#", "PostgreSQL", "JavaScript"})

    def test_java_is_not_javascript(self) -> None:
        self.assertEqual(self.extractor.extract("Java-разработчик"), {"Java"})

    def test_go_is_case_sensitive(self) -> None:
        self.assertEqual(self.extractor.extract("Пишем на Go и Golang"), {"Go"})
        self.assertEqual(self.extractor.extract("let's go further"), set())

    def test_generic_words_are_not_matched_in_text(self) -> None:
        self.assertEqual(self.extractor.extract("Тестирование в IT-компании"), set())


class EndToEndTest(unittest.TestCase):
    """CSV → collect → normalize/skills/mine → API на крошечном датасете."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        csv_path, cls.db = root / "v.csv", root / "v.db"
        fields = ["id", "name", "description", "key_skills", "specializations", "salary_from", "salary_to",
                  "salary_currency", "salary_gross", "experience_id", "schedule_id", "employer_name", "area_name"]
        stacks = [
            ("Python", "Django", "PostgreSQL", "Docker"),
            ("Python", "Django", "PostgreSQL"),
            ("Python", "FastAPI", "PostgreSQL", "Docker"),
            ("Java", "Spring", "PostgreSQL", "Kafka"),
            ("Java", "Spring", "Kafka"),
            ("JavaScript", "React", "CSS"),
        ]
        rows = []
        for i, stack in enumerate(stacks * 3):
            rows.append({
                "id": str(i), "name": f"{stack[0]} developer", "description": f"<p>Нужен опыт: {', '.join(stack)}</p>",
                "key_skills": "\n".join(stack if i % 2 == 0 else stack[:2]), "specializations": IT,
                "salary_from": str(100000 + 10000 * i), "salary_to": "", "salary_currency": "RUR", "salary_gross": "False",
                "experience_id": "between1And3", "schedule_id": "remote" if i % 2 else "fullDay",
                "employer_name": f"Компания {i}", "area_name": "Москва",
            })
        rows.append({**rows[0], "id": "999", "specializations": NOT_IT})
        with csv_path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)

        assert main(["collect", "--input", str(csv_path), "--db", str(cls.db)]) == 0
        assert main(["all", "--db", str(cls.db), "--min-count", "1", "--min-support", "0.1", "--min-pair-count", "1"]) == 0

        os.environ["VACANCY_DB"] = str(cls.db)
        from fastapi.testclient import TestClient

        from api.main import app

        cls.client_cm = TestClient(app)
        cls.client = cls.client_cm.__enter__()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client_cm.__exit__(None, None, None)
        cls.tmp.cleanup()

    def test_stats_filters_non_it(self) -> None:
        stats = self.client.get("/api/stats").json()
        self.assertEqual(stats["vacancies"], 18)
        self.assertGreater(stats["rules"], 0)

    def test_graph(self) -> None:
        graph = self.client.get("/api/skills/python/graph").json()
        names = {n["name"] for n in graph["nodes"]}
        self.assertIn("Django", names)
        self.assertNotIn("React", names)
        self.assertEqual(self.client.get("/api/skills/Cobol/graph").status_code, 404)

    def test_recommend_by_skills(self) -> None:
        body = self.client.post("/api/recommend", json={"skills": ["python", "django", "Пение"], "top_k": 3}).json()
        self.assertEqual(body["recognized"], ["Python", "Django"])
        self.assertEqual(body["unknown"], ["Пение"])
        self.assertEqual(body["results"][0]["title"], "Python developer")
        self.assertIn("PostgreSQL", {s["skill"] for s in body["suggestions"]})

    def test_recommend_by_cv_text(self) -> None:
        cv = "Java-разработчик, 3 года. Spring Boot, Kafka, немного PostgreSQL.".encode()
        body = self.client.post("/api/recommend/cv", files={"file": ("cv.txt", cv, "text/plain")}).json()
        self.assertEqual(set(body["recognized"]), {"Java", "Spring", "Kafka", "PostgreSQL"})
        self.assertTrue(body["results"][0]["title"].startswith("Java"))

    def test_nothing_recognized(self) -> None:
        self.assertEqual(self.client.post("/api/recommend", json={"skills": ["Пение"]}).status_code, 422)

    def test_salaries(self) -> None:
        data = self.client.get("/api/salaries?top=3&min_n=1").json()
        self.assertEqual(data["grades"][-1], "all")
        self.assertTrue(all(row["cells"][-1]["n"] >= 1 for row in data["rows"]))
        filtered = self.client.get("/api/salaries?q=Django&min_n=1&sort=salary").json()
        self.assertEqual([r["skill"] for r in filtered["rows"]], ["Django"])

    def test_overview_and_filters(self) -> None:
        ov = self.client.get("/api/overview").json()
        self.assertEqual(sum(g["count"] for g in ov["grades"]), 18)
        self.assertEqual(ov["top_cities"][0]["key"], "Москва")
        self.assertGreater(len(ov["top_skills"]), 0)

        body = self.client.post(
            "/api/recommend",
            json={"skills": ["Python", "Django"], "city": "Москва", "min_salary": 200000, "top_k": 5},
        ).json()
        self.assertTrue(all(v["salary_rub_mid"] >= 200000 for v in body["results"]))
        self.assertIsNotNone(body["salary_estimate"])
        self.assertIn("median_salary", body["suggestions"][0])

        if body["results"]:
            vid = body["results"][0]["id"]
            detail = self.client.get(f"/api/vacancies/{vid}").json()
            self.assertIn("Нужен опыт", detail["description"])

        empty_city = self.client.post(
            "/api/recommend",
            json={"skills": ["Python"], "city": "Атлантида"},
        ).json()
        self.assertEqual(empty_city["results"], [])
        self.assertIsNone(empty_city["salary_estimate"])


if __name__ == "__main__":
    unittest.main()
