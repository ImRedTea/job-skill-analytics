"""Коллекторы сырых вакансий из разных источников."""

from .base import BaseCollector
from .kaggle_import import KaggleCsvCollector

__all__ = ["BaseCollector", "KaggleCsvCollector"]
