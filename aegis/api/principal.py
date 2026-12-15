"""Authenticated principal types used by the gateway."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import UUID


@dataclass(frozen=True)
class Principal:
    organization_id: UUID
    kind: Literal["api_key", "jwt"]
    scopes: tuple[str, ...] = ()
    agent_id: UUID | None = None
    api_key_id: UUID | None = None
    subject: str | None = None
    role: str | None = None
    user_id: UUID | None = None
    session_version: int = 0

    @property
    def is_admin(self) -> bool:
        return self.kind == "jwt" and self.role == "admin"

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes or "*" in self.scopes
