"""
Logging module for the queue system.

Configuration lives entirely in logging_config.yaml and is loaded once at
import time via logging.config.dictConfig.  Each event / endpoint has its own
named logger (queue.<event>) mapped to a dedicated rotating file handler, so
every category writes to its own file under logs/.

Public API — YamlLogger wraps a standard logging.Logger with keyword-arg
support; app.py calls _log.info("msg", sid=sid, key=val) unchanged.
"""

import logging
import logging.config
import logging.handlers  # noqa: F401 – needed so dictConfig can resolve the class
from pathlib import Path

import yaml

# ── Standard LogRecord attribute names (used by ContextFormatter) ─────────────
_BASELINE_ATTRS: frozenset[str] = frozenset({
    "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
    "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
    "created", "msecs", "relativeCreated", "thread", "threadName",
    "processName", "process", "message", "taskName",
    # Added at format() time by Formatter:
    "asctime",
})


class ContextFormatter(logging.Formatter):
    """
    Standard Formatter subclass that appends any extra fields supplied via
    logger.info(..., extra={...}) as  key=value  pairs at the end of the line.
    """

    def format(self, record: logging.LogRecord) -> str:
        base = super().format(record)
        extras = {
            k: v for k, v in vars(record).items()
            if k not in _BASELINE_ATTRS and not k.startswith("_")
        }
        if extras:
            ctx = "  |  " + "  ".join(f"{k}={v!r}" for k, v in extras.items())
            return base + ctx
        return base


class YamlLogger:
    """
    Thin adapter over logging.Logger.
    Accepts arbitrary keyword arguments and forwards them as `extra` so
    ContextFormatter can render them as key=value pairs on the log line.
    """

    def __init__(self, log_name: str) -> None:
        self._logger = logging.getLogger(f"queue.{log_name}")

    def info(self, message: str, **fields) -> None:
        self._logger.info(message, extra=fields if fields else None)

    def warning(self, message: str, **fields) -> None:
        self._logger.warning(message, extra=fields if fields else None)

    def error(self, message: str, **fields) -> None:
        self._logger.error(message, extra=fields if fields else None)


# ── Bootstrap from logging_config.yaml ────────────────────────────────────────
_CONFIG_FILE = Path("logging_config.yaml")

# Ensure logs/ exists before FileHandlers are created
Path("logs").mkdir(exist_ok=True)

if _CONFIG_FILE.exists():
    with _CONFIG_FILE.open("r", encoding="utf-8") as _fh:
        logging.config.dictConfig(yaml.safe_load(_fh))
else:
    logging.basicConfig(
        level=logging.DEBUG,
        format="%(asctime)s  %(levelname)-8s  [%(name)s]  %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    logging.warning("logging_config.yaml not found – falling back to basicConfig")
