# Обработчик вакансий

Обработчик читает сырые документы из `vacancies` и записывает нормализованные
в `normalized_vacancies` в той же базе MongoDB. Поддерживаются Хабр Карьера,
«Работа России» и HeadHunter, в том числе старые записи из поисковой выдачи HH.

## Запуск

Из корня репозитория, с Python 3.11+:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r processor/requirements.txt

$env:MONGO_URI = 'mongodb://<host>:27017/scraper_db?authMechanism=MONGODB-X509&authSource=%24external'
$env:MONGO_TLS_CA_FILE = 'C:\path\to\ca.crt'
$env:MONGO_TLS_CERT_KEY_FILE = 'C:\path\to\client-processor.pem'

.\.venv\Scripts\python.exe -m processor --dry-run
.\.venv\Scripts\python.exe -m processor
```

Для локальной MongoDB без TLS достаточно задать `MONGO_URI`, оставив
переменные `MONGO_TLS_*` незаданными. База выбирается из `MONGO_DATABASE`,
затем из URI, иначе используется `job_skill_analytics`. `--source habr`,
`--source trudvsem` или `--source hh` ограничивает обработку одним источником.
`--dry-run` читает записи и проверяет нормализацию без записи и создания индекса.

## Результат

| Поле | Что хранится |
|---|---|
| `source`, `external_id`, `fetched_at` | Исходный ключ и время получения вакансии в UTC |
| `title`, `company`, `url` | Название вакансии, работодатель и ссылка на публикацию |
| `locations` | Список `{name, kind}`: `city`, `region` или `area`, если тип территории неизвестен |
| `grade` | `intern`, `junior`, `middle`, `senior`, `lead` или `null` |
| `work_formats` | Явно указанные форматы; `remote_available` на Хабре означает «можно удалённо» |
| `salary` | Границы `from`/`to`, валюта `currency`, `gross` и период `period`, когда они известны |
| `description`, `skills` | Текст без HTML и список навыков, указанных источником |

Оценка `predictedSalary` с Хабра не считается зарплатой работодателя.
Если источник не указал период, налоги или одну из границ, соответствующее поле
остаётся `null`. Для записей HH без полного описания используются поисковые фрагменты.

Уникальный индекс по `(source, external_id)` и upsert позволяют повторять запуск
без дублей. Если уже обработана более свежая версия вакансии, старая её не затирает.
Повреждённые записи известных источников пропускаются с записью в лог; команда
вернёт код 1, если были такие записи или ошибка MongoDB.

Быстрые тесты без подключения к БД:

```powershell
python -m unittest discover -s processor/tests
```
