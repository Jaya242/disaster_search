import json
import logging
import re
from collections import Counter
from typing import NamedTuple

from database import get_db

logger = logging.getLogger(__name__)

# Common English stop words to exclude from indexing
STOP_WORDS = frozenset([
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from",
    "has", "he", "in", "is", "it", "its", "of", "on", "that", "the",
    "to", "was", "were", "will", "with", "the", "this", "but", "they",
    "have", "had", "what", "when", "where", "who", "which", "why", "how",
    "all", "each", "every", "both", "few", "more", "most", "other",
    "some", "such", "no", "nor", "not", "only", "own", "same", "so",
    "than", "too", "very", "can", "just", "should", "now", "also",
    "into", "over", "after", "before", "between", "under", "again",
    "further", "then", "once", "here", "there", "any", "been", "being",
    "did", "do", "does", "doing", "would", "could", "might", "must",
    "shall", "because", "about", "against", "during", "through",
    "above", "below", "up", "down", "out", "off", "if", "or", "while",
])


class SearchResult(NamedTuple):
    """Result from inverted index search."""
    doc_url: str
    relevance_score: float  # Based on term frequency


class Indexer:
    """Inverted index builder and query handler."""

    def __init__(self):
        self.db = get_db()

    @staticmethod
    def tokenize(text: str) -> list[str]:
        """Tokenize text into normalized terms."""
        if not text:
            return []

        # Lowercase
        text = text.lower()

        # Extract words (alphanumeric sequences)
        tokens = re.findall(r'\b[a-z0-9]+\b', text)

        # Filter stop words and short tokens
        tokens = [t for t in tokens if t not in STOP_WORDS and len(t) > 1]

        return tokens

    @staticmethod
    def get_term_positions(tokens: list[str]) -> dict[str, list[int]]:
        """Get positions of each term in the token list."""
        positions: dict[str, list[int]] = {}
        for i, token in enumerate(tokens):
            if token not in positions:
                positions[token] = []
            positions[token].append(i)
        return positions

    def index_document(self, doc_url: str, title: str, content: str | None, summary: str | None) -> int:
        """Index a single document. Returns number of terms indexed."""
        # Combine all text, weighting title more heavily
        text_parts = []
        if title:
            # Repeat title to give it more weight
            text_parts.extend([title] * 3)
        if content:
            text_parts.append(content)
        if summary:
            text_parts.append(summary)

        full_text = " ".join(text_parts)
        tokens = self.tokenize(full_text)

        if not tokens:
            return 0

        # Count term frequencies
        term_counts = Counter(tokens)

        # Get positions
        positions = self.get_term_positions(tokens)

        # Delete existing index entries for this document
        self.db.delete_index_for_document(doc_url)

        # Build index entries
        entries = []
        for term, count in term_counts.items():
            pos_json = json.dumps(positions.get(term, []))
            entries.append((term, doc_url, count, pos_json))

        # Bulk insert
        self.db.bulk_insert_index_entries(entries)

        logger.debug(f"Indexed {len(entries)} terms for {doc_url[:50]}...")
        return len(entries)

    def index_all_unindexed(self) -> tuple[int, int]:
        """Index all documents that aren't in the inverted index.

        Returns (documents_indexed, total_terms).
        """
        docs = self.db.get_all_documents()
        docs_indexed = 0
        total_terms = 0

        for doc in docs:
            # Check if already indexed (has any terms)
            existing_terms = self.db.get_docs_for_term(doc["title"].split()[0].lower() if doc["title"] else "")
            if any(url == doc["url"] for url, _ in existing_terms):
                continue

            terms = self.index_document(
                doc_url=doc["url"],
                title=doc["title"],
                content=doc["content"],
                summary=doc["summary"],
            )
            if terms > 0:
                docs_indexed += 1
                total_terms += terms

        logger.info(f"Indexed {docs_indexed} documents with {total_terms} total term entries")
        return docs_indexed, total_terms

    def search(self, query: str) -> list[SearchResult]:
        """Search the inverted index with AND logic.

        Returns documents containing ALL query terms, ranked by relevance.
        """
        tokens = self.tokenize(query)

        if not tokens:
            return []

        # Get documents for each term
        term_docs = self.db.get_docs_for_terms(tokens)

        # Find intersection (AND logic)
        doc_sets = []
        doc_frequencies: dict[str, dict[str, int]] = {}  # url -> {term: freq}

        for term in tokens:
            docs = term_docs.get(term, [])
            if not docs:
                # If any term has no matches, AND returns empty
                return []

            url_set = set()
            for url, freq in docs:
                url_set.add(url)
                if url not in doc_frequencies:
                    doc_frequencies[url] = {}
                doc_frequencies[url][term] = freq

            doc_sets.append(url_set)

        # Intersection of all sets
        if not doc_sets:
            return []

        matching_urls = doc_sets[0]
        for url_set in doc_sets[1:]:
            matching_urls = matching_urls.intersection(url_set)

        if not matching_urls:
            return []

        # Calculate relevance scores (sum of term frequencies)
        results = []
        for url in matching_urls:
            freqs = doc_frequencies.get(url, {})
            # Simple TF-based scoring
            relevance = sum(freqs.values())
            results.append(SearchResult(doc_url=url, relevance_score=relevance))

        # Sort by relevance descending
        results.sort(key=lambda r: r.relevance_score, reverse=True)

        return results


def index_document(doc_url: str, title: str, content: str | None, summary: str | None) -> int:
    """Convenience function to index a single document."""
    indexer = Indexer()
    return indexer.index_document(doc_url, title, content, summary)


def index_all_documents() -> tuple[int, int]:
    """Convenience function to index all unindexed documents."""
    indexer = Indexer()
    return indexer.index_all_unindexed()


def search_index(query: str) -> list[SearchResult]:
    """Convenience function to search the index."""
    indexer = Indexer()
    return indexer.search(query)
