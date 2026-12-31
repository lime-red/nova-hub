# backend/logging_config.py - Loguru logging configuration

import logging
import os
import re
import sys
from contextvars import ContextVar
from loguru import logger

# Context variable tracking the authenticated user for the current request.
# Set by AuthContextMiddleware; defaults to "-" (unauthenticated / background).
current_request_user: ContextVar[str] = ContextVar("current_request_user", default="-")


def _patcher(record):
    """Patch log records to ensure 'context' and 'user' always exist in extra."""
    if "context" not in record["extra"]:
        record["extra"]["context"] = "system"
    if "user" not in record["extra"]:
        record["extra"]["user"] = current_request_user.get()


# syslog priorities, by level name (loguru's and the logging module's). journald
# reads a "<N>" at the start of a stdout or stderr line as the line's priority
# (SyslogLevelPrefix=, on by default) and strips it, so `journalctl -p err`
# finds errors without matching any text (#323).
_PRIORITY = {"TRACE": 7, "DEBUG": 7, "INFO": 6, "SUCCESS": 5, "WARNING": 4,
             "ERROR": 3, "CRITICAL": 2}


# Where journald starts an entry: the text's start, and after each LF or NUL,
# unless nothing follows.
_LINE_START = re.compile(r"(?:\A|(?<=[\n\x00]))(?=.)", re.S)


def to_journal(stream) -> bool:
    """Whether `stream` is journald's own stream: systemd sets JOURNAL_STREAM
    to "<dev>:<inode>" of the stream it connected. A redirect or a terminal
    doesn't match, so nothing else sees a "<3>"."""
    want = os.environ.get("JOURNAL_STREAM", "")
    try:
        st = os.fstat(stream.fileno())
    except (AttributeError, OSError, ValueError):
        return False
    return want == f"{st.st_dev}:{st.st_ino}"


def prefixed(text: str, level: str) -> str:
    """`text` with its priority on every line: journald stores each line as an
    entry of its own, so a traceback's lines would otherwise read as info.
    Lines end where journald ends them, at LF and NUL only: str.splitlines
    also splits at CR and U+2028, which would put a "<3>" inside an entry
    (#391 F2)."""
    prefix = f"<{_PRIORITY.get(level, 6)}>"
    return _LINE_START.sub(prefix, text)


def _journal_sink(stream):
    def sink(message):
        stream.write(prefixed(str(message), message.record["level"].name))
        stream.flush()
    return sink


class _PriorityFormatter(logging.Formatter):
    """Wraps a handler's formatter (uvicorn's own), adding the prefix."""

    def __init__(self, inner: logging.Formatter):
        super().__init__()
        self.inner = inner

    def format(self, record):
        return prefixed(self.inner.format(record), record.levelname)


def _prefix_stdlib_handlers():
    """uvicorn writes through the logging module, with its own handlers, set
    up before the app is imported: give those writing to the journal the
    prefix too, so "ERROR: Exception in ASGI application" and its traceback
    are errors to journald. Their text is unchanged."""
    for name in ("", "uvicorn", "uvicorn.error", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            stream = getattr(handler, "stream", None)
            if (isinstance(handler, logging.StreamHandler) and to_journal(stream)
                    and not isinstance(handler.formatter, _PriorityFormatter)):
                handler.setFormatter(_PriorityFormatter(handler.formatter or logging.Formatter()))


def configure_logging(log_level: str = "INFO"):
    """
    Configure loguru logging for Nova Hub.

    Args:
        log_level: Logging level (DEBUG, INFO, WARNING, ERROR). Default: INFO
    """
    # Remove default logger
    logger.remove()

    # Colour only when stdout is a terminal (colorize=None lets loguru decide).
    #
    # Forcing colour sent ANSI escapes into journald under systemd. journald
    # stores any MESSAGE containing control bytes as an array of byte values
    # rather than a string, so every hub line reached OpenObserve as
    # ["27","91","51",...] and could not be searched as text. uvicorn's own
    # access lines, uncoloured, arrived as strings. NO_COLOR is honoured too.
    # Under systemd each line also carries its syslog priority (#323).
    journal = to_journal(sys.stdout)
    logger.add(
        _journal_sink(sys.stdout) if journal else sys.stdout,
        format=(
            "<green>{time:YYYY-MM-DD HH:mm:ss}</green> | "
            "<level>{level: <8}</level> | "
            "<cyan>{extra[context]: <20}</cyan> | "
            "<yellow>{extra[user]: <15}</yellow> | "
            "<level>{message}</level>"
        ),
        level=log_level,
        colorize=False if journal else None,
    )
    _prefix_stdlib_handlers()

    # Configure patcher to add default context/user
    logger.configure(patcher=_patcher)

    logger.info(f"Logging configured at {log_level} level")


def get_logger(context: str):
    """
    Get a logger bound to a specific context.

    Args:
        context: The context/service name (e.g., 'processing', 'auth', 'watcher')

    Returns:
        Logger instance bound to the specified context

    Example:
        logger = get_logger(context="processing")
        logger.info("Starting batch processing")
    """
    return logger.bind(context=context)


def init_logging_from_config(config: dict):
    """
    Initialize logging from config.toml configuration.

    Args:
        config: Configuration dictionary loaded from config.toml
    """
    # Get log level from config or environment variable
    log_level = os.getenv("NOVA_HUB_LOG_LEVEL")

    if not log_level:
        log_level = config.get("logging", {}).get("level", "INFO")

    # Validate log level
    valid_levels = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
    log_level = log_level.upper()

    if log_level not in valid_levels:
        log_level = "INFO"

    configure_logging(log_level)
