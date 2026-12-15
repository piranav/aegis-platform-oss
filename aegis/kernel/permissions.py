"""Fine-grained permission catalog.

Access is a set of grants. Each grant is one permission at one scope:

* ``company`` - the whole organization (stored at the root team, inherited by every team)
* ``team``    - one team and every team under it
* ``own``     - only things the person created or owns (their agents and personal rules)

``admin`` is a single company-wide permission that implies everything. Several people can be
admins. Each permission expands to the kernel actions it allows; the kernel checks actions.

Organization-wide rules belong to admins: writing, changing, deleting, or applying rules can
be granted for a team or for one's own rules, never company-wide.
"""

from __future__ import annotations

from dataclasses import dataclass

COMPANY, TEAM, OWN = "company", "team", "own"


@dataclass(frozen=True)
class Permission:
    key: str
    group: str
    label: str
    description: str
    scopes: tuple[str, ...]
    actions: frozenset[str]


def _p(key, group, label, description, scopes, *actions):
    return Permission(key, group, label, description, scopes, frozenset({"unit.read", *actions}))


CATALOG: tuple[Permission, ...] = (
    Permission(
        "admin",
        "Admin",
        "Admin",
        "Full access to everything, including people, teams, settings, directories, and "
        "organization-wide rules.",
        (COMPANY,),
        frozenset({"*"}),
    ),
    _p(
        "rules.view",
        "Rules",
        "View rules",
        "See rules and where they apply.",
        (COMPANY, TEAM),
        "rule.read",
    ),
    _p(
        "rules.create",
        "Rules",
        "Create rules",
        "Write new rules for a team or for your own agents. Organization-wide rules are "
        "managed by admins.",
        (TEAM, OWN),
        "rule.create",
        "rule.read",
    ),
    _p(
        "rules.edit",
        "Rules",
        "Edit rules",
        "Change a team's rules or your own and turn them on or off.",
        (TEAM, OWN),
        "rule.edit",
        "rule.read",
    ),
    _p(
        "rules.delete",
        "Rules",
        "Delete rules",
        "Remove a team's rules or your own.",
        (TEAM, OWN),
        "rule.delete",
        "rule.read",
    ),
    _p(
        "rules.assign",
        "Rules",
        "Apply rules",
        "Apply rules to a team and its agents, or to your own agents.",
        (TEAM, OWN),
        "rule.attach",
        "rule.read",
        "agent.read",
    ),
    _p(
        "agents.view",
        "Agents",
        "View agents",
        "See agents and their settings.",
        (COMPANY, TEAM, OWN),
        "agent.read",
    ),
    _p(
        "agents.create",
        "Agents",
        "Create agents",
        "Connect new agents in this team.",
        (COMPANY, TEAM),
        "agent.create",
        "agent.read",
    ),
    _p(
        "agents.manage",
        "Agents",
        "Manage agents",
        "Configure, pause, and issue connection keys for agents.",
        (COMPANY, TEAM, OWN),
        "agent.configure",
        "agent.keys",
        "agent.operate",
        "agent.read",
    ),
    _p(
        "activity.view",
        "Visibility",
        "View activity",
        "See allowed, blocked, and reviewed actions.",
        (COMPANY, TEAM),
        "audit.read",
    ),
    _p(
        "sessions.view",
        "Visibility",
        "View sessions",
        "See agent and assistant sessions, model calls, and cost.",
        (COMPANY, TEAM),
        "sessions.read",
    ),
    _p(
        "inventory.view",
        "Visibility",
        "View plugins & dependencies",
        "See the models, tools, MCP servers, plugins, and skills agents use.",
        (COMPANY, TEAM),
        "inventory.read",
    ),
    _p(
        "subscriptions.view",
        "Subscriptions",
        "View subscriptions",
        "See employees' Claude Code, Codex, and Cursor connections.",
        (COMPANY, TEAM),
        "subscription.read",
    ),
    _p(
        "subscriptions.manage",
        "Subscriptions",
        "Manage subscriptions",
        "Invite people to connect coding assistants, and suspend or revoke them.",
        (COMPANY, TEAM),
        "subscription.manage",
        "subscription.read",
    ),
    _p(
        "subscriptions.rules",
        "Subscriptions",
        "Apply subscription rules",
        "Apply rules to Claude Code, Codex, and Cursor subscriptions.",
        (COMPANY, TEAM),
        "subscription.rules",
        "subscription.read",
        "rule.read",
    ),
    _p(
        "people.manage",
        "People",
        "Manage people",
        "Invite people, change their access (never beyond your own), and run directory syncs.",
        (COMPANY,),
        "people.manage",
    ),
    _p(
        "teams.manage",
        "People",
        "Manage teams",
        "Create, rename, move, and remove teams.",
        (COMPANY,),
        "unit.manage",
    ),
)

PERMISSIONS: dict[str, Permission] = {p.key: p for p in CATALOG}
# The kernel's action check: permission key -> actions it allows.
PERMISSION_ACTIONS: dict[str, frozenset[str]] = {p.key: p.actions for p in CATALOG}

# Pre-permission personas, kept only to migrate existing grants, invitations, and demo data.
LEGACY_ROLE_GRANTS: dict[str, tuple[tuple[str, bool], ...]] = {
    # (permission, company-wide?) - non company-wide grants keep the original team.
    "owner": (("admin", True),),
    "it_admin": (("admin", True),),
    # Rule authors write team rules; organization-wide rules are admins' alone.
    "rule_author": (("rules.view", True), ("rules.create", False), ("rules.edit", False)),
    "agent_developer": tuple(
        (p, False)
        for p in (
            "agents.view",
            "agents.create",
            "agents.manage",
            "activity.view",
            "sessions.view",
            "inventory.view",
            "rules.view",
            "rules.assign",
        )
    ),
    "agent_operator": tuple(
        (p, False)
        for p in ("agents.view", "agents.manage", "activity.view", "sessions.view", "rules.view")
    ),
    "auditor": tuple(
        (p, False)
        for p in ("agents.view", "activity.view", "sessions.view", "inventory.view", "rules.view")
    ),
    "viewer": tuple((p, False) for p in ("agents.view", "rules.view")),
}


def validate_scope(permission: str, scope: str) -> Permission:
    spec = PERMISSIONS.get(permission)
    if spec is None:
        raise ValueError(f"Unknown permission {permission!r}")
    if scope not in spec.scopes:
        allowed = ", ".join(spec.scopes)
        raise ValueError(f"{spec.label} can only be granted at: {allowed}")
    return spec


def catalog_payload() -> list[dict]:
    return [
        {
            "key": p.key,
            "group": p.group,
            "label": p.label,
            "description": p.description,
            "scopes": list(p.scopes),
        }
        for p in CATALOG
    ]
