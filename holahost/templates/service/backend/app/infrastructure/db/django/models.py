"""The service's tables as Django models. Their peer is `sqlalchemy/schema.py`, the same
tables as SQLAlchemy describes them.

Rows, not entities: the domain stays persistence-ignorant, and the attribute<->column bridge
and value-object conversion live in each adapter — the same division the SQLAlchemy side
makes between its `schema.py` and its repositories.

Every name the database sees is spelt out — a table, its constraints, its indexes — and each
is the name `sqlalchemy/schema.py`'s naming convention gives the same object. Django would
otherwise invent its own, and the two stacks would describe two different schemas. One name
it cannot be given here: Django always calls a primary key `<table>_pkey`, so the migration
that creates a table renames it to the convention's `pk_<table>`.

Every field carries its type annotation, which Django itself does not need. The type
checker does: `django-stubs` resolves a field's Python type through a mypy plugin that
imports the project's settings module, and this service has none — Django is configured in
code, from the validated `Settings` (`holahost_django.conf`). Written out, the types are
checked with no plugin and no second, tooling-only description of the project:

    id: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField(primary_key=True)
"""

from __future__ import annotations

# Models go here, one per table of `sqlalchemy/schema.py`, each with `Meta.db_table` and
# its constraints and indexes named as that module names them.
