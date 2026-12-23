"""The hub's own log lines, streamed into the rig's pytest output as they happen.

The hub logs with loguru, which pytest does not see: its lines go to stderr,
captured per scenario and shown only when one fails. So a half-hour run showed
nothing until each scenario ended. This passes loguru's records on to stdlib
logging, where pytest's live logging (--log-cli-level, which nightly.sh sets)
prints them while the scenario plays, along with the scenario's name as it
starts.

loguru's documented bridge (PropagateHandler). The rig's hub never calls
backend.logging_config.configure_logging, which would remove this sink.
"""
import logging

_sink_id = None


class _Propagate(logging.Handler):
    def emit(self, record):
        logging.getLogger(record.name).handle(record)


def bridge_loguru(level: str = "INFO") -> None:
    """Send loguru records at `level` and above to stdlib logging. Idempotent."""
    global _sink_id
    if _sink_id is not None:
        return
    from loguru import logger

    # Only {message}: a record from an unbound logger has no extra[context].
    _sink_id = logger.add(_Propagate(), format="{message}", level=level)
