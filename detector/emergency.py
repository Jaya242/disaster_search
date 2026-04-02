import logging
import re
from datetime import datetime, timezone
from enum import Enum

from config import get_config
from database import get_db

logger = logging.getLogger(__name__)


class SystemMode(Enum):
    """System operating mode."""
    STANDARD = "standard"
    EMERGENCY = "emergency"


class EmergencyDetector:
    """Automatic emergency mode detection based on keyword frequency."""

    STATE_KEY = "system_mode"

    def __init__(self):
        self.db = get_db()
        self.config = get_config()
        self.emergency_config = self.config.get("emergency", {})

        self.keywords = set(
            kw.lower() for kw in self.emergency_config.get("keywords", [])
        )
        self.min_trust = self.emergency_config.get("min_trust_threshold", 0.8)
        self.trigger_count = self.emergency_config.get("trigger_count", 5)
        self.time_window = self.emergency_config.get("time_window_seconds", 3600)
        self.cooldown = self.emergency_config.get("cooldown_seconds", 7200)

        # Compile regex for efficient keyword matching
        if self.keywords:
            pattern = r'\b(' + '|'.join(re.escape(kw) for kw in self.keywords) + r')\b'
            self.keyword_pattern = re.compile(pattern, re.IGNORECASE)
        else:
            self.keyword_pattern = None

    def get_current_mode(self) -> SystemMode:
        """Get the current system mode."""
        value, updated_at = self.db.get_state_with_time(self.STATE_KEY)

        if value is None:
            return SystemMode.STANDARD

        mode = SystemMode(value)

        # Check if emergency mode should auto-deactivate
        if mode == SystemMode.EMERGENCY and updated_at:
            updated = datetime.fromisoformat(updated_at)
            elapsed = (datetime.now(timezone.utc) - updated).total_seconds()

            # Check if there are recent triggers
            recent_count = self.db.count_recent_triggers(self.min_trust, self.time_window)

            if recent_count < self.trigger_count and elapsed > self.cooldown:
                # Cooldown expired and not enough recent triggers
                logger.info("Emergency mode auto-deactivating due to cooldown")
                self._set_mode(SystemMode.STANDARD)
                return SystemMode.STANDARD

        return mode

    def _set_mode(self, mode: SystemMode) -> None:
        """Set the system mode."""
        self.db.set_state(self.STATE_KEY, mode.value)
        logger.info(f"System mode changed to: {mode.value}")

    def find_keywords_in_text(self, text: str) -> list[str]:
        """Find emergency keywords in text."""
        if not self.keyword_pattern or not text:
            return []

        matches = self.keyword_pattern.findall(text.lower())
        return list(set(matches))  # Unique keywords

    def process_document(
        self,
        doc_url: str,
        title: str,
        content: str | None,
        source_domain: str,
        trust_score: float,
    ) -> list[str]:
        """Process a document for emergency keywords.

        Records triggers if keywords found from trusted sources.
        Returns list of keywords found.
        """
        # Combine title and content for keyword search
        full_text = f"{title} {content or ''}"
        found_keywords = self.find_keywords_in_text(full_text)

        if not found_keywords:
            return []

        # Only record triggers from trusted sources
        if trust_score >= self.min_trust:
            for keyword in found_keywords:
                self.db.record_emergency_trigger(
                    keyword=keyword,
                    doc_url=doc_url,
                    source_domain=source_domain,
                    trust_score=trust_score,
                )
            logger.debug(
                f"Recorded {len(found_keywords)} emergency triggers from {source_domain}"
            )

        return found_keywords

    def check_and_update_mode(self) -> tuple[SystemMode, int]:
        """Check trigger count and update mode if threshold exceeded.

        Returns (current_mode, recent_trigger_count).
        """
        # Clean up old triggers
        self.db.cleanup_old_triggers(self.time_window * 2)

        # Count recent triggers from trusted sources
        recent_count = self.db.count_recent_triggers(self.min_trust, self.time_window)

        current_mode = self.get_current_mode()

        if current_mode == SystemMode.STANDARD and recent_count >= self.trigger_count:
            logger.warning(
                f"Emergency threshold reached! {recent_count} triggers in {self.time_window}s"
            )
            self._set_mode(SystemMode.EMERGENCY)
            return SystemMode.EMERGENCY, recent_count

        return current_mode, recent_count

    def force_mode(self, mode: SystemMode) -> None:
        """Manually force a system mode."""
        self._set_mode(mode)

    def get_status(self) -> dict:
        """Get detailed emergency detection status."""
        mode = self.get_current_mode()
        recent_count = self.db.count_recent_triggers(self.min_trust, self.time_window)

        value, updated_at = self.db.get_state_with_time(self.STATE_KEY)

        return {
            "mode": mode.value,
            "recent_triggers": recent_count,
            "trigger_threshold": self.trigger_count,
            "time_window_seconds": self.time_window,
            "min_trust_threshold": self.min_trust,
            "last_mode_change": updated_at,
            "keywords_monitored": len(self.keywords),
        }


def check_emergency_mode() -> SystemMode:
    """Convenience function to check current mode."""
    detector = EmergencyDetector()
    return detector.get_current_mode()


def process_document_for_emergency(
    doc_url: str,
    title: str,
    content: str | None,
    source_domain: str,
    trust_score: float,
) -> list[str]:
    """Convenience function to process a document for emergency keywords."""
    detector = EmergencyDetector()
    return detector.process_document(doc_url, title, content, source_domain, trust_score)
