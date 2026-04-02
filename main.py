#!/usr/bin/env python3
"""
Disaster-Aware Search Engine

A dual-mode search engine that switches between Standard and Emergency modes
during crises, with truth filtering and pogo-stick feedback loops.

Usage:
    # Start the API server
    python main.py serve

    # Run a one-time crawl
    python main.py crawl

    # Search from command line
    python main.py search "earthquake california"

    # Check system status
    python main.py status
"""

import argparse
import asyncio
import logging
import sys
from pathlib import Path

# Add project root to path for imports
sys.path.insert(0, str(Path(__file__).parent))

import uvicorn

from config import load_config
from crawler import crawl_all_sources
from database import get_db
from detector import EmergencyDetector
from indexer import index_all_documents
from search import SearchRanker, TruthFilter


def setup_logging(verbose: bool = False) -> None:
    """Configure logging."""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def cmd_serve(args: argparse.Namespace) -> None:
    """Start the API server."""
    from api import app

    print(f"Starting server on http://{args.host}:{args.port}")
    print("API docs available at /docs")

    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        log_level="debug" if args.verbose else "info",
    )


def cmd_crawl(args: argparse.Namespace) -> None:
    """Run a one-time crawl of all sources."""
    async def _crawl():
        print("Starting crawl...")
        total_fetched, newly_stored = await crawl_all_sources()
        print(f"Fetched {total_fetched} items, stored {newly_stored} new documents")

        print("Indexing documents...")
        docs_indexed, terms_indexed = index_all_documents()
        print(f"Indexed {docs_indexed} documents with {terms_indexed} terms")

        # Process for emergency detection
        print("Processing for emergency keywords...")
        detector = EmergencyDetector()
        db = get_db()

        keywords_found = 0
        for doc in db.get_all_documents():
            found = detector.process_document(
                doc_url=doc["url"],
                title=doc["title"],
                content=doc.get("content"),
                source_domain=doc["source_domain"],
                trust_score=doc["trust_score"],
            )
            keywords_found += len(found)

        print(f"Found {keywords_found} emergency keyword occurrences")

        # Check mode
        mode, trigger_count = detector.check_and_update_mode()
        print(f"Current mode: {mode.value} (triggers: {trigger_count})")

    asyncio.run(_crawl())


def cmd_search(args: argparse.Namespace) -> None:
    """Search from command line."""
    query = " ".join(args.query)
    if not query:
        print("Error: Please provide a search query")
        return

    ranker = SearchRanker()
    results = ranker.search(query, mode_override=args.mode)

    if not results:
        print(f"No results found for: {query}")
        return

    # Classify results
    truth_filter = TruthFilter()
    classified = truth_filter.classify(results)

    print(f"\nSearch: {query}")
    print(f"Mode: {results[0].mode}")
    print(f"Results: {len(results)}")
    print("-" * 60)

    for i, c in enumerate(classified[:args.limit], 1):
        r = c.result
        status_icon = {
            "verified": "✓",
            "unverified": "?",
            "flagged": "⚠",
        }.get(c.status.value, "?")

        print(f"\n{i}. [{status_icon}] {r.title[:60]}...")
        print(f"   Source: {r.source_name} ({r.source_domain})")
        print(f"   Score: {r.final_score:.4f} (rel={r.relevance_score:.2f}, trust={r.trust_score:.2f})")
        print(f"   Status: {c.status.value} - {c.reason}")
        print(f"   URL: {r.url}")


def cmd_status(args: argparse.Namespace) -> None:
    """Show system status."""
    detector = EmergencyDetector()
    status = detector.get_status()

    db = get_db()
    db_stats = db.get_stats()

    print("\n=== Disaster Search Engine Status ===\n")

    print("System Mode:")
    mode_icon = "🚨" if status["mode"] == "emergency" else "✓"
    print(f"  {mode_icon} Current: {status['mode'].upper()}")
    print(f"  Triggers: {status['recent_triggers']}/{status['trigger_threshold']} (in {status['time_window_seconds']}s)")

    print("\nDatabase:")
    print(f"  Documents: {db_stats['documents']}")
    print(f"  Unique terms: {db_stats['unique_terms']}")
    print(f"  Emergency triggers: {db_stats['emergency_triggers']}")
    print(f"  Penalized URLs: {db_stats['penalized_urls']}")

    print("\nConfiguration:")
    config = load_config()
    sources = config.get("sources", [])
    print(f"  RSS sources: {len(sources)}")
    for src in sources:
        print(f"    - {src['name']} ({src['domain']})")


def cmd_init(args: argparse.Namespace) -> None:
    """Initialize the database."""
    print("Initializing database...")
    db = get_db()
    stats = db.get_stats()
    print(f"Database initialized at: {db.db_path}")
    print(f"Current stats: {stats}")


def main() -> None:
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Disaster-Aware Search Engine",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Enable verbose logging",
    )

    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # serve command
    serve_parser = subparsers.add_parser("serve", help="Start the API server")
    serve_parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Host to bind to (default: 127.0.0.1)",
    )
    serve_parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Port to bind to (default: 8000)",
    )

    # crawl command
    crawl_parser = subparsers.add_parser("crawl", help="Crawl RSS sources")

    # search command
    search_parser = subparsers.add_parser("search", help="Search from command line")
    search_parser.add_argument("query", nargs="+", help="Search query")
    search_parser.add_argument(
        "--mode",
        choices=["standard", "emergency"],
        help="Force specific mode",
    )
    search_parser.add_argument(
        "--limit",
        type=int,
        default=10,
        help="Maximum results to show (default: 10)",
    )

    # status command
    status_parser = subparsers.add_parser("status", help="Show system status")

    # init command
    init_parser = subparsers.add_parser("init", help="Initialize the database")

    args = parser.parse_args()
    setup_logging(args.verbose)

    if args.command is None:
        parser.print_help()
        return

    commands = {
        "serve": cmd_serve,
        "crawl": cmd_crawl,
        "search": cmd_search,
        "status": cmd_status,
        "init": cmd_init,
    }

    cmd_func = commands.get(args.command)
    if cmd_func:
        cmd_func(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
