"""What a process does before it serves, whichever web stack the image carries and
whichever of its processes it is.

Every entry point — the application's `bootstrap_fastapi.py` and `bootstrap_django.py`, the
worker's `worker_fastapi.py` and `worker_django.py` — fetches the same secret and loads the
same embedding model, because neither is a property of the framework or of the process.
Each then adds what is its own: its database handle and the check on it, and its
application.
"""

from __future__ import annotations

import os
from typing import cast

from domain.value_objects.embedding import EMBEDDING_DIM
from infrastructure.embedding.fastembed_embedding_model import FastembedEmbeddingModel
from interface.singletons import get_embedding_model, get_settings


def fetch_password_if_needed() -> None:
    """Set `POSTGRES_PASSWORD` from Secrets Manager, before `Settings` is built.

    Dev: no-op — `.env` sets `POSTGRES_PASSWORD` directly. Staging/prod: fetched fresh on
    every process start.

    A restart alone does not complete a rotation: this only changes which password the
    *client* offers. What the role accepts is set by `scripts/provision_app_role.py`,
    which the deploy runs as the bootstrap superuser (the `postgres` image applies
    `POSTGRES_PASSWORD` at initdb and never again, and `pgdata` outlives restarts). Hence
    the runbook's "put-secret-value, then redeploy".

    Only the password: `Settings` assembles the connection from its own fields.
    """
    env = os.environ.get("ENV", "dev")
    if env == "dev":
        return
    import boto3  # lazy: dev never reaches this branch, so it never pays for the import

    # AWS_REGION read directly rather than through Settings: needed before Settings can
    # be constructed. The secret id is service-scoped.
    client = boto3.session.Session().client("secretsmanager", region_name=os.environ["AWS_REGION"])
    secret = client.get_secret_value(SecretId=f"holahost/{env}/rag-documents/db-password")
    os.environ["POSTGRES_PASSWORD"] = secret["SecretString"]


def _assert_embedding_dimension_matches(model_name: str, actual_dim: int) -> None:
    """Refuse to serve traffic on a model whose vectors do not fit the schema.

    `EMBEDDING_MODEL` is per-environment configuration, while `EMBEDDING_DIM` is a domain
    constant that also fixes the `vector(384)` column and `Embedding`'s invariant. Without
    this guard, pointing the setting at a 768-dimensional model starts cleanly, answers
    `GET /health` with 200, and turns every ingest and search into a 500. The chunker
    fails fast on the analogous `chunk_window > max_input_tokens`.

    It does NOT cover the other half of a model swap: a different model of the same 384
    dimensions passes, and its vectors are not comparable to those already stored —
    searches return confident nonsense rather than errors. Detecting that needs the model
    identity stored alongside the vectors, which the schema has no column for.
    """
    if actual_dim != EMBEDDING_DIM:
        raise RuntimeError(
            f"refusing to start: EMBEDDING_MODEL={model_name!r} produces {actual_dim}-dimensional "
            f"vectors, but this service stores and searches {EMBEDDING_DIM}-dimensional ones "
            "(domain.value_objects.embedding.EMBEDDING_DIM, and the vector column derived from "
            "it). Every ingest and every search would fail. Point EMBEDDING_MODEL back at a "
            f"{EMBEDDING_DIM}-dimensional model, or migrate the column and the constant together "
            "and re-embed everything already stored."
        )


def load_embedding_model() -> None:
    """Load the model now, so it is ready before traffic arrives, and check that it fits.

    `cast` rather than an isinstance check: `dimension()` is an extra method of the one
    adapter the getter constructs, deliberately outside the `EmbeddingModel` port.
    """
    model = cast(FastembedEmbeddingModel, get_embedding_model())
    _assert_embedding_dimension_matches(get_settings().embedding_model, model.dimension())
