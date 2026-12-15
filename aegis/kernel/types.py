"""Framework-independent kernel contracts."""

from dataclasses import dataclass
from uuid import UUID

from aegis.kernel.permissions import PERMISSION_ACTIONS


class KernelError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message
        super().__init__(message)


@dataclass(frozen=True)
class Grant:
    # ``role`` holds a permission key from ``aegis.kernel.permissions`` (for example
    # "rules.edit" or "admin"); the column kept its historical name.
    role: str
    unit_id: UUID
    descendants: bool
    own: bool = False


@dataclass(frozen=True)
class IdentityContext:
    organization_id: UUID
    user_id: UUID | None = None
    agent_id: UUID | None = None
    grants: tuple[Grant, ...] = ()
    revision: int = 0


@dataclass(frozen=True)
class Resource:
    organization_id: UUID
    unit_id: UUID | None = None
    agent_id: UUID | None = None
    kind: str = "agent"
    # The person who created or owns the resource; "own"-scoped grants match only this.
    owner_id: UUID | None = None


ROLE_PERMISSIONS = PERMISSION_ACTIONS


def permits(
    context: IdentityContext, action: str, resource: Resource, ancestors: frozenset[UUID]
) -> bool:
    """Default-deny permission check; ancestors include the resource unit itself."""
    if context.organization_id != resource.organization_id:
        return False
    if context.agent_id is not None:
        return action == "agent.evaluate" and resource.agent_id == context.agent_id
    for grant in context.grants:
        permissions = ROLE_PERMISSIONS.get(grant.role, frozenset())
        if action not in permissions and "*" not in permissions:
            continue
        if grant.own:
            if resource.owner_id is not None and resource.owner_id == context.user_id:
                return True
            continue
        if grant.unit_id == resource.unit_id or (grant.descendants and grant.unit_id in ancestors):
            return True
    return False
