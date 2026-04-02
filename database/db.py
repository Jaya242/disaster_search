import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Generator

from config import get_config

_db_instance: "Database | None" = None


class Database:
    """SQLite database handler for the disaster search engine."""

    def __init__(self, db_path: str | None = None):
        if db_path is None:
            config = get_config()
            db_path = config.get("database", {}).get("path", "disaster_search.db")

        self.db_path = db_path
        self._init_schema()

    def _init_schema(self) -> None:
        """Initialize database schema."""
        with self.get_connection() as conn:
            cursor = conn.cursor()

            # Documents table - stores crawled articles
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS documents (
                    url TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    content TEXT,
                    summary TEXT,
                    source_name TEXT NOT NULL,
                    source_domain TEXT NOT NULL,
                    category TEXT DEFAULT 'general',
                    trust_score REAL NOT NULL,
                    published_at TEXT,
                    crawled_at TEXT NOT NULL,
                    content_hash TEXT
                )
            """)

            # Inverted index - term to document mapping
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS inverted_index (
                    term TEXT NOT NULL,
                    doc_url TEXT NOT NULL,
                    term_frequency INTEGER DEFAULT 1,
                    positions TEXT,
                    PRIMARY KEY (term, doc_url),
                    FOREIGN KEY (doc_url) REFERENCES documents(url) ON DELETE CASCADE
                )
            """)

            # Index on term for fast lookups
            cursor.execute("""
                CREATE INDEX IF NOT EXISTS idx_inverted_term ON inverted_index(term)
            """)

            # Emergency triggers - tracks keyword hits for auto-detection
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS emergency_triggers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    keyword TEXT NOT NULL,
                    doc_url TEXT NOT NULL,
                    source_domain TEXT NOT NULL,
                    trust_score REAL NOT NULL,
                    triggered_at TEXT NOT NULL,
                    FOREIGN KEY (doc_url) REFERENCES documents(url) ON DELETE CASCADE
                )
            """)

            # Index for time-based queries
            cursor.execute("""
                CREATE INDEX IF NOT EXISTS idx_emergency_time ON emergency_triggers(triggered_at)
            """)

            # Feedback table - pogo-stick tracking
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS feedback (
                    url TEXT PRIMARY KEY,
                    bounce_count INTEGER DEFAULT 0,
                    last_bounce_at TEXT,
                    penalty REAL DEFAULT 0.0,
                    FOREIGN KEY (url) REFERENCES documents(url) ON DELETE CASCADE
                )
            """)

            # System state table
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS system_state (
                    key TEXT PRIMARY KEY,
                    value TEXT,
                    updated_at TEXT NOT NULL
                )
            """)

            conn.commit()

    @contextmanager
    def get_connection(self) -> Generator[sqlite3.Connection, None, None]:
        """Get a database connection with context management."""
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
        finally:
            conn.close()

    # ==================== Document Operations ====================

    def insert_document(
        self,
        url: str,
        title: str,
        content: str | None,
        summary: str | None,
        source_name: str,
        source_domain: str,
        category: str,
        trust_score: float,
        published_at: datetime | None,
        content_hash: str | None = None,
    ) -> bool:
        """Insert a new document. Returns True if inserted, False if duplicate."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            try:
                cursor.execute(
                    """
                    INSERT INTO documents
                    (url, title, content, summary, source_name, source_domain,
                     category, trust_score, published_at, crawled_at, content_hash)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                    (
                        url,
                        title,
                        content,
                        summary,
                        source_name,
                        source_domain,
                        category,
                        trust_score,
                        published_at.isoformat() if published_at else None,
                        datetime.now(timezone.utc).isoformat(),
                        content_hash,
                    ),
                )
                conn.commit()
                return True
            except sqlite3.IntegrityError:
                # URL already exists (duplicate)
                return False

    def document_exists(self, url: str) -> bool:
        """Check if a document URL already exists."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT 1 FROM documents WHERE url = ?", (url,))
            return cursor.fetchone() is not None

    def get_document(self, url: str) -> dict | None:
        """Get a document by URL."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM documents WHERE url = ?", (url,))
            row = cursor.fetchone()
            return dict(row) if row else None

    def get_documents_by_urls(self, urls: list[str]) -> list[dict]:
        """Get multiple documents by URLs."""
        if not urls:
            return []
        with self.get_connection() as conn:
            cursor = conn.cursor()
            placeholders = ",".join("?" * len(urls))
            cursor.execute(f"SELECT * FROM documents WHERE url IN ({placeholders})", urls)
            return [dict(row) for row in cursor.fetchall()]

    def get_all_documents(self) -> list[dict]:
        """Get all documents."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM documents ORDER BY crawled_at DESC")
            return [dict(row) for row in cursor.fetchall()]

    # ==================== Inverted Index Operations ====================

    def insert_index_entry(
        self, term: str, doc_url: str, term_frequency: int = 1, positions: str | None = None
    ) -> None:
        """Insert or update an inverted index entry."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO inverted_index (term, doc_url, term_frequency, positions)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(term, doc_url) DO UPDATE SET
                    term_frequency = excluded.term_frequency,
                    positions = excluded.positions
            """,
                (term, doc_url, term_frequency, positions),
            )
            conn.commit()

    def bulk_insert_index_entries(self, entries: list[tuple[str, str, int, str | None]]) -> None:
        """Bulk insert inverted index entries."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.executemany(
                """
                INSERT INTO inverted_index (term, doc_url, term_frequency, positions)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(term, doc_url) DO UPDATE SET
                    term_frequency = excluded.term_frequency,
                    positions = excluded.positions
            """,
                entries,
            )
            conn.commit()

    def get_docs_for_term(self, term: str) -> list[tuple[str, int]]:
        """Get document URLs and term frequencies for a term."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT doc_url, term_frequency FROM inverted_index WHERE term = ?",
                (term.lower(),),
            )
            return [(row["doc_url"], row["term_frequency"]) for row in cursor.fetchall()]

    def get_docs_for_terms(self, terms: list[str]) -> dict[str, list[tuple[str, int]]]:
        """Get document URLs for multiple terms."""
        result = {}
        for term in terms:
            result[term] = self.get_docs_for_term(term)
        return result

    def delete_index_for_document(self, doc_url: str) -> None:
        """Delete all index entries for a document."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM inverted_index WHERE doc_url = ?", (doc_url,))
            conn.commit()

    # ==================== Emergency Trigger Operations ====================

    def record_emergency_trigger(
        self, keyword: str, doc_url: str, source_domain: str, trust_score: float
    ) -> None:
        """Record an emergency keyword trigger."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO emergency_triggers
                (keyword, doc_url, source_domain, trust_score, triggered_at)
                VALUES (?, ?, ?, ?, ?)
            """,
                (
                    keyword,
                    doc_url,
                    source_domain,
                    trust_score,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            conn.commit()

    def count_recent_triggers(self, min_trust: float, seconds: int) -> int:
        """Count emergency triggers in the time window from trusted sources."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cutoff = datetime.now(timezone.utc).isoformat()
            cursor.execute(
                """
                SELECT COUNT(*) as cnt FROM emergency_triggers
                WHERE trust_score >= ?
                AND triggered_at >= datetime(?, '-' || ? || ' seconds')
            """,
                (min_trust, cutoff, seconds),
            )
            row = cursor.fetchone()
            return row["cnt"] if row else 0

    def cleanup_old_triggers(self, seconds: int) -> None:
        """Remove triggers older than the specified window."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cutoff = datetime.now(timezone.utc).isoformat()
            cursor.execute(
                """
                DELETE FROM emergency_triggers
                WHERE triggered_at < datetime(?, '-' || ? || ' seconds')
            """,
                (cutoff, seconds),
            )
            conn.commit()

    # ==================== Feedback Operations ====================

    def record_bounce(self, url: str) -> tuple[int, float]:
        """Record a bounce (pogo-stick) for a URL. Returns (bounce_count, penalty)."""
        config = get_config()
        feedback_config = config.get("feedback", {})
        bounce_threshold = feedback_config.get("bounce_threshold", 3)
        penalty_per_bounce = feedback_config.get("penalty_per_bounce", 0.1)
        max_penalty = feedback_config.get("max_penalty", 0.5)

        with self.get_connection() as conn:
            cursor = conn.cursor()

            # Get current bounce count
            cursor.execute("SELECT bounce_count FROM feedback WHERE url = ?", (url,))
            row = cursor.fetchone()

            if row:
                new_count = row["bounce_count"] + 1
            else:
                new_count = 1

            # Calculate penalty
            excess_bounces = max(0, new_count - bounce_threshold)
            penalty = min(excess_bounces * penalty_per_bounce, max_penalty)

            # Upsert feedback record
            cursor.execute(
                """
                INSERT INTO feedback (url, bounce_count, last_bounce_at, penalty)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(url) DO UPDATE SET
                    bounce_count = excluded.bounce_count,
                    last_bounce_at = excluded.last_bounce_at,
                    penalty = excluded.penalty
            """,
                (url, new_count, datetime.now(timezone.utc).isoformat(), penalty),
            )
            conn.commit()

            return new_count, penalty

    def get_penalty(self, url: str) -> float:
        """Get the current penalty for a URL."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT penalty FROM feedback WHERE url = ?", (url,))
            row = cursor.fetchone()
            return row["penalty"] if row else 0.0

    def get_penalties_bulk(self, urls: list[str]) -> dict[str, float]:
        """Get penalties for multiple URLs."""
        if not urls:
            return {}
        with self.get_connection() as conn:
            cursor = conn.cursor()
            placeholders = ",".join("?" * len(urls))
            cursor.execute(f"SELECT url, penalty FROM feedback WHERE url IN ({placeholders})", urls)
            return {row["url"]: row["penalty"] for row in cursor.fetchall()}

    # ==================== System State Operations ====================

    def set_state(self, key: str, value: str) -> None:
        """Set a system state value."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO system_state (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
            """,
                (key, value, datetime.now(timezone.utc).isoformat()),
            )
            conn.commit()

    def get_state(self, key: str) -> str | None:
        """Get a system state value."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT value FROM system_state WHERE key = ?", (key,))
            row = cursor.fetchone()
            return row["value"] if row else None

    def get_state_with_time(self, key: str) -> tuple[str | None, str | None]:
        """Get a system state value with its update time."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT value, updated_at FROM system_state WHERE key = ?", (key,))
            row = cursor.fetchone()
            return (row["value"], row["updated_at"]) if row else (None, None)

    # ==================== Statistics ====================

    def get_stats(self) -> dict:
        """Get database statistics."""
        with self.get_connection() as conn:
            cursor = conn.cursor()

            cursor.execute("SELECT COUNT(*) as cnt FROM documents")
            doc_count = cursor.fetchone()["cnt"]

            cursor.execute("SELECT COUNT(DISTINCT term) as cnt FROM inverted_index")
            term_count = cursor.fetchone()["cnt"]

            cursor.execute("SELECT COUNT(*) as cnt FROM emergency_triggers")
            trigger_count = cursor.fetchone()["cnt"]

            cursor.execute("SELECT COUNT(*) as cnt FROM feedback WHERE penalty > 0")
            penalized_count = cursor.fetchone()["cnt"]

            return {
                "documents": doc_count,
                "unique_terms": term_count,
                "emergency_triggers": trigger_count,
                "penalized_urls": penalized_count,
            }


def get_db() -> Database:
    """Get or create the global database instance."""
    global _db_instance
    if _db_instance is None:
        _db_instance = Database()
    return _db_instance
