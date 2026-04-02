import logging
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from config import get_config
from database import get_db
from detector import EmergencyDetector, SystemMode
from indexer import Indexer

logger = logging.getLogger(__name__)


@dataclass
class RankedResult:
    """A search result with ranking information."""
    url: str
    title: str
    summary: str | None
    source_name: str
    source_domain: str
    trust_score: float
    published_at: str | None
    crawled_at: str

    # Scoring components
    relevance_score: float
    freshness_score: float
    penalty: float
    final_score: float

    # Mode used for ranking
    mode: str


class SearchRanker:
    """Search ranking with dual-mode (standard/emergency) scoring."""

    def __init__(self):
        self.db = get_db()
        self.config = get_config()
        self.indexer = Indexer()
        self.detector = EmergencyDetector()

        search_config = self.config.get("search", {})
        self.max_results = search_config.get("max_results", 50)
        self.freshness_half_life = search_config.get("freshness_half_life_hours", 6)

    def _calculate_freshness(self, published_at: str | None, crawled_at: str) -> float:
        """Calculate freshness score (0-1) based on publication time.

        Uses exponential decay with configurable half-life.
        """
        # Use published_at if available, otherwise crawled_at
        if published_at:
            try:
                timestamp = datetime.fromisoformat(published_at)
            except ValueError:
                timestamp = datetime.fromisoformat(crawled_at)
        else:
            timestamp = datetime.fromisoformat(crawled_at)

        # Ensure timezone-aware
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)

        now = datetime.now(timezone.utc)
        age_hours = (now - timestamp).total_seconds() / 3600

        # Exponential decay: score = 0.5^(age/half_life)
        # At half_life hours, score = 0.5
        # At 0 hours, score = 1.0
        freshness = math.pow(0.5, age_hours / self.freshness_half_life)

        return max(0.0, min(1.0, freshness))

    def _score_standard(
        self,
        relevance: float,
        trust_score: float,
        freshness: float,
        penalty: float,
    ) -> float:
        """Calculate score for standard mode.

        Standard: score = relevance * trust
        """
        return relevance * trust_score

    def _score_emergency(
        self,
        relevance: float,
        trust_score: float,
        freshness: float,
        penalty: float,
    ) -> float:
        """Calculate score for emergency mode.

        Emergency: score = relevance * trust * freshness * (1 - penalty)
        """
        penalty_multiplier = max(0.0, 1.0 - penalty)
        return relevance * trust_score * freshness * penalty_multiplier

    def search(
        self,
        query: str,
        mode_override: Literal["standard", "emergency"] | None = None,
    ) -> list[RankedResult]:
        """Execute search with appropriate ranking mode.

        Args:
            query: Search query string
            mode_override: Force a specific mode (for testing/debugging)

        Returns:
            List of ranked results
        """
        # Determine mode
        if mode_override:
            mode = SystemMode(mode_override)
        else:
            mode = self.detector.get_current_mode()

        logger.debug(f"Searching in {mode.value} mode: {query}")

        # Get matching documents from inverted index
        index_results = self.indexer.search(query)

        if not index_results:
            return []

        # Get document details
        urls = [r.doc_url for r in index_results]
        documents = self.db.get_documents_by_urls(urls)
        doc_map = {doc["url"]: doc for doc in documents}

        # Get penalties
        penalties = self.db.get_penalties_bulk(urls)

        # Normalize relevance scores (max = 1.0)
        max_relevance = max(r.relevance_score for r in index_results) or 1.0

        # Build ranked results
        results = []
        for idx_result in index_results:
            url = idx_result.doc_url
            doc = doc_map.get(url)

            if not doc:
                continue

            # Normalize relevance to 0-1
            relevance = idx_result.relevance_score / max_relevance

            # Get freshness
            freshness = self._calculate_freshness(
                doc.get("published_at"),
                doc["crawled_at"],
            )

            # Get penalty
            penalty = penalties.get(url, 0.0)

            # Calculate final score based on mode
            if mode == SystemMode.EMERGENCY:
                final_score = self._score_emergency(
                    relevance, doc["trust_score"], freshness, penalty
                )
            else:
                final_score = self._score_standard(
                    relevance, doc["trust_score"], freshness, penalty
                )

            results.append(
                RankedResult(
                    url=url,
                    title=doc["title"],
                    summary=doc.get("summary"),
                    source_name=doc["source_name"],
                    source_domain=doc["source_domain"],
                    trust_score=doc["trust_score"],
                    published_at=doc.get("published_at"),
                    crawled_at=doc["crawled_at"],
                    relevance_score=relevance,
                    freshness_score=freshness,
                    penalty=penalty,
                    final_score=final_score,
                    mode=mode.value,
                )
            )

        # Sort by final score descending
        results.sort(key=lambda r: r.final_score, reverse=True)

        # Limit results
        return results[: self.max_results]


def search(
    query: str,
    mode_override: Literal["standard", "emergency"] | None = None,
) -> list[RankedResult]:
    """Convenience function to search with ranking."""
    ranker = SearchRanker()
    return ranker.search(query, mode_override)
