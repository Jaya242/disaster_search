import asyncio
import logging
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, HttpUrl

from config import get_config
from crawler import crawl_all_sources
from database import get_db
from detector import EmergencyDetector, SystemMode
from feedback import FeedbackHandler
from indexer import index_all_documents
from search import SearchRanker, TruthFilter, VerificationStatus

logger = logging.getLogger(__name__)


# ==================== Pydantic Models ====================


class SearchResultItem(BaseModel):
    """Individual search result."""
    url: str
    title: str
    summary: str | None
    source_name: str
    source_domain: str
    trust_score: float
    published_at: str | None

    # Scoring breakdown
    relevance_score: float
    freshness_score: float
    penalty: float
    final_score: float

    # Verification
    verification_status: str
    verification_reason: str
    corroborating_sources: list[str]


class SearchResponse(BaseModel):
    """Search API response."""
    query: str
    mode: str
    total_results: int
    results: list[SearchResultItem]

    # Verification summary
    verified_count: int
    unverified_count: int
    flagged_count: int


class StatusResponse(BaseModel):
    """System status response."""
    mode: str
    recent_triggers: int
    trigger_threshold: int
    time_window_seconds: int

    # Database stats
    total_documents: int
    unique_terms: int
    penalized_urls: int

    # Feedback stats
    bounce_threshold: int
    max_penalty: float


class FeedbackRequest(BaseModel):
    """Feedback (pogo-stick) request."""
    url: str


class FeedbackResponse(BaseModel):
    """Feedback response."""
    url: str
    bounce_count: int
    penalty: float
    is_penalized: bool
    message: str


class CrawlResponse(BaseModel):
    """Crawl operation response."""
    total_fetched: int
    newly_stored: int
    documents_indexed: int
    terms_indexed: int
    message: str


class ModeChangeRequest(BaseModel):
    """Request to change system mode."""
    mode: Literal["standard", "emergency"]


class ModeChangeResponse(BaseModel):
    """Response after mode change."""
    previous_mode: str
    current_mode: str
    message: str


