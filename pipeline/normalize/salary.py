"""Нормализация зарплатных вилок в рубли «на руки»."""

from dataclasses import dataclass

# Примерные среднегодовые курсы 2022 года (₽ за единицу валюты).
# Для MVP достаточно фиксированной таблицы; в отчёте стоит указать источник курсов.
RATES_2022: dict[str, float] = {
    "RUR": 1.0,
    "RUB": 1.0,
    "USD": 68.0,
    "EUR": 72.0,
    "KZT": 0.148,
    "BYR": 26.0,  # hh.ru хранит белорусский рубль под старым кодом BYR
    "BYN": 26.0,
    "UAH": 2.0,
    "UZS": 0.0062,
    "KGS": 0.82,
    "AZN": 40.0,
    "GEL": 24.0,
}

NDFL = 0.13
MIN_RUB = 10_000
MAX_RUB = 2_000_000


@dataclass(frozen=True)
class Salary:
    from_rub: float | None
    to_rub: float | None
    mid_rub: float | None  # середина вилки, ₽ на руки; None, если зарплаты нет или она подозрительна


def _to_float(value: str | None) -> float | None:
    if value is None:
        return None
    value = str(value).strip()
    if not value:
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if number > 0 else None


def _to_bool(value: str | None) -> bool | None:
    value = (value or "").strip().lower()
    if value in {"true", "1", "yes"}:
        return True
    if value in {"false", "0", "no"}:
        return False
    return None


def normalize_salary(
    salary_from: str | None,
    salary_to: str | None,
    currency: str | None,
    gross: str | None,
) -> Salary:
    """Переводит вилку в ₽ на руки.

    * валюта → рубли по ``RATES_2022``; неизвестная валюта → зарплаты нет;
    * gross (до вычета НДФЛ) → net умножением на 0.87;
    * середина: среднее «от» и «до», либо единственная указанная граница;
    * значения вне [10 тыс.; 2 млн] ₽ считаются ошибкой ввода и отбрасываются.
    """
    low, high = _to_float(salary_from), _to_float(salary_to)
    if low is None and high is None:
        return Salary(None, None, None)

    rate = RATES_2022.get((currency or "").strip().upper())
    if rate is None:
        return Salary(None, None, None)

    factor = rate * ((1 - NDFL) if _to_bool(gross) else 1.0)
    low = low * factor if low is not None else None
    high = high * factor if high is not None else None
    if low is not None and high is not None and low > high:
        low, high = high, low

    mid = (low + high) / 2 if low is not None and high is not None else (low or high)
    if mid is None or not MIN_RUB <= mid <= MAX_RUB:
        return Salary(low, high, None)
    return Salary(
        round(low) if low is not None else None,
        round(high) if high is not None else None,
        round(mid),
    )
