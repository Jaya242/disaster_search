import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from config import get_config
from database import get_db

logger = logging.getLogger(__name__)


@dataclass
class BounceResult:
    """Result of recording a bounce."""
    url: str
    bounce_count: int
    penalty: float
    threshold: int
    is_penalized: bool


class FeedbackHandler:
    """Pogo-stick feedback loop handler.

    Detects when users quickly return from a result (bounce) and applies
    real-time score penalties to demote low-quality results.
    """

    def __init__(self):
        self.db = get_db()
        self.config = get_config()
        feedback_config = self.config.get("feedback", {})

        self.bounce_threshold = feedback_config.get("bounce_threshold", 3)
        self.penalty_per_bounce = feedback_config.get("penalty_per_bounce", 0.1)
        self.max_penalty = feedback_config.get("max_penalty", 0.5)

    def record_bounce(self, url: str) -> BounceResult:
        """Record a bounce (pogo-stick) signal for a URL.

        A bounce indicates the user clicked a result but quickly returned,
        suggesting the result wasn't helpful.

        Returns:
            BounceResult with updated counts and penalty
        """
        # Verify URL exists in documents
        doc = self.db.get_document(url)
        if not doc:
            logger.warning(f"Bounce recorded for unknown URL: {url}")
            # Still record it for potential future documents
            pass

        bounce_count, penalty = self.db.record_bounce(url)
        is_penalized = bounce_count > self.bounce_threshold

        if is_penalized:
            logger.info(
                f"URL penalized (bounce #{bounce_count}, penalty {penalty:.2f}): {url[:50]}..."
            )

        return BounceResult(
            url=url,
            bounce_count=bounce_count,
            penalty=penalty,
            threshold=self.bounce_threshold,
            is_penalized=is_penalized,
        )

    def get_penalty(self, url: str) -> float:
        """Get current penalty for a URL."""
        return self.db.get_penalty(url)

    def get_stats(self) -> dict:
        """Get feedback system statistics."""
        db_stats = self.db.get_stats()

        return {
            "penalized_urls": db_stats["penalized_urls"],
            "bounce_threshold": self.bounce_threshold,
            "penalty_per_bounce": self.penalty_per_bounce,
            "max_penalty": self.max_penalty,
        }

    def get_top_penalized(self, limit: int = 10) -> list[dict]:
        """Get most penalized URLs."""
        with self.db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT f.url, f.bounce_count, f.penalty, f.last_bounce_at,
                       d.title, d.source_domain
                FROM feedback f
                LEFT JOIN documents d ON f.url = d.url
                WHERE f.penalty > 0
                ORDER BY f.penalty DESC, f.bounce_count DESC
                LIMIT ?
            """,
                (limit,),
            )

            return [
                {
                    "url": row["url"],
                    "title": row["title"] or "Unknown",
                    "source_domain": row["source_domain"] or "Unknown",
                    "bounce_count": row["bounce_count"],
                    "penalty": row["penalty"],
                    "last_bounce_at": row["last_bounce_at"],
                }
                for row in cursor.fetchall()
            ]


def record_bounce(url: str) -> BounceResult:
    """Convenience function to record a bounce."""
    handler = FeedbackHandler()
    return handler.record_bounce(url)


def get_feedback_stats() -> dict:
    """Convenience function to get feedback stats."""
    handler = FeedbackHandler()
    return handler.get_stats()
