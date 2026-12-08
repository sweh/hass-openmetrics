"""Filter metrics."""

import logging
import re
import threading
from dataclasses import dataclass, field
from functools import lru_cache

from homeassistant.exceptions import HomeAssistantError

from ..lib.metrics_core import Sample

_LOGGER = logging.getLogger(__name__)

MAX_CACHED_NAMES = 4096


class ProcessingError(HomeAssistantError):
    """Error to indicate a client processing error."""


@lru_cache(maxsize=1024)
def _compile(pattern: str) -> re.Pattern | None:
    """Compile a case-insensitive pattern, None if it is invalid."""
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error:
        _LOGGER.warning("Skipping invalid regex pattern: %s", pattern)
        return None


@lru_cache(maxsize=1024)
def _compile_label(pattern: str) -> re.Pattern:
    """Compile a case-insensitive label pattern (invalid patterns raise)."""
    return re.compile(pattern, re.IGNORECASE)


@dataclass
class MetricFilter:
    """Configuration for filtering metrics."""

    metric_key: str
    resource_label: str | None = None
    label_filters: dict[str, str] | None = None
    # Results by (pattern, metric name): the pattern is part of the key, so a
    # changed metric_key can never see stale results. Hits are lock-free (the
    # filters are shared by all clients), inserts are synchronized and bounded.
    _name_matches: dict[tuple[str, str], bool] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )
    _cache_lock: threading.Lock = field(
        default_factory=threading.Lock, init=False, repr=False, compare=False
    )

    def matches_metric(self, metric_name: str) -> bool:
        """Check if metric matches the filter criteria."""
        if self.metric_key == metric_name:
            return True
        key = self.metric_key
        cached = self._name_matches.get((key, metric_name))
        if cached is None:
            pattern = _compile(key)
            cached = pattern is not None and pattern.match(metric_name) is not None
            with self._cache_lock:
                if len(self._name_matches) >= MAX_CACHED_NAMES:
                    self._name_matches.clear()
                self._name_matches[(key, metric_name)] = cached
        return cached

    def matches_labels(self, sample: Sample) -> bool:
        """Check if sample matches the filter criteria and return matching status."""
        # Check labels if label filters not empty
        if self.label_filters:
            # Check all required labels exist and match
            for label_key, label_value in self.label_filters.items():
                # Check if required label exists
                if label_key not in sample.labels:
                    return False
                if not _compile_label(label_value).match(sample.labels[label_key]):
                    return False
        elif sample.labels:
            return False
        # Return result
        return True
