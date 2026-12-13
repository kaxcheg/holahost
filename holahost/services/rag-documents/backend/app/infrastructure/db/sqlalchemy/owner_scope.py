from __future__ import annotations

from holahost_sqlalchemy import SqlAlchemyUnitOfWork, bind_rls_owner

from domain.value_objects.owner_subject import OwnerSubject


class SqlAlchemyOwnerScope:
    """Adapter for the `OwnerScope` port (application/ports/owner_scope.py) — scopes the
    unit of work's transaction through Postgres row-level security: the policies on
    `documents` and `chunks` read the setting bound here, which is why no repository of
    this stack filters by owner in its own SQL.

    Its peer is `DjangoOwnerScope`, which binds the same setting on Django's connection.
    """

    def __init__(self, uow: SqlAlchemyUnitOfWork) -> None:
        self._uow = uow

    def bind(self, owner: OwnerSubject) -> None:
        bind_rls_owner(self._uow.connection(), owner.value)
