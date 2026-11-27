"""One page of a list, with the total (shared by the conversation and task services)."""

from dataclasses import dataclass
from typing import Generic, TypeVar

T = TypeVar("T")

MAX_PAGE_SIZE = 100


@dataclass
class Page(Generic[T]):
    items: list[T]
    total: int
    page: int
    page_size: int


def clamp(page: int, page_size: int) -> tuple[int, int]:
    """A valid page number (from 1) and page size (1..MAX_PAGE_SIZE)."""
    return max(page, 1), min(max(page_size, 1), MAX_PAGE_SIZE)


def like_pattern(term: str) -> str:
    """`%term%` for an ILIKE, with the wildcard characters of the term itself escaped (use with escape="\\")."""
    return "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
