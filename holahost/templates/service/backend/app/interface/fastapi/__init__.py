"""The FastAPI binding of this service's HTTP interface.

One of two bindings of one interface; its peer is `interface/django`. Both serve the same
routes, the same error contract and the same `docs/openapi.json` — this one from FastAPI
over SQLAlchemy, that one from Django REST Framework over Django ORM. Everything that is
not a framework's lives in `interface/http` and is used from both as it stands: the base
path, the edge's values, the error table, and what each operation does. What this package
adds is FastAPI's own half: routers, Pydantic schemas, and the composition of the
SQLAlchemy-side adapters.
"""
