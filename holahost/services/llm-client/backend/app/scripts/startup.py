"""What a process does before it builds its application, whichever web stack it serves.

Both entry points — `bootstrap_fastapi.py` and `bootstrap_django.py` — check
the same registry, fetch the same secrets and build the same provider, because none of
that is a property of the framework. Each then adds what is its own: its application
factory, and for Django the framework's own setup.
"""

from __future__ import annotations

import os

from config.provider_keys import key_variable
from interface.http.api_base import SERVICE_NAME
from interface.http.singletons import get_registry


def fetch_secrets_if_needed() -> None:
    """Populate secret-backed environment variables, before `Settings` is built.

    Dev: a no-op — `.env` sets them directly. Staging/prod: fetched fresh on every process
    start, by the instance role.

    A restart alone does not complete every rotation: for a credential the service merely
    *presents* — a provider's key, issued by the vendor before it reaches Secrets Manager — it
    does. For one with a second party holding a copy — the database role's password — the
    second party has to be brought into line by a deploy step, and the rotation finishes on the
    next deploy rather than on a restart.
    """
    env = os.environ.get("ENV", "dev")
    if env == "dev":
        return
    import boto3  # lazy: dev never reaches this branch, so it never pays for the import

    # AWS_REGION read directly rather than through Settings: needed before Settings can be
    # constructed. Secret ids are service-scoped: holahost/<env>/llm-client/<name>.
    client = boto3.session.Session().client("secretsmanager", region_name=os.environ["AWS_REGION"])
    # The database password, and one key per enabled provider of the registry, under its
    # `api_key_ref`.
    secrets = {"POSTGRES_PASSWORD": "db-password"}
    secrets.update({key_variable(ref): ref for ref in get_registry().enabled_key_refs().values()})
    for variable, secret in secrets.items():
        value = client.get_secret_value(SecretId=f"holahost/{env}/{SERVICE_NAME}/{secret}")
        os.environ[variable] = value["SecretString"]
