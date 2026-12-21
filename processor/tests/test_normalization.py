import unittest
from datetime import datetime, timezone

from processor.normalization import InvalidVacancy, normalize_vacancy


def raw(source, payload, fetched_at="2026-10-21T20:00:00+05:00"):
    return {"source": source, "external_id": "42", "fetched_at": fetched_at, "payload": payload}


class NormalizeVacancyTest(unittest.TestCase):
    def test_habr_uses_employer_salary_and_treats_remote_as_an_option(self):
        vacancy = normalize_vacancy(raw("habr", {
            "title": "$Senior Rust developer",
            "company": {"title": "Example"},
            "href": "/vacancies/42",
            "qualification": "Senior",
            "locations": [{"title": "Москва"}, {"title": "Казань"}],
            "remoteWork": True,
            "description": "<p>Rust &amp; SQL</p><p>Второй абзац</p><script>hidden</script>",
            "skills": [{"title": "Rust"}, {"title": "rust"}, {"title": "SQL"}],
            "salary": {"from": None, "to": None, "currency": None},
            "predictedSalary": {"from": 180000, "to": 250000, "currency": "rur"},
        }))

        self.assertEqual(vacancy["external_id"], "42")
        self.assertEqual(vacancy["fetched_at"], datetime(2026, 10, 21, 15, tzinfo=timezone.utc))
        self.assertEqual(vacancy["company"], "Example")
        self.assertEqual(vacancy["url"], "https://career.habr.com/vacancies/42")
        self.assertEqual(vacancy["locations"], [
            {"name": "Москва", "kind": "city"},
            {"name": "Казань", "kind": "city"},
        ])
        self.assertEqual(vacancy["grade"], "senior")
        self.assertEqual(vacancy["work_formats"], ["remote_available"])
        self.assertIsNone(vacancy["salary"])
        self.assertEqual(vacancy["description"], "Rust & SQL\nВторой абзац")
        self.assertEqual(vacancy["skills"], ["Rust", "SQL"])

    def test_trudvsem_keeps_a_one_sided_salary_and_distinguishes_region_from_city(self):
        data = {
            "job-name": "Программист",
            "schedule": "Полный рабочий день",
            "company": {"name": "Example", "email": "unused@example.test"},
            "region": {"name": "Республика Татарстан"},
            "addresses": {"address": [{"location": "Республика Татарстан, г. Казань, ул. Тестовая"}]},
            "salary": "от 70 000",
            "salary_min": "70\u00a0000",
            "salary_max": 70000,
            "currency": "«руб.»",
            "qualification": "разработчик",
            "duty": "Писать код",
            "requirements": "<p>Опыт с Rust</p>",
            "skills": ["Rust"],
        }
        when = datetime(2026, 10, 21, 15)
        vacancy = normalize_vacancy(raw("trudvsem", data, when))

        self.assertEqual(vacancy["fetched_at"], when.replace(tzinfo=timezone.utc))
        self.assertEqual(vacancy["salary"], {
            "from": 70000, "to": None, "currency": "RUB", "gross": None, "period": None,
        })
        self.assertEqual(vacancy["locations"], [
            {"name": "Казань", "kind": "city"},
            {"name": "Республика Татарстан", "kind": "region"},
        ])
        self.assertEqual(vacancy["description"], "Писать код\n\nОпыт с Rust")
        self.assertEqual(vacancy["work_formats"], [])
        self.assertIsNone(vacancy["grade"])

        vacancy = normalize_vacancy(raw("trudvsem", {**data, "salary_max": 90000}))
        self.assertEqual(vacancy["salary"]["to"], 90000)

    def test_hh_uses_search_snippet_and_keeps_multiple_work_formats(self):
        vacancy = normalize_vacancy(raw("hh", {
            "name": "Middle / Senior Java developer",
            "employer": {"name": "Example"},
            "area": {"name": "Москва"},
            "work_format": [{"id": "HYBRID"}, {"id": "REMOTE"}],
            "salary_range": {
                "from": 150000, "to": None, "currency": "RUR", "gross": False,
                "mode": {"id": "MONTH"},
            },
            "snippet": {"requirement": "Опыт с <highlighttext>Java</highlighttext>"},
        }))

        self.assertEqual(vacancy["locations"], [{"name": "Москва", "kind": "area"}])
        self.assertEqual(vacancy["work_formats"], ["hybrid", "remote"])
        self.assertIsNone(vacancy["grade"])
        self.assertEqual(vacancy["salary"], {
            "from": 150000, "to": None, "currency": "RUB", "gross": False, "period": "month",
        })
        self.assertEqual(vacancy["description"], "Опыт с Java")
        self.assertEqual(vacancy["skills"], [])

    def test_invalid_records_are_reported(self):
        with self.assertRaisesRegex(InvalidVacancy, "missing vacancy title"):
            normalize_vacancy(raw("habr", {"description": "Есть только описание"}))
        with self.assertRaisesRegex(InvalidVacancy, "invalid fetched_at"):
            normalize_vacancy(raw("hh", {"name": "Разработчик"}, "вчера"))
