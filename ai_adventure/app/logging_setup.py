from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from ai_adventure.app.features import is_playtesting_build
from ai_adventure.app.run_identity import SESSION_ID, app_build_id


_initialized_log_files: set[Path] = set()
_LOG_CATEGORIES = ("debug", "info", "error", "exception")


class JsonLinesLogFormatter(logging.Formatter):
    """Serialize one log record as one JSON object."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "schema_version": 1,
            "timestamp_utc": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(timespec="milliseconds"),
            "severity": record.levelname,
            "logger": record.name,
            "filename": record.filename,
            "line": record.lineno,
            "function": record.funcName,
            "thread": record.threadName,
            "build_id": app_build_id(),
            "session_id": SESSION_ID,
            "record_id": uuid4().hex,
            "message": record.getMessage(),
        }
        operation_id = getattr(record, "operation_id", None)
        if isinstance(operation_id, str):
            payload["operation_id"] = operation_id
        tts_metrics = getattr(record, "tts_metrics", None)
        if isinstance(tts_metrics, dict):
            payload["tts"] = tts_metrics
        if record.exc_info and record.exc_info[0] is not None:
            payload["exception_type"] = record.exc_info[0].__name__
            payload["traceback"] = self.formatException(record.exc_info)
        if record.stack_info:
            payload["stack"] = self.formatStack(record.stack_info)
        return json.dumps(payload, separators=(",", ":"))


class ApplicationFileHandler(logging.FileHandler):
    """Write only records in the handler's category."""

    def __init__(self, log_file: Path, category: str) -> None:
        super().__init__(log_file, mode="a", encoding="utf-8", delay=True)
        self.category = category

    def filter(self, record: logging.LogRecord) -> bool | logging.LogRecord:
        if record.exc_info and record.exc_info[0] is not None:
            category = "exception"
        elif record.levelno >= logging.ERROR:
            category = "error"
        elif record.levelno >= logging.INFO:
            category = "info"
        else:
            category = "debug"
        return category == self.category and super().filter(record)

    def _open(self):
        Path(self.baseFilename).parent.mkdir(parents=True, exist_ok=True)
        return super()._open()


def configure_logging(logs_dir: Path) -> None:
    """Route records to four files. Reset each file once per process/path.

    Reconfiguration replaces our handlers without erasing the session.
    DEBUG records are written only by the playtesting build.
    """
    logs_dir = Path(logs_dir).resolve()
    logs_dir.mkdir(parents=True, exist_ok=True)
    formatter = JsonLinesLogFormatter()
    level = logging.DEBUG if is_playtesting_build() else logging.INFO
    handlers = []
    for category in _LOG_CATEGORIES:
        log_file = logs_dir / f"{category}.jsonl"
        if log_file not in _initialized_log_files:
            log_file.write_text("", encoding="utf-8")
            _initialized_log_files.add(log_file)
        handler = ApplicationFileHandler(log_file, category)
        handler.setLevel(level)
        handler.setFormatter(formatter)
        handlers.append(handler)

    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    for handler in root_logger.handlers[:]:
        if isinstance(handler, ApplicationFileHandler):
            root_logger.removeHandler(handler)
            handler.close()

    for handler in handlers:
        root_logger.addHandler(handler)
    logging.info("Application logging configured at %s level.", logging.getLevelName(level))
