"""What the interface tests of either stack share: the process-wide singletons, reset.

The singletons are `lru_cache`d for the life of a process, and a test builds them from an
environment it patched — so the next test would be handed the previous one's settings.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from interface.http import singletons

_GETTERS = (
    singletons.get_settings,
    singletons.get_registry,
    singletons.get_providers_repo,
    singletons.get_provider_keys,
    singletons.get_generation_provider,
    singletons.get_budget_caps,
    singletons.get_budget_policies,
    singletons.get_idempotency_store,
    singletons.get_rate_limiter,
)


@pytest.fixture
def fresh_singletons() -> Iterator[None]:
    """Each singleton is built anew in the test, and not left behind for the next one."""
    for getter in _GETTERS:
        getter.cache_clear()
    yield
    for getter in _GETTERS:
        getter.cache_clear()
