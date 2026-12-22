"""Словарь навыков: канонические имена, алиасы и деление hard/soft."""

import re

# Ручные алиасы: вариант написания (в нижнем регистре) → каноническое имя.
# Остальные навыки получают каноническое имя автоматически (самое частое написание в тегах).
ALIASES: dict[str, str] = {
    "js": "JavaScript", "javascript": "JavaScript", "java script": "JavaScript",
    "ts": "TypeScript", "typescript": "TypeScript",
    "react": "React", "react.js": "React", "reactjs": "React", "react js": "React",
    "vue": "Vue.js", "vue.js": "Vue.js", "vuejs": "Vue.js", "vue js": "Vue.js",
    "angular": "Angular", "angularjs": "Angular", "angular.js": "Angular",
    "node.js": "Node.js", "nodejs": "Node.js", "node": "Node.js",
    "html": "HTML", "html5": "HTML", "css": "CSS", "css3": "CSS",
    "golang": "Go", "go": "Go",
    "c#": "C#", "с#": "C#",  # второй вариант с кириллической «с»
    "c++": "C++", "с++": "C++", "c/c++": "C++",
    ".net": ".NET", ".net framework": ".NET", ".net core": ".NET", "asp.net": "ASP.NET",
    "postgresql": "PostgreSQL", "postgres": "PostgreSQL", "postgre": "PostgreSQL", "postgre sql": "PostgreSQL",
    "ms sql": "MS SQL Server", "ms sql server": "MS SQL Server", "mssql": "MS SQL Server",
    "sql server": "MS SQL Server", "transact-sql": "MS SQL Server", "t-sql": "MS SQL Server",
    "oracle pl/sql": "PL/SQL", "pl/sql": "PL/SQL",
    "mongodb": "MongoDB", "mongo": "MongoDB",
    "k8s": "Kubernetes", "kubernetes": "Kubernetes",
    "kafka": "Kafka", "apache kafka": "Kafka",
    "spark": "Spark", "apache spark": "Spark", "pyspark": "Spark",
    "airflow": "Airflow", "apache airflow": "Airflow",
    "maven": "Maven", "apache maven": "Maven",
    "hibernate": "Hibernate", "hibernate orm": "Hibernate",
    "spring": "Spring", "spring framework": "Spring", "spring boot": "Spring",
    "django": "Django", "django framework": "Django",
    "jira": "Jira", "atlassian jira": "Jira",
    "confluence": "Confluence", "atlassian confluence": "Confluence",
    "rest": "REST API", "rest api": "REST API", "restful": "REST API", "restful api": "REST API",
    "agile": "Agile", "agile project management": "Agile",
    "ms excel": "MS Excel", "excel": "MS Excel",
    "ms access": "MS Access", "microsoft access": "MS Access",
    "sap": "SAP", "sap erp": "SAP",
    "wordpress": "WordPress", "cms wordpress": "WordPress",
    "субд": "СУБД", "системы управления базами данных": "СУБД",
    "ci/cd": "CI/CD", "ci cd": "CI/CD",
    "unit testing": "Unit-тестирование", "юнит-тестирование": "Unit-тестирование",
    "регрессионное тестирование": "Регрессионное тестирование",
    "1с программирование": "1С: Программирование", "программирование 1с": "1С: Программирование",
    "1с: предприятие 8": "1С: Предприятие", "1с: предприятие": "1С: Предприятие",
    "1с: бухгалтерия": "1С: Бухгалтерия",
    "machine learning": "Machine Learning", "машинное обучение": "Machine Learning", "ml": "Machine Learning",
    "data analysis": "Анализ данных", "анализ данных": "Анализ данных",
    "power bi": "Power BI", "powerbi": "Power BI",
    "linux": "Linux", "git": "Git", "docker": "Docker", "python": "Python", "java": "Java",
    "sql": "SQL", "php": "PHP", "kotlin": "Kotlin", "swift": "Swift", "scala": "Scala",
    "rust": "Rust", "ruby": "Ruby", "ruby on rails": "Ruby on Rails",
    "redis": "Redis", "rabbitmq": "RabbitMQ", "nginx": "Nginx", "ansible": "Ansible",
    "terraform": "Terraform", "jenkins": "Jenkins", "gitlab": "GitLab", "gitlab ci": "GitLab",
    "grafana": "Grafana", "prometheus": "Prometheus", "zabbix": "Zabbix",
    "clickhouse": "ClickHouse", "elasticsearch": "Elasticsearch", "fastapi": "FastAPI",
    "flask": "Flask", "pandas": "Pandas", "numpy": "NumPy", "pytorch": "PyTorch", "tensorflow": "TensorFlow",
    "figma": "Figma", "android": "Android", "ios": "iOS", "unity": "Unity", "bash": "Bash",
    "oracle": "Oracle", "api": "Тестирование API", "unix": "UNIX", "macos": "macOS",
    "mikrotik": "MikroTik", "pytest": "PyTest", "intellij idea": "IntelliJ IDEA",
    "ajax": "AJAX", "photoshop": "Adobe Photoshop", "ms project": "Microsoft Project",
    "redhat": "Red Hat", "jmeter": "JMeter", "xsd": "XSD", "asp.net core": "ASP.NET",
    "ms dynamics crm": "Microsoft Dynamics CRM", "business intelligence": "BI",
    "sql запросы": "SQL", "oop": "ООП", "microservices": "Микросервисная архитектура",
    "ms windows": "Windows", "microsoft windows": "Windows", "ос windows": "Windows",
    "windows 10": "Windows", "windows 11": "Windows",
    "1с": "1С: Предприятие", "знание 1с": "1С: Предприятие", "1с 8": "1С: Предприятие",
    "1с: бухгалтерия предприятия": "1С: Бухгалтерия", "1с бухгалтерия": "1С: Бухгалтерия",
    "1с бп": "1С: Бухгалтерия", "1с зуп": "1С: ЗУП", "1с ут": "1С: Управление торговлей",
    "1с управление торговлей": "1С: Управление торговлей", "1с ка": "1С: Комплексная автоматизация",
    "1с конвертация данных": "1С: Конвертация данных", "1с предприятие": "1С: Предприятие",
    "автоматизация тестирования": "Автоматизированное тестирование",
    "автоматизированных тестов": "Автоматизированное тестирование",
    "автоматизированного тестирования": "Автоматизированное тестирование",
    "тест дизайн": "Тест-дизайн", "тест-дизайна": "Тест-дизайн", "тест дизайна": "Тест-дизайн",
    "регрессионного тестирования": "Регрессионное тестирование",
    "регрессионные тесты": "Регрессионное тестирование",
    "интеграционного тестирования": "Интеграционное тестирование",
    "интеграционные тесты": "Интеграционное тестирование",
    "функционального тестирования": "Функциональное тестирование",
    "функциональные тесты": "Функциональное тестирование",
    "ручного тестирования": "Ручное тестирование", "ручные тесты": "Ручное тестирование",
    "нагрузочного тестирования": "Нагрузочное тестирование",
    "a/b тестирование": "A/B-тестирование", "a/b-тестирования": "A/B-тестирование",
    "a/b тестирования": "A/B-тестирование", "a/b-тестов": "A/B-тестирование",
    "a/b тестов": "A/B-тестирование", "ab-тестирование": "A/B-тестирование",
    "анализа данных": "Анализ данных", "анализу данных": "Анализ данных",
    "data modelling": "Data Modeling", "моделирование данных": "Data Modeling",
    "микросервисы": "Микросервисная архитектура", "микросервисной архитектуры": "Микросервисная архитектура",
}

