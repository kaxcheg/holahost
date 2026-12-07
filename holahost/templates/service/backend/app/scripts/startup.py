"""What a process does before it builds its application, whichever web stack it serves.

Both entry points — `bootstrap_fastapi.py` and `bootstrap_django.py` — fetch the same
secrets, because that is not a property of the framework. Each then adds what is its own:
its application factory, and for Django the framework's own setup. A startup step both
stacks owe goes here, once.
"""

from __future__ import annotations

import os

from interface.http.api_base import SERVICE_NAME


def fetch_secrets_if_needed() -> None:
    """Populate secret-backed environment variables, before `Settings` is built.

    Dev: a no-op — `.env` sets them directly. Staging/prod: fetched fresh on every process
    start, by the instance role.

    A restart alone does not complete every rotation: for a credential the service merely
    *presents*, it does. For one with a second party holding a copy — a database role's
    password, a provider's key — the second party has to be brought into line by a deploy
    step, and the rotation finishes on the next deploy rather than on a restart.
    """
    env = os.environ.get("ENV", "dev")
    if env == "dev":
        return
    import boto3  # lazy: dev never reaches this branch, so it never pays for the import

    # AWS_REGION read directly rather than through Settings: needed before Settings can be
    # constructed. Secret ids are service-scoped: holahost/<env>/<svc>/<name>.
    client = boto3.session.Session().client("secretsmanager", region_name=os.environ["AWS_REGION"])
    for variable, secret in {"POSTGRES_PASSWORD": "db-password"}.items():
        value = client.get_secret_value(SecretId=f"holahost/{env}/{SERVICE_NAME}/{secret}")
        os.environ[variable] = value["SecretString"]
