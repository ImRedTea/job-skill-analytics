"""Грейд, формат работы, IT-фильтр и очистка HTML."""

import html
import re

# --- IT-фильтр по специализациям hh.ru (формат строки: "1.221 Программирование, Разработка 1 ...")
IT_SPECIALIZATIONS = {
    "1.221",  # Программирование, Разработка
    "1.117",  # Тестирование
    "1.25",  # Аналитик (IT)
    "1.110",  # Компьютерная безопасность
    "1.273",  # Системный администратор
    "1.270",  # Сетевые технологии
    "1.475",  # Игровое ПО
    "1.395",  # Банковское ПО
    "1.3",  # CTO, CIO, Директор по IT
    "1.9",  # Web инженер
    "1.272",  # Системная интеграция
    "1.50",  # ERP
}


def specialization_codes(raw: str | None) -> set[str]:
    codes = set()
    for line in (raw or "").splitlines():
        line = line.strip()
        if line:
            codes.add(line.split(" ", 1)[0])
    return codes


def is_it_vacancy(specializations: str | None) -> bool:
    return bool(specialization_codes(specializations) & IT_SPECIALIZATIONS)


# --- Грейд: сначала заголовок, затем требуемый опыт
_GRADE_PATTERNS = [
    ("lead", r"\b(team\s*lead|tech\s*lead|teamlead|techlead|lead|лид|тимлид|руководител\w*|head|архитектор|architect)\b"),
    ("senior", r"\b(senior|старш\w*|ведущ\w*|sr\.?)\b"),
    ("middle", r"\b(middle|mid)\b"),
    ("junior", r"\b(junior|младш\w*|jr\.?)\b"),
    ("intern", r"\b(intern|стаж[её]р\w*|практикант\w*|trainee)\b"),
]
_GRADE_RE = [(grade, re.compile(pattern, re.IGNORECASE)) for grade, pattern in _GRADE_PATTERNS]

_EXPERIENCE_TO_GRADE = {
    "noExperience": "junior",
    "between1And3": "middle",
    "between3And6": "senior",
    "moreThan6": "senior",
}

GRADES = ["intern", "junior", "middle", "senior", "lead"]


def detect_grade(title: str | None, experience_id: str | None) -> tuple[str | None, str]:
    """Возвращает (грейд, откуда он взят: 'title' | 'experience' | 'none')."""
    title = title or ""
    for grade, regex in _GRADE_RE:
        if regex.search(title):
            return grade, "title"
    grade = _EXPERIENCE_TO_GRADE.get((experience_id or "").strip())
    return (grade, "experience") if grade else (None, "none")


# --- Формат работы
_HYBRID_RE = re.compile(r"гибрид|hybrid|частично\s+удал", re.IGNORECASE)
_REMOTE_RE = re.compile(r"удал[её]нн|remote|дистанц", re.IGNORECASE)


def detect_work_format(schedule_id: str | None, title: str | None, description: str | None) -> str:
    title = title or ""
    head = (description or "")[:3000]
    if _HYBRID_RE.search(title) or _HYBRID_RE.search(head):
        return "hybrid"
    if (schedule_id or "").strip() == "remote" or _REMOTE_RE.search(title):
        return "remote"
    return "office"


# --- Текст
_TAG_RE = re.compile(r"<[^>]+>")
_BLOCK_RE = re.compile(r"</?(p|li|ul|ol|br|div|h\d)[^>]*>", re.IGNORECASE)
_SPACE_RE = re.compile(r"[ \t\u00a0]+")


def strip_html(text: str | None) -> str:
    text = _BLOCK_RE.sub("\n", text or "")
    text = html.unescape(_TAG_RE.sub(" ", text))
    text = _SPACE_RE.sub(" ", text)
    return re.sub(r"\s*\n\s*", "\n", text).strip()