# Навыки, которые не описывают технологию: в граф и правила они не попадают.
SOFT_SKILLS = {
    "английский язык", "работа в команде", "грамотная речь", "аналитическое мышление",
    "работа с большим объемом информации", "грамотность", "деловая коммуникация",
    "деловая переписка", "организаторские навыки", "ведение переговоров", "удаленная работа",
    "креативность", "деловое общение", "работа в условиях многозадачности",
    "обучение и развитие", "ориентация на результат", "системное мышление", "многозадачность",
    "подготовка презентаций", "клиентоориентированность", "ответственность",
    "планирование карьеры", "высшее образование", "навыки презентации", "обучение персонала",
    "высокая скорость печати", "телефонные переговоры", "мобильность", "руководство коллективом",
    "творческое мышление", "проведение презентаций", "пользователь пк", "продвинутый пользователь пк",
    "опытный пользователь пк", "поиск информации в интернет", "internet", "информационные технологии",
    "консультирование", "преподаватель", "управление персоналом", "управление командой",
    "самостоятельность", "коммуникабельность", "стрессоустойчивость", "внимательность",
    "пунктуальность", "исполнительность", "обучаемость", "лидерство", "наставничество",
    "работа в режиме многозадачности", "деловая этика", "тайм-менеджмент", "презентация",
    "сбор и анализ информации", "аналитика", "дизайн", "ms office", "ms powerpoint", "ms outlook",
    "ms word", "грамотная письменная речь", "навыки межличностного общения",
}
SOFT_SKILLS |= {
    "обучение", "работать в команде", "тренинги", "english", "планирование", "связь",
    "командная работа", "коммуникация", "организация мероприятий", "знание английского языка",
    "технический английский", "аналитический склад ума", "аналитические навыки",
    "аналитические способности", "поддержка пользователей", "soft skills", "техническая поддержка",
    "уверенный пользователь пк", "analytical skills", "коммуникативные навыки",
    "коммуникабельность, ответственность", "техническая грамотность", "чувство вкуса",
    "грамотная устная и письменная речь", "знание ms office", "microsoft office",
    "знание компьютера", "высокий уровень самоорганизации", "контроль исполнения решений",
    "организация встреч", "организация рабочих мест", "согласование договоров",
    "ведение отчетности", "подготовка отчетов", "электронная почта", "управленческий учет",
}
_SOFT_PREFIXES = ("умение ", "навык", "способность ", "желание ", "готовность ", "работа в ", "работать ")

