"""The Django REST Framework binding of this service's HTTP interface.

One of two bindings of one interface; its peer is `interface/fastapi`. Both serve the same
routes, the same error contract and the same `docs/openapi.json` — this one from Django REST
Framework over Django ORM, that one from FastAPI over SQLAlchemy. Everything that is not a
framework's lives in `interface/http` and is used from both as it stands: the base path,
the edge's values, the error table, and what each operation does. What this package adds is
DRF's own half: views, serializers, URL patterns, and the composition of the Django-side
adapters.

Only `app.py` may be imported before Django is set up. The other modules import Django
REST Framework and the ORM's models, both of which read Django's settings as they load;
Django imports them itself, through the URL configuration.
"""
