"""This service's half of the platform logging contract.

The logger, the allowlist mechanism, the scrubber and the core field set live in
`holahost-observability`. What is this service's own is the list below: the fields it
emits on `op_completed` beyond the platform's core seven.

`log_event` is re-exported so the rest of the service keeps importing it from one place,
but it is the library's own function: the allowlist it enforces is process state that
`configure_logging` sets, not something bound into a callable and passed around. That is
what lets the platform's own writers — the edge's rejection log, its exception handlers —
emit without a service handing them anything.
"""

from __future__ import annotations

import logging

from holahost_observability import DisallowedLogFieldError, log_event
from holahost_observability import configure_logging as _configure_logging

SERVICE_LOG_FIELDS = frozenset(
    {
        "document_id",
        "version",
        "attempt",
        "chunk_count",
        "hits",
        "top_score",
        "stage_ms",
        "since_accepted_ms",
        "redriven",
    }
)
"""Fields only this service emits. The platform's own (`request_id`, `client_id`, `sub`,
`route`, `outcome`, `duration_ms`, `error_reason`) come from `CORE_LOG_FIELDS` and are not
repeated here. `version`, `attempt`, `chunk_count` and `stage_ms` are a task run's: which
upload it indexed, which start of it this was, and what it came to. `since_accepted_ms` is
how long ago the run's upload was accepted, `redriven` whether its task came back from the
dead-letter queue."""


def configure_logging(level: int = logging.INFO) -> None:
    """Install the platform logger and declare this service's own fields.

    Called once by the process's entry point — `scripts/bootstrap_fastapi.py` or
    `scripts/bootstrap_django.py`, whichever stack serves — before anything logs. Until it runs,
    only the platform's core fields are accepted — a service field logged too early raises
    rather than slipping through, which is the safe direction.
    """
    _configure_logging(level, extra_fields=SERVICE_LOG_FIELDS)


__all__ = ["SERVICE_LOG_FIELDS", "DisallowedLogFieldError", "configure_logging", "log_event"]
