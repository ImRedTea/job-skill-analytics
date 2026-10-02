"""Общий интерфейс коллекторов вакансий."""

from abc import ABC, abstractmethod
from collections.abc import Iterator
from typing import Any


class BaseCollector(ABC):
    """Возвращает сырые записи источника без их нормализации."""

    source: str

    @abstractmethod
    def fetch(self) -> Iterator[dict[str, Any]]:
        """Читает записи источника по одной, не загружая датасет целиком."""
        raise NotImplementedError
