"""Нормализация и маскирование номеров телефонов."""
from __future__ import annotations


def normalize_phone(value: str | None) -> str:
    """Оставляет только цифры; российский номер с 8 в начале приводит к 7."""
    digits = "".join(ch for ch in (value or "") if ch.isdigit())
    if len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    return digits


def mask_phone(value: str | None) -> str:
    """Маскирует номер для логов: +*******4567."""
    digits = normalize_phone(value)
    if not digits:
        return "—"
    if len(digits) <= 4:
        return "+" + "*" * len(digits)
    return "+" + "*" * (len(digits) - 4) + digits[-4:]
