import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from math import isfinite
from urllib.parse import urljoin, urlsplit


class InvalidVacancy(ValueError):
    """A raw document is missing data needed to identify or normalize it."""


class _PlainText(HTMLParser):
    _blocks = {"br", "div", "p", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self._ignored = None

    def handle_starttag(self, tag, attrs):
        if self._ignored:
            return
        if tag in {"script", "style"}:
            self._ignored = tag
        elif tag in self._blocks:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == self._ignored:
            self._ignored = None
        elif not self._ignored and tag in self._blocks:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._ignored:
            self.parts.append(data)


def _text(value):
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _object(value):
    return value if isinstance(value, dict) else {}


def _array(value):
    return value if isinstance(value, list) else []


def _name(value):
    if isinstance(value, dict):
        return _text(value.get("name")) or _text(value.get("title"))
    return _text(value)


def _description(*parts):
    descriptions = []
    for part in parts:
        if not _text(part):
            continue
        parser = _PlainText()
        parser.feed(part)
        parser.close()
        lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
        text = "\n".join(filter(None, lines))
        if text and text not in descriptions:
            descriptions.append(text)
    return "\n\n".join(descriptions) or None


def _url(value, base=None):
    text = _text(value)
    if not text:
        return None
    try:
        parsed = urlsplit(urljoin(base, text) if base else text)
        if parsed.scheme in {"http", "https"} and parsed.hostname:
            return parsed.geturl()
    except ValueError:
        return None
    return None


def _skills(values):
    result = {}
    for value in _array(values):
        if name := _name(value):
            result.setdefault(name.casefold(), name)
    return list(result.values())


def _locations(*places):
    result = {}
    for name, kind in places:
        if name:
            result.setdefault((name.casefold(), kind), {"name": name, "kind": kind})
    return list(result.values())


_GRADES = {
    "intern": re.compile(r"\b(?:intern|стаж[её]р)\b"),
    "junior": re.compile(r"\b(?:junior|джуниор|младший)\b"),
    "middle": re.compile(r"\b(?:middle|мидл|миддл)\b"),
    "senior": re.compile(r"\b(?:senior|сеньор|старший)\b"),
    "lead": re.compile(r"\b(?:lead|тимлид|ведущий)\b"),
}


def _grade(*labels):
    for label in labels:
        if label:
            matches = [grade for grade, pattern in _GRADES.items() if pattern.search(label.casefold())]
            if matches:
                return matches[0] if len(matches) == 1 else None
    return None


def _amount(value):
    if isinstance(value, str):
        value = "".join(value.split()).replace(",", ".")
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
            return None
        try:
            value = float(value) if "." in value else int(value)
        except ValueError:
            return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return int(value) if 0 < value < 2**63 else None
    if isinstance(value, float) and isfinite(value) and 0 < value < 2**63:
        return value
    return None


_CURRENCIES = {
    "RUR": "RUB",
    "РУБ": "RUB",
    "РУБЛЬ": "RUB",
    "₽": "RUB",
    "€": "EUR",
    "$": "USD",
    "₴": "UAH",
    "₸": "KZT",
}
_PERIODS = {"hour", "shift", "day", "week", "month", "year", "project"}


def _salary(lower, upper, currency, *, gross=None, period=None, stated=None):
    lower, upper = _amount(lower), _amount(upper)
    if lower is None and upper is None:
        return None
    if lower is not None and upper is not None and lower > upper:
        return None
    if lower is not None and lower == upper and stated:
        # Trudvsem sometimes repeats the only stated bound in both numeric fields.
        if re.match(r"^от\s", stated, re.IGNORECASE):
            upper = None
        elif re.match(r"^до\s", stated, re.IGNORECASE):
            lower = None
    code = (_text(currency) or "").strip(" «»\"'.").upper()
    period = (period or "").lower()
    return {
        "from": lower,
        "to": upper,
        "currency": _CURRENCIES.get(code, code if re.fullmatch(r"[A-Z]{3}", code) else None),
        "gross": gross if isinstance(gross, bool) else None,
        "period": period if period in _PERIODS else None,
    }


def _normalize_habr(data):
    title = _text(data.get("title"))
    places = [(_name(location), "city") for location in _array(data.get("locations"))]
    locations = _locations(*places) or _locations(
        (_name(data.get("location")) or _text(data.get("shortGeo")), "area")
    )
    salary = _object(data.get("salary"))
    return {
        "title": title,
        "company": _name(data.get("company")),
        "url": _url(data.get("href"), "https://career.habr.com/"),
        "locations": locations,
        "grade": _grade(_name(data.get("qualification")), title),
        "work_formats": ["remote_available"] if data.get("remoteWork") is True else [],
        "salary": _salary(salary.get("from"), salary.get("to"), salary.get("currency")),
        "description": _description(data.get("description")),
        "skills": _skills(data.get("skills")),
    }


_CITY_IN_ADDRESS = re.compile(r"(?:^|,\s*)(?:г\.\s*|(?:город|г)\s+)([^,]+)", re.IGNORECASE)
_TRUDVSEM_FORMATS = {
    "удаленная работа": "remote",
    "дистанционная работа": "remote",
    "гибридный формат": "hybrid",
    "разъездной характер работы": "field",
}


def _normalize_trudvsem(data):
    title = _text(data.get("job-name"))
    addresses = _array(_object(data.get("addresses")).get("address"))
    cities = []
    for address in addresses:
        location = _text(_object(address).get("location"))
        match = _CITY_IN_ADDRESS.search(location) if location else None
        if match:
            cities.append((_text(match.group(1)), "city"))
    schedule = (_name(data.get("schedule")) or "").casefold().replace("ё", "е")
    work_format = _TRUDVSEM_FORMATS.get(schedule)
    return {
        "title": title,
        "company": _name(data.get("company")),
        "url": _url(data.get("vac_url")),
        "locations": _locations(*cities, (_name(data.get("region")), "region")),
        "grade": _grade(title),
        "work_formats": [work_format] if work_format else [],
        "salary": _salary(
            data.get("salary_min"),
            data.get("salary_max"),
            data.get("currency"),
            stated=_text(data.get("salary")),
        ),
        "description": _description(
            data.get("duty"),
            data.get("requirements"),
            _object(data.get("requirement")).get("qualification"),
        ),
        "skills": _skills(data.get("skills")),
    }


_HH_FORMATS = {"ON_SITE": "onsite", "REMOTE": "remote", "HYBRID": "hybrid", "FIELD_WORK": "field"}


def _normalize_hh(data):
    title = _text(data.get("name"))
    work_formats = dict.fromkeys(
        _HH_FORMATS[code]
        for entry in _array(data.get("work_format"))
        if (code := _text(_object(entry).get("id"))) in _HH_FORMATS
    )
    if not work_formats and _object(data.get("schedule")).get("id") == "remote":
        work_formats["remote"] = None
    salary = _object(data.get("salary_range")) or _object(data.get("salary"))
    mode = _object(salary.get("mode"))
    snippet = _object(data.get("snippet"))
    return {
        "title": title,
        "company": _name(data.get("employer")),
        "url": _url(data.get("alternate_url")),
        "locations": _locations((_name(data.get("area")), "area")),
        "grade": _grade(title),
        "work_formats": list(work_formats),
        "salary": _salary(
            salary.get("from"),
            salary.get("to"),
            salary.get("currency"),
            gross=salary.get("gross"),
            period=_text(mode.get("id")),
        ),
        "description": _description(data.get("description")) or _description(
            snippet.get("requirement"), snippet.get("responsibility")
        ),
        "skills": _skills(data.get("key_skills")),
    }


ADAPTERS = {"habr": _normalize_habr, "trudvsem": _normalize_trudvsem, "hh": _normalize_hh}


def _fetched_at(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError as error:
            raise InvalidVacancy("invalid fetched_at") from error
    if not isinstance(value, datetime):
        raise InvalidVacancy("missing fetched_at")
    if value.tzinfo is None:
        # PyMongo decodes BSON dates as naive UTC unless tz_aware is enabled.
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def normalize_vacancy(raw):
    source = _text(raw.get("source"))
    external_id = _text(raw.get("external_id"))
    if source not in ADAPTERS:
        raise InvalidVacancy("unsupported source")
    if not external_id:
        raise InvalidVacancy("missing external_id")
    payload = raw.get("payload")
    if not isinstance(payload, dict):
        raise InvalidVacancy("payload must be an object")

    fields = ADAPTERS[source](payload)
    if not fields["title"]:
        raise InvalidVacancy("missing vacancy title")
    return {
        "source": source,
        "external_id": external_id,
        "fetched_at": _fetched_at(raw.get("fetched_at")),
        **fields,
    }
