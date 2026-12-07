"""The service's storage, once per stack: `sqlalchemy/` and `django/`, two folders of the
same shape. Each holds everything its stack needs to keep the service's data — the tables
(`schema.py` / `models.py`), the repositories and the migrations — and nothing of the other.
"""
