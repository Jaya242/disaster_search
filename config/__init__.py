import yaml
from pathlib import Path
from typing import Any

_config: dict | None = None


def load_config(config_path: str | None = None) -> dict[str, Any]:
    """Load configuration from YAML file."""
    global _config

    if _config is not None and config_path is None:
        return _config

    if config_path is None:
        config_path = Path(__file__).parent / "settings.yaml"
    else:
        config_path = Path(config_path)

    with open(config_path, "r") as f:
        _config = yaml.safe_load(f)

    return _config


def get_config() -> dict[str, Any]:
    """Get loaded configuration, loading if necessary."""
    if _config is None:
        return load_config()
    return _config


def get_trust_score(domain: str, category: str = "general") -> float:
    """Get trust score for a domain and category."""
    config = get_config()
    trust_scores = config.get("trust_scores", {})

    # Try exact domain match
    if domain in trust_scores:
        return trust_scores[domain].get(category, trust_scores[domain].get("general", 0.5))

    # Try subdomain match (e.g., www.fema.gov -> fema.gov)
    for known_domain in trust_scores:
        if known_domain != "_default" and domain.endswith(known_domain):
            return trust_scores[known_domain].get(category, trust_scores[known_domain].get("general", 0.5))

    # Fall back to default
    return trust_scores.get("_default", {}).get(category, 0.3)
