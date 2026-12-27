from __future__ import annotations

from abc import ABC, abstractmethod

from src.models import Listing


class ScraperError(RuntimeError):
    """Raised when a rental source fails or blocks scraping."""


class BaseScraper(ABC):
    """Abstract base interface for rental website scrapers."""

    source_name: str

    @abstractmethod
    def fetch_listings(self, known_ids: set[str] | None = None) -> list[Listing]:
        """Fetch candidate rental listings, optionally stopping early on known IDs."""
