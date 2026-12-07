"""Request and response models for this service's routes, as FastAPI declares them. Their
peer is `interface/django/serializers.py`, once the service has a route that takes a body.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    status: Literal["ok"]
