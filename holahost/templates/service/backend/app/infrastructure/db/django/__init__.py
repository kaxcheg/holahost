"""The Django stack's storage: the tables as Django models (`models.py`), the repositories
over them, and Django's migrations — a Django app, because that is what holds models. Its
peer is `sqlalchemy/`, next door, with the same parts under the same names — but for
`schema.py` there: Django finds an app's models only in a module called `models`.

Two descriptions of one schema, kept identical by the integration suite, which builds a
database with each stack's migrations and compares the catalogs.
"""
