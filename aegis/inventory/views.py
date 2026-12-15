"""Read models returned by the inventory API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

DependencyStatus = Literal["in_use", "unused", "undeclared", "removed"]
STATUS_DESCRIPTIONS: dict[str, str] = {
    "in_use": "Declared by the agent and used",
    "unused": "Declared but never used: capability the agent may not need",
    "undeclared": "Used without being declared: a shadow dependency",
    "removed": "No longer declared and never used",
}


class DependencyNode(BaseModel):
    component_id: UUID
    kind: str
    name: str
    path: str
    description: str | None = None
    provider: str | None = None
    status: DependencyStatus
    declared: bool
    declared_scope: str | None = None
    use_count: int
    first_used_at: datetime | None = None
    last_used_at: datetime | None = None
    first_declared_at: datetime | None = None
    last_declared_at: datetime | None = None
    config_changed_at: datetime | None = Field(
        default=None, description="Last time the declared configuration changed"
    )
    details: dict[str, Any] = Field(default_factory=dict)
    children: list[DependencyNode] = Field(default_factory=list)


class InventorySummary(BaseModel):
    components: int
    by_kind: dict[str, int]
    by_status: dict[str, int]
    last_declared_at: datetime | None = None
    last_used_at: datetime | None = None


class AgentInventory(BaseModel):
    agent_id: UUID
    summary: InventorySummary
    dependencies: list[DependencyNode]


class AgentInventorySummary(BaseModel):
    agent_id: UUID
    top_level_by_kind: dict[str, int] = Field(
        description="Top-level components by kind (servers, plugins, skills...), not their tools"
    )
    by_status: dict[str, int]
    last_declared_at: datetime | None = None
    last_used_at: datetime | None = None


class AgentSummaries(BaseModel):
    summaries: list[AgentInventorySummary]


class CatalogEntry(BaseModel):
    id: UUID
    kind: str
    name: str
    path: str
    parent_id: UUID | None = None
    depth: int
    description: str | None = None
    provider: str | None = None
    agent_count: int
    declaring_agents: int
    use_count: int
    first_seen_at: datetime
    last_seen_at: datetime
    last_used_at: datetime | None = None
    config_changed_at: datetime | None = None


class CatalogPage(BaseModel):
    components: list[CatalogEntry]
    next_cursor: str | None = Field(default=None, description="Pass as ?cursor= for more")


class ComponentAgent(BaseModel):
    agent_id: UUID
    agent_name: str
    agent_kind: str
    status: DependencyStatus
    declared: bool
    use_count: int
    last_used_at: datetime | None = None
    config_changed_at: datetime | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class ComponentDetail(CatalogEntry):
    children: list[CatalogEntry] = Field(default_factory=list)
    agents: list[ComponentAgent] = Field(default_factory=list)
    agents_truncated: bool = False