# ==================== FastAPI App ====================


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    app = FastAPI(
        title="Disaster-Aware Search Engine",
        description="A dual-mode search engine with truth filtering for crisis situations",
        version="1.0.0",
    )

    # ==================== Search Endpoints ====================

    @app.get("/search", response_model=SearchResponse)
    async def search(
        q: str = Query(..., min_length=1, description="Search query"),
        mode: Literal["standard", "emergency"] | None = Query(
            None, description="Force specific mode (optional)"
        ),
    ) -> SearchResponse:
        """Search for documents with dual-mode ranking.

        In STANDARD mode: score = relevance * trust
        In EMERGENCY mode: score = relevance * trust * freshness * (1 - penalty)
        """
        ranker = SearchRanker()
        results = ranker.search(q, mode_override=mode)

        if not results:
            return SearchResponse(
                query=q,
                mode=mode or EmergencyDetector().get_current_mode().value,
                total_results=0,
                results=[],
                verified_count=0,
                unverified_count=0,
                flagged_count=0,
            )

        # Classify results with truth filter
        truth_filter = TruthFilter()
        classified = truth_filter.classify(results)
        summary = truth_filter.get_summary(classified)

        # Build response
        result_items = []
        for c in classified:
            r = c.result
            result_items.append(
                SearchResultItem(
                    url=r.url,
                    title=r.title,
                    summary=r.summary,
                    source_name=r.source_name,
                    source_domain=r.source_domain,
                    trust_score=r.trust_score,
                    published_at=r.published_at,
                    relevance_score=round(r.relevance_score, 4),
                    freshness_score=round(r.freshness_score, 4),
                    penalty=round(r.penalty, 4),
                    final_score=round(r.final_score, 4),
                    verification_status=c.status.value,
                    verification_reason=c.reason,
                    corroborating_sources=c.corroborating_sources,
                )
            )

        return SearchResponse(
            query=q,
            mode=results[0].mode if results else "standard",
            total_results=len(result_items),
            results=result_items,
            verified_count=summary["verified"],
            unverified_count=summary["unverified"],
            flagged_count=summary["flagged"],
        )

    # ==================== Status Endpoints ====================

    @app.get("/status", response_model=StatusResponse)
    async def get_status() -> StatusResponse:
        """Get current system status including mode and statistics."""
        detector = EmergencyDetector()
        emergency_status = detector.get_status()

        db = get_db()
        db_stats = db.get_stats()

        feedback_handler = FeedbackHandler()
        feedback_stats = feedback_handler.get_stats()

        return StatusResponse(
            mode=emergency_status["mode"],
            recent_triggers=emergency_status["recent_triggers"],
            trigger_threshold=emergency_status["trigger_threshold"],
            time_window_seconds=emergency_status["time_window_seconds"],
            total_documents=db_stats["documents"],
            unique_terms=db_stats["unique_terms"],
            penalized_urls=db_stats["penalized_urls"],
            bounce_threshold=feedback_stats["bounce_threshold"],
            max_penalty=feedback_stats["max_penalty"],
        )

    @app.post("/mode", response_model=ModeChangeResponse)
    async def change_mode(request: ModeChangeRequest) -> ModeChangeResponse:
        """Manually change the system mode."""
        detector = EmergencyDetector()
        previous = detector.get_current_mode()

        new_mode = SystemMode(request.mode)
        detector.force_mode(new_mode)

        return ModeChangeResponse(
            previous_mode=previous.value,
            current_mode=new_mode.value,
            message=f"Mode changed from {previous.value} to {new_mode.value}",
        )

    # ==================== Feedback Endpoints ====================

    @app.post("/feedback", response_model=FeedbackResponse)
    async def record_feedback(request: FeedbackRequest) -> FeedbackResponse:
        """Record a pogo-stick (bounce) signal for a URL.

        Call this when a user clicks a search result but quickly returns,
        indicating the result wasn't helpful.
        """
        handler = FeedbackHandler()
        result = handler.record_bounce(request.url)

        message = "Bounce recorded"
        if result.is_penalized:
            message = f"URL penalized with {result.penalty:.2f} penalty"

        return FeedbackResponse(
            url=result.url,
            bounce_count=result.bounce_count,
            penalty=result.penalty,
            is_penalized=result.is_penalized,
            message=message,
        )

    @app.get("/feedback/top-penalized")
    async def get_top_penalized(
        limit: int = Query(10, ge=1, le=100, description="Number of results")
    ) -> list[dict]:
        """Get the most penalized URLs."""
        handler = FeedbackHandler()
        return handler.get_top_penalized(limit)

    # ==================== Admin Endpoints ====================

    @app.post("/crawl", response_model=CrawlResponse)
    async def trigger_crawl() -> CrawlResponse:
        """Manually trigger a crawl of all RSS sources.

        This fetches new articles, stores them, indexes them,
        and processes them for emergency keywords.
        """
        # Crawl sources
        total_fetched, newly_stored = await crawl_all_sources()

        # Index new documents
        docs_indexed, terms_indexed = index_all_documents()

        # Process for emergency detection
        detector = EmergencyDetector()
        db = get_db()

        # Process newly stored documents for emergency keywords
        for doc in db.get_all_documents()[:newly_stored]:
            detector.process_document(
                doc_url=doc["url"],
                title=doc["title"],
                content=doc.get("content"),
                source_domain=doc["source_domain"],
                trust_score=doc["trust_score"],
            )

        # Check and update emergency mode
        detector.check_and_update_mode()

        return CrawlResponse(
            total_fetched=total_fetched,
            newly_stored=newly_stored,
            documents_indexed=docs_indexed,
            terms_indexed=terms_indexed,
            message=f"Crawl complete. {newly_stored} new documents stored and indexed.",
        )

    @app.post("/index")
    async def trigger_index() -> dict:
        """Manually trigger indexing of all unindexed documents."""
        docs_indexed, terms_indexed = index_all_documents()
        return {
            "documents_indexed": docs_indexed,
            "terms_indexed": terms_indexed,
            "message": f"Indexed {docs_indexed} documents with {terms_indexed} terms",
        }

    return app


# Create app instance
app = create_app()
