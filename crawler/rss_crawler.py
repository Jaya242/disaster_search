import asyncio
import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from typing import AsyncGenerator
from urllib.parse import urlparse

import aiohttp
import feedparser

from config import get_config, get_trust_score
from database import get_db

logger = logging.getLogger(__name__)


@dataclass
class FeedItem:
    """Represents a parsed RSS feed item."""

    url: str
    title: str
    content: str | None
    summary: str | None
    source_name: str
    source_domain: str
    category: str
    trust_score: float
    published_at: datetime | None
    content_hash: str


class RSSCrawler:
    """Async RSS feed crawler with deduplication."""

    def __init__(self):
        self.config = get_config()
        self.crawler_config = self.config.get("crawler", {})
        self.timeout = aiohttp.ClientTimeout(
            total=self.crawler_config.get("request_timeout", 30)
        )
        self.max_concurrent = self.crawler_config.get("max_concurrent", 10)
        self.semaphore = asyncio.Semaphore(self.max_concurrent)

    @staticmethod
    def _clean_html(html: str | None) -> str | None:
        """Remove HTML tags and clean up text."""
        if not html:
            return None

        # Remove HTML tags
        text = re.sub(r"<[^>]+>", " ", html)
        # Unescape HTML entities
        text = unescape(text)
        # Normalize whitespace
        text = re.sub(r"\s+", " ", text).strip()

        return text if text else None

    @staticmethod
    def _parse_date(date_str: str | None) -> datetime | None:
        """Parse various date formats to UTC datetime."""
        if not date_str:
            return None

        try:
            # Try RFC 2822 format (common in RSS)
            dt = parsedate_to_datetime(date_str)
            # Convert to UTC
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            else:
                dt = dt.astimezone(timezone.utc)
            return dt
        except (ValueError, TypeError):
            pass

        # Try ISO format
        try:
            dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
            return dt.astimezone(timezone.utc)
        except (ValueError, TypeError):
            pass

        return None

    @staticmethod
    def _compute_content_hash(title: str, content: str | None) -> str:
        """Compute a hash for deduplication."""
        text = f"{title}|{content or ''}"
        return hashlib.sha256(text.encode()).hexdigest()[:32]

    @staticmethod
    def _extract_domain(url: str) -> str:
        """Extract domain from URL."""
        parsed = urlparse(url)
        domain = parsed.netloc.lower()
        # Remove www. prefix
        if domain.startswith("www."):
            domain = domain[4:]
        return domain

    async def _fetch_feed(
        self, session: aiohttp.ClientSession, source: dict
    ) -> list[FeedItem]:
        """Fetch and parse a single RSS feed."""
        url = source["url"]
        source_name = source["name"]
        source_domain = source.get("domain", self._extract_domain(url))
        category = source.get("category", "general")

        async with self.semaphore:
            try:
                logger.info(f"Fetching feed: {source_name} ({url})")

                async with session.get(url) as response:
                    if response.status != 200:
                        logger.warning(
                            f"Failed to fetch {source_name}: HTTP {response.status}"
                        )
                        return []

                    content = await response.text()

                # Parse feed (feedparser is synchronous, but fast enough)
                feed = feedparser.parse(content)

                if feed.bozo and not feed.entries:
                    logger.warning(f"Invalid feed from {source_name}: {feed.bozo_exception}")
                    return []

                items = []
                for entry in feed.entries:
                    # Extract URL
                    item_url = entry.get("link") or entry.get("id")
                    if not item_url:
                        continue

                    # Extract title
                    title = self._clean_html(entry.get("title", "Untitled"))
                    if not title:
                        continue

                    # Extract content
                    content_raw = None
                    if "content" in entry and entry.content:
                        content_raw = entry.content[0].get("value")
                    elif "summary_detail" in entry:
                        content_raw = entry.summary_detail.get("value")

                    content = self._clean_html(content_raw)

                    # Extract summary
                    summary = self._clean_html(entry.get("summary"))

                    # Parse publication date
                    published_at = self._parse_date(
                        entry.get("published") or entry.get("updated")
                    )

                    # Get trust score for this source/category
                    trust_score = get_trust_score(source_domain, category)

                    # Compute content hash for deduplication
                    content_hash = self._compute_content_hash(title, content or summary)

                    items.append(
                        FeedItem(
                            url=item_url,
                            title=title,
                            content=content,
                            summary=summary,
                            source_name=source_name,
                            source_domain=source_domain,
                            category=category,
                            trust_score=trust_score,
                            published_at=published_at,
                            content_hash=content_hash,
                        )
                    )

                logger.info(f"Parsed {len(items)} items from {source_name}")
                return items

            except asyncio.TimeoutError:
                logger.warning(f"Timeout fetching {source_name}")
                return []
            except aiohttp.ClientError as e:
                logger.warning(f"Error fetching {source_name}: {e}")
                return []
            except Exception as e:
                logger.error(f"Unexpected error fetching {source_name}: {e}")
                return []

    async def crawl(self) -> AsyncGenerator[FeedItem, None]:
        """Crawl all configured RSS sources and yield new items."""
        sources = self.config.get("sources", [])
        db = get_db()

        async with aiohttp.ClientSession(timeout=self.timeout) as session:
            # Fetch all feeds concurrently
            tasks = [self._fetch_feed(session, source) for source in sources]
            results = await asyncio.gather(*tasks)

            # Flatten results and deduplicate
            seen_urls = set()
            seen_hashes = set()

            for items in results:
                for item in items:
                    # Skip if URL already seen in this batch
                    if item.url in seen_urls:
                        continue
                    seen_urls.add(item.url)

                    # Skip if content hash already seen (duplicate content)
                    if item.content_hash in seen_hashes:
                        continue
                    seen_hashes.add(item.content_hash)

                    # Skip if already in database
                    if db.document_exists(item.url):
                        continue

                    yield item

    async def crawl_and_store(self) -> tuple[int, int]:
        """Crawl all sources and store new items in database.

        Returns (total_fetched, newly_stored) counts.
        """
        db = get_db()
        total_fetched = 0
        newly_stored = 0

        async for item in self.crawl():
            total_fetched += 1

            success = db.insert_document(
                url=item.url,
                title=item.title,
                content=item.content,
                summary=item.summary,
                source_name=item.source_name,
                source_domain=item.source_domain,
                category=item.category,
                trust_score=item.trust_score,
                published_at=item.published_at,
                content_hash=item.content_hash,
            )

            if success:
                newly_stored += 1
                logger.debug(f"Stored: {item.title[:50]}...")

        logger.info(f"Crawl complete: {newly_stored} new items stored out of {total_fetched} fetched")
        return total_fetched, newly_stored


async def crawl_all_sources() -> tuple[int, int]:
    """Convenience function to crawl all sources."""
    crawler = RSSCrawler()
    return await crawler.crawl_and_store()
