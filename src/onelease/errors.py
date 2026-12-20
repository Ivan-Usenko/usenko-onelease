"""Ієрархія винятків застосунку: один корінь, кілька конкретних нащадків."""


class OneleaseError(Exception):
    """Базовий виняток застосунку."""


class SourceError(OneleaseError):
    """Проблема з джерелом даних: файл, мережа, формат."""


class ParseError(SourceError):
    """Запис не вдалося розібрати."""


class ConfigError(OneleaseError):
    """Некоректна конфігурація застосунку."""


class StorageError(OneleaseError):
    """Проблема зі сховищем: підключення, схема, транзакція."""


class DuplicateError(OneleaseError):
    """Запис суперечить наявному стану: така пара «назва + компанія» вже є.

    Навмисно не нащадок StorageError: сховище працює справно, конфліктує
    сам запит. API перетворює цей виняток на 409, а StorageError — на 503.
    """
