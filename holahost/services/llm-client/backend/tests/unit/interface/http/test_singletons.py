"""The process-wide singletons — this service's own configuration, as
`interface/http/singletons.py` builds it for both web stacks.

No stack is involved here. Each stack's `dependencies` module re-exports these getters, and
what is a stack's own — one request's object graph over its unit of work — is tested beside
it: `tests/unit/interface/fastapi/test_dependencies.py`,
`tests/unit/interface/django/test_dependencies.py`.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from holahost_http import RateLimitExceededError
from tests._support.builders import make_usage
from tests._support.registry import registry_data
from tests._support.settings import set_settings_env

from application.exceptions import DuplicateRequestError
from config.registry import RegistryFile
from domain.value_objects.budget_policy import BudgetPolicy
from domain.value_objects.budget_scope import BudgetScope
from domain.value_objects.client_id import ClientId
from domain.value_objects.idempotency_key import IdempotencyKey
from infrastructure.registry.config_providers_repo import InvalidRegistryError
from interface.http import singletons
from interface.http.edge import GENERATE_BUCKET

pytestmark = pytest.mark.usefixtures("fresh_singletons")


class TestBudgetCaps:
    def test_each_scope_gets_its_own_pair(self, monkeypatch: pytest.MonkeyPatch) -> None:
        set_settings_env(monkeypatch)
        assert singletons.get_budget_caps() == {
            BudgetScope.CLIENT: make_usage(2_000_000, 200_000),
            BudgetScope.CLIENT_DOWNGRADE: make_usage(200_000, 20_000),
            BudgetScope.PROVIDER: make_usage(10_000_000, 1_000_000),
        }


class TestTheIdempotencyStore:
    def test_is_one_store_for_the_whole_process(self, monkeypatch: pytest.MonkeyPatch) -> None:
        set_settings_env(monkeypatch)
        singletons.get_idempotency_store().begin(ClientId("cli"), IdempotencyKey("k-1"))
        with pytest.raises(DuplicateRequestError):
            singletons.get_idempotency_store().begin(ClientId("cli"), IdempotencyKey("k-1"))

    def test_keys_live_for_the_configured_ttl(self, monkeypatch: pytest.MonkeyPatch) -> None:
        set_settings_env(monkeypatch, IDEMPOTENCY_KEY_TTL_SECONDS="60")
        ttls: list[timedelta] = []
        monkeypatch.setattr(singletons, "InMemoryIdempotencyStore", ttls.append)
        singletons.get_idempotency_store()
        assert ttls == [timedelta(seconds=60)]


class TestTheRateLimiter:
    def test_generation_is_limited_per_user_of_an_exchanged_token(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_settings_env(monkeypatch, RATE_LIMIT_USER_GENERATE="2")
        limiter = singletons.get_rate_limiter()
        for _ in range(2):
            limiter.check(
                client_id="cli", subject="user-1", bucket=GENERATE_BUCKET, is_service=False
            )
        with pytest.raises(RateLimitExceededError):
            limiter.check(
                client_id="cli", subject="user-1", bucket=GENERATE_BUCKET, is_service=False
            )

    def test_a_service_token_has_a_ceiling_of_its_own(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_settings_env(monkeypatch, RATE_LIMIT_USER_GENERATE="1", RATE_LIMIT_SERVICE_GENERATE="3")
        limiter = singletons.get_rate_limiter()
        for _ in range(3):
            limiter.check(client_id="cli", subject="cli", bucket=GENERATE_BUCKET, is_service=True)
        with pytest.raises(RateLimitExceededError):
            limiter.check(client_id="cli", subject="cli", bucket=GENERATE_BUCKET, is_service=True)


class TestTheRegistry:
    def test_the_providers_repo_is_the_shipped_registry(self) -> None:
        assert singletons.get_providers_repo().resolve("fast")

    def test_provider_keys_come_from_the_environment(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
        assert singletons.get_provider_keys()["anthropic"].get_secret_value() == "sk-test"

    def test_the_generation_provider_is_built_for_the_shipped_registry(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
        assert singletons.get_generation_provider() is singletons.get_generation_provider()

    def test_the_budget_policy_is_the_registry_s_default_and_overrides(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        data = registry_data()
        data["on_budget_exhausted"] = {"default": "reject", "overrides": {"batch": "downgrade"}}
        monkeypatch.setattr(singletons, "read_registry", lambda: RegistryFile.model_validate(data))

        default, overrides = singletons.get_budget_policies()

        assert default is BudgetPolicy.REJECT
        assert overrides == {ClientId("batch"): BudgetPolicy.DOWNGRADE}

    def test_a_provider_without_an_adapter_stops_the_build_with_its_reason(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            singletons, "read_registry", lambda: RegistryFile.model_validate(registry_data())
        )
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-a")
        monkeypatch.setenv("OTHER_VENDOR_API_KEY", "sk-o")
        with pytest.raises(InvalidRegistryError, match="no adapter"):
            singletons.get_generation_provider()