# Варианты, которые в тексте вакансии почти всегда означают не навык, а обычное слово
# или название роли. Из тегов такие навыки берутся, из текста — нет.
TEXT_STOPLIST = {
    "it", "web", "office", "cloud", "design", "microsoft", "frontend", "backend", "front-end",
    "back-end", "fullstack", "full stack", "пк", "дизайнер", "программист", "разработчик",
    "аналитик", "тестировщик", "системный администратор", "qa engineer", "developer", "qa",
    "it security", "mobile", "internet", "интернет", "software", "hardware",
}
_CYRILLIC_WORD = re.compile(r"^[а-яё]+$")


def searchable_in_text(variant: str) -> bool:
    """Одиночное русское слово («тестирование», «мониторинг») в тексте неоднозначно:
    без морфологии и контекста его не отличить от обычной речи, поэтому ищем только фразы."""
    return variant not in TEXT_STOPLIST and not _CYRILLIC_WORD.match(variant)

# Короткие варианты, которые в обычном тексте дают ложные срабатывания:
# их ищем только с учётом регистра (или не ищем в тексте вовсе, если значение None).
CASE_SENSITIVE_VARIANTS = {"go": "Go", "ts": None, "node": None, "ml": "ML", "rest": "REST", "spring": "Spring", "spark": "Spark", "swift": "Swift", "rust": "Rust", "unity": "Unity", "ruby": "Ruby", "excel": "Excel", "sap": "SAP", "agile": "Agile"}

_SPACES = re.compile(r"\s+")


def clean(name: str) -> str:
    """Нижний регистр, схлопнутые пробелы, латинская «c» в «1c» → кириллица."""
    name = _SPACES.sub(" ", name.strip().lower())
    name = re.sub(r"^1c\b", "1с", name)
    name = name.replace("1с:", "1с:").replace("1с :", "1с:")
    name = re.sub(r"^c(?=истем)", "с", name)  # «cистемы» с латинской c
    return name


def canonical(name: str) -> str | None:
    """Каноническое имя из алиасов, иначе None (тогда имя берётся из тегов)."""
    return ALIASES.get(clean(name))


def is_soft(name: str) -> bool:
    key = clean(name)
    return key in SOFT_SKILLS or key.startswith(_SOFT_PREFIXES)
