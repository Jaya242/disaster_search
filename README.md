# Disaster-Aware Search Engine

A dual-mode search engine that automatically switches between **Standard** and **Emergency** modes during crises. Features truth filtering, pogo-stick feedback loops, and domain-specific trust scoring.

## Features

- **Dual-Mode Architecture**: Automatically detects crises and switches ranking algorithms
- **Multi-Source RSS Crawler**: Async fetching from FEMA, Reuters, BBC, CDC with URL deduplication
- **Inverted Index**: Keyword-based document retrieval with AND-logic query intersection
- **Truth Filter Pipeline**: Classifies results as Verified/Unverified/Flagged using cross-source validation
- **Pogo-Stick Feedback**: Detects bounce signals and applies real-time score penalties
- **Domain-Specific Trust Scores**: Different trust levels per source category (disaster, health, general)

## Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                      ASYNC RSS CRAWLER                          │
│  Fetches FEMA, Reuters, BBC, CDC + configurable sources         │
└─────────────────────────────────────────────────────────────────┘
                                 │
                                 ▼
┌─────────────────────────────────────────────────────────────────┐
│                     SQLite STORAGE                              │
│  documents │ inverted_index │ emergency_triggers │ feedback     │
└─────────────────────────────────────────────────────────────────┘
                                 │
                                 ▼
┌─────────────────────────────────────────────────────────────────┐
│                  EMERGENCY DETECTOR                             │
│  Monitors keyword frequency → auto-triggers Emergency Mode      │
└─────────────────────────────────────────────────────────────────┘
                                 │
                                 ▼
┌─────────────────────────────────────────────────────────────────┐
│                    SEARCH + RANKING                             │
│  STANDARD: score = relevance * trust                            │
│  EMERGENCY: score = relevance * trust * freshness * (1-penalty) │
└─────────────────────────────────────────────────────────────────┘
                                 │
                                 ▼
┌─────────────────────────────────────────────────────────────────┐
│                    TRUTH FILTER                                 │
│  Verified (2+ sources) │ Unverified │ Flagged (low trust)       │
└─────────────────────────────────────────────────────────────────┘
                                 │
                                 ▼
┌─────────────────────────────────────────────────────────────────┐
│                      REST API (FastAPI)                         │
│  GET /search │ GET /status │ POST /feedback │ POST /crawl       │
└─────────────────────────────────────────────────────────────────┘
```

## Installation

```bash
# Clone the repository
cd disaster_search

# Create virtual environment
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

## Quick Start

```bash
# Initialize the database
python main.py init

# Crawl RSS sources
python main.py crawl

# Start the API server
python main.py serve

# Or search from command line
python main.py search "earthquake california"
```

## API Endpoints

### Search

```bash
# Basic search
curl "http://localhost:8000/search?q=earthquake"

# Force emergency mode
curl "http://localhost:8000/search?q=earthquake&mode=emergency"
```

Response:
```json
{
  "query": "earthquake",
  "mode": "standard",
  "total_results": 5,
  "results": [
    {
      "url": "https://...",
      "title": "Earthquake hits...",
      "source_name": "FEMA",
      "trust_score": 1.0,
      "final_score": 0.85,
      "verification_status": "verified",
      "verification_reason": "Corroborated by 2 trusted source(s)",
      "corroborating_sources": ["reuters.com", "bbc.com"]
    }
  ],
  "verified_count": 3,
  "unverified_count": 2,
  "flagged_count": 0
}
```

### System Status

```bash
curl "http://localhost:8000/status"
```

Response:
```json
{
  "mode": "standard",
  "recent_triggers": 2,
  "trigger_threshold": 5,
  "total_documents": 150,
  "penalized_urls": 3
}
```

### Record Feedback (Pogo-Stick)

```bash
curl -X POST "http://localhost:8000/feedback" \
  -H "Content-Type: application/json" \
  -d '{"url": "https://example.com/article"}'
```

### Manual Mode Change

```bash
curl -X POST "http://localhost:8000/mode" \
  -H "Content-Type: application/json" \
  -d '{"mode": "emergency"}'
```

### Trigger Crawl

```bash
curl -X POST "http://localhost:8000/crawl"
```

## Configuration

Edit `config/settings.yaml` to customize:

### RSS Sources

```yaml
sources:
  - name: "FEMA"
    url: "https://www.fema.gov/feeds/disasters/rss.xml"
    domain: "fema.gov"
    category: "disaster"
```

### Trust Scores

```yaml
trust_scores:
  "fema.gov":
    disaster: 1.0
    health: 0.6
    general: 0.7
```

### Emergency Detection

```yaml
emergency:
  keywords:
    - "earthquake"
    - "hurricane"
    - "evacuation"
  trigger_count: 5          # Hits needed to trigger
  time_window_seconds: 3600 # 1 hour window
```

### Truth Filter

```yaml
truth_filter:
  verified_min_sources: 2   # Sources needed for "verified"
  flag_trust_threshold: 0.4 # Below this = "flagged"
```

## CLI Commands

```bash
# Start API server
python main.py serve --host 0.0.0.0 --port 8000

# Crawl all RSS sources
python main.py crawl

# Search from CLI
python main.py search "flood warning" --mode emergency --limit 5

# Check system status
python main.py status

# Initialize database
python main.py init

# Enable verbose logging
python main.py -v crawl
```

## Project Structure

```
disaster_search/
├── config/
│   ├── __init__.py        # Config loader
│   └── settings.yaml      # Configuration file
├── crawler/
│   ├── __init__.py
│   └── rss_crawler.py     # Async RSS fetching
├── indexer/
│   ├── __init__.py
│   └── inverted_index.py  # Tokenization + index
├── search/
│   ├── __init__.py
│   ├── ranker.py          # Dual-mode scoring
│   └── truth_filter.py    # Verification pipeline
├── detector/
│   ├── __init__.py
│   └── emergency.py       # Auto-trigger logic
├── feedback/
│   ├── __init__.py
│   └── pogo_stick.py      # Bounce detection
├── database/
│   ├── __init__.py
│   └── db.py              # SQLite operations
├── api/
│   ├── __init__.py
│   └── routes.py          # FastAPI endpoints
├── main.py                # CLI entry point
├── requirements.txt
└── README.md
```

## Scoring Formulas

### Standard Mode
```
score = relevance * trust_score
```

### Emergency Mode
```
score = relevance * trust_score * freshness * (1 - penalty)
```

Where:
- `relevance`: Term frequency-based score (0-1)
- `trust_score`: Domain-specific trust (0-1)
- `freshness`: Exponential decay based on age (0-1)
- `penalty`: Accumulated from pogo-stick bounces (0-0.5)

## Verification Status

| Status | Criteria |
|--------|----------|
| **Verified** | Trust ≥ 0.7 AND corroborated by 2+ trusted sources |
| **Unverified** | Single source OR not enough corroboration |
| **Flagged** | Trust < 0.4 (low-reputation domain) |

## License

MIT
