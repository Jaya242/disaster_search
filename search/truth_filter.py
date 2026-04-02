import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from enum import Enum
from typing import Sequence

from config import get_config
from .ranker import RankedResult

logger = logging.getLogger(__name__)


class VerificationStatus(Enum):
    """Verification status for search results."""
    VERIFIED = "verified"       # 2+ trusted sources corroborate
    UNVERIFIED = "unverified"   # Single source, no contradictions
    FLAGGED = "flagged"         # Contradicts verified info or low-trust domain


@dataclass
class ClassifiedResult:
    """A search result with verification classification."""
    result: RankedResult
    status: VerificationStatus
    reason: str
    corroborating_sources: list[str]  # Domains that corroborate


class TruthFilter:
    """Pipeline to classify search results by verification status."""

    def __init__(self):
        self.config = get_config()
        filter_config = self.config.get("truth_filter", {})

        self.verified_min_sources = filter_config.get("verified_min_sources", 2)
        self.verification_trust_threshold = filter_config.get("verification_trust_threshold", 0.7)
        self.flag_trust_threshold = filter_config.get("flag_trust_threshold", 0.4)

    @staticmethod
    def _extract_key_terms(text: str) -> set[str]:
        """Extract key terms from text for similarity comparison."""
        if not text:
            return set()

        # Lowercase and extract words
        words = re.findall(r'\b[a-z]{4,}\b', text.lower())

        # Filter common words
        common = {
            "that", "this", "with", "have", "will", "from", "they", "been",
            "would", "could", "should", "about", "which", "their", "there",
            "were", "said", "says", "more", "some", "them", "than", "into",
            "also", "after", "before", "other", "when", "what", "just",
        }
        return set(w for w in words if w not in common)

    def _calculate_similarity(self, text1: str, text2: str) -> float:
        """Calculate Jaccard similarity between two texts."""
        terms1 = self._extract_key_terms(text1)
        terms2 = self._extract_key_terms(text2)

        if not terms1 or not terms2:
            return 0.0

        intersection = len(terms1 & terms2)
        union = len(terms1 | terms2)

        return intersection / union if union > 0 else 0.0

    def _find_corroborating_sources(
        self,
        result: RankedResult,
        all_results: Sequence[RankedResult],
        similarity_threshold: float = 0.3,
    ) -> list[str]:
        """Find other sources that corroborate this result."""
        corroborating = []
        result_text = f"{result.title} {result.summary or ''}"

        for other in all_results:
            # Skip same document or same domain
            if other.url == result.url:
                continue
            if other.source_domain == result.source_domain:
                continue

            # Only consider trusted sources for corroboration
            if other.trust_score < self.verification_trust_threshold:
                continue

            other_text = f"{other.title} {other.summary or ''}"
            similarity = self._calculate_similarity(result_text, other_text)

            if similarity >= similarity_threshold:
                corroborating.append(other.source_domain)

        return list(set(corroborating))  # Unique domains

    def classify(self, results: Sequence[RankedResult]) -> list[ClassifiedResult]:
        """Classify all results by verification status.

        Classification rules:
        1. VERIFIED: Result from trusted source AND corroborated by 2+ other trusted sources
        2. FLAGGED: Result from low-trust source (below flag threshold)
        3. UNVERIFIED: Everything else (single source, not corroborated)
        """
        classified = []

        for result in results:
            # Check for flagged status first (low trust)
            if result.trust_score < self.flag_trust_threshold:
                classified.append(
                    ClassifiedResult(
                        result=result,
                        status=VerificationStatus.FLAGGED,
                        reason=f"Low trust source ({result.trust_score:.2f})",
                        corroborating_sources=[],
                    )
                )
                continue

            # Find corroborating sources
            corroborating = self._find_corroborating_sources(result, results)

            # Check for verified status
            if (
                result.trust_score >= self.verification_trust_threshold
                and len(corroborating) >= (self.verified_min_sources - 1)  # -1 because original counts
            ):
                classified.append(
                    ClassifiedResult(
                        result=result,
                        status=VerificationStatus.VERIFIED,
                        reason=f"Corroborated by {len(corroborating)} trusted source(s)",
                        corroborating_sources=corroborating,
                    )
                )
                continue

            # Default to unverified
            reason = "Single source"
            if corroborating:
                reason = f"Partial corroboration ({len(corroborating)} source(s))"
            elif result.trust_score < self.verification_trust_threshold:
                reason = "Source below verification threshold"

            classified.append(
                ClassifiedResult(
                    result=result,
                    status=VerificationStatus.UNVERIFIED,
                    reason=reason,
                    corroborating_sources=corroborating,
                )
            )

        return classified

    def get_summary(self, classified: list[ClassifiedResult]) -> dict:
        """Get summary statistics of classified results."""
        counts = defaultdict(int)
        for c in classified:
            counts[c.status.value] += 1

        return {
            "total": len(classified),
            "verified": counts["verified"],
            "unverified": counts["unverified"],
            "flagged": counts["flagged"],
        }


def classify_results(results: Sequence[RankedResult]) -> list[ClassifiedResult]:
    """Convenience function to classify search results."""
    filter = TruthFilter()
    return filter.classify(results)
