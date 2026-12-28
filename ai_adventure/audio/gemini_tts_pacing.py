"""Process-wide pacing and rate-limit cooldowns for Gemini speech models."""

from collections.abc import Callable
from concurrent.futures import CancelledError
from email.utils import parsedate_to_datetime
import re
from threading import Lock
import time


# Leave headroom below the observed quota of ten requests per minute.
_MIN_REQUEST_INTERVAL = 6.5


class GeminiTTSPacer:
    def __init__(self) -> None:
        self._lock = Lock()
        self._next_request: dict[str, float] = {}
        self._cooldowns: dict[str, float] = {}

    def wait_for_slot(self, model: str, is_cancelled: Callable[[], bool] | None) -> None:
        """Reserve the next request start, without blocking the UI thread."""
        while True:
            if is_cancelled is not None and is_cancelled():
                raise CancelledError()
            with self._lock:
                now = time.monotonic()
                deadline = max(self._next_request.get(model, 0), self._cooldowns.get(model, 0))
                if deadline <= now:
                    self._next_request[model] = now + _MIN_REQUEST_INTERVAL
                    return
            time.sleep(min(0.2, deadline - now))

    def pause(self, model: str, seconds: float) -> None:
        with self._lock:
            deadline = time.monotonic() + seconds
            self._cooldowns[model] = max(self._cooldowns.get(model, 0), deadline)

    def cooldown_remaining(self, model: str) -> float:
        with self._lock:
            return max(0.0, self._cooldowns.get(model, 0) - time.monotonic())


GEMINI_TTS_PACER = GeminiTTSPacer()


def retry_delay_seconds(error: Exception, attempt: int) -> float:
    """Honor Retry-After, including long waits for daily quotas."""
    response = getattr(error, "response", None)
    headers = getattr(response, "headers", {})
    hint = headers.get("Retry-After", "").strip()
    if hint.isdecimal():
        return int(hint) + 0.5
    if hint:
        try:
            return max(0.0, parsedate_to_datetime(hint).timestamp() - time.time()) + 0.5
        except (ValueError, OverflowError, OSError):
            pass

    hint = re.search(r"\bretry in\s+(\d+(?:\.\d+)?)\s*(?:s\b|seconds?\b)", str(error), re.IGNORECASE)
    if hint:
        return float(hint.group(1)) + 0.5
    return 30.0 * 2 ** min(attempt - 1, 2)
