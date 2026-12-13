from __future__ import annotations

from holahost_django import DjangoUnitOfWork, bind_rls_owner

from domain.value_objects.owner_subject import OwnerSubject


class DjangoOwnerScope:
    """Adapter for the `OwnerScope` port (application/ports/owner_scope.py) — scopes the
    unit of work's transaction through Postgres row-level security: the policies on
    `documents` and `chunks` read the setting bound here, which is why no repository of
    this stack filters by owner in its own query.

    Its peer is `SqlAlchemyOwnerScope`, which binds the same setting on SQLAlchemy's
    connection. The ORM never names a connection, so this is also the one place of this
    stack's storage that asks the unit of work for its own.
    """

    def __init__(self, uow: DjangoUnitOfWork) -> None:
        self._uow = uow

    def bind(self, owner: OwnerSubject) -> None:
        bind_rls_owner(self._uow.connection(), owner.value)
