"""The budget window: where "today's spend" starts.

On its own, apart from either stack's budget repository, because both ask it: the window
is a fact about the budget, not about the library that sums it.
"""

from __future__ import annotations

from datetime import UTC, datetime


def current_window_start(now: datetime | None = None) -> datetime:
    """Midnight UTC of the day `now` falls on — the present, by default.

    Computed here and bound into the query rather than left to the database's `now()`: the query
    and `Budget.window_start`, and the `Retry-After` derived from it, then agree by construction,
    whatever time zone the session runs in.
    """
    moment = (now if now is not None else datetime.now(tz=UTC)).astimezone(UTC)
    return moment.replace(hour=0, minute=0, second=0, microsecond=0)
