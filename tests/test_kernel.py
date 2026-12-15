"""Kernel invariants independent of HTTP or external providers."""

from uuid import uuid4

from rdflib import Graph
from rdflib.namespace import RDF, SH

from aegis.kernel.policy import compile_artifact
from aegis.kernel.types import Grant, IdentityContext, Resource, permits


def test_scoped_roles_isolate_siblings_and_allow_explicit_cross_team_access():
    org, other_org, root, team_a, team_b = [uuid4() for _ in range(5)]
    context = IdentityContext(org, user_id=uuid4(), grants=(Grant("agents.create", team_a, True),))
    assert permits(context, "agent.create", Resource(org, team_a), frozenset({root, team_a}))
    assert not permits(context, "agent.create", Resource(org, team_b), frozenset({root, team_b}))
    assert not permits(
        context, "agent.create", Resource(other_org, team_a), frozenset({root, team_a})
    )
    assert not permits(context, "access.grant", Resource(org, team_a), frozenset({root, team_a}))
    supervisor = IdentityContext(
        org,
        user_id=uuid4(),
        grants=(Grant("agents.create", team_a, True), Grant("agents.create", team_b, True)),
    )
    assert permits(supervisor, "agent.create", Resource(org, team_b), frozenset({root, team_b}))


def test_machine_identity_never_inherits_human_privileges():
    org, unit, agent = uuid4(), uuid4(), uuid4()
    context = IdentityContext(org, agent_id=agent, grants=(Grant("admin", unit, True),))
    assert permits(context, "agent.evaluate", Resource(org, unit, agent), frozenset({unit}))
    assert not permits(context, "agent.evaluate", Resource(org, unit, uuid4()), frozenset({unit}))
    assert not permits(context, "agent.keys", Resource(org, unit, agent), frozenset({unit}))


def test_published_shape_names_cannot_collide():
    source = 'policy "same-name"\n  when Action\n  then deny\n  reason "blocked"'
    first = Graph().parse(data=compile_artifact(source, uuid4(), 1), format="turtle")
    second = Graph().parse(data=compile_artifact(source, uuid4(), 1), format="turtle")
    assert set(first.subjects(RDF.type, SH.NodeShape)).isdisjoint(
        second.subjects(RDF.type, SH.NodeShape)
    )
    assert len(set((first + second).subjects(RDF.type, SH.NodeShape))) == 2


def test_rule_permissions_are_separate_actions():
    org, root, child = uuid4(), uuid4(), uuid4()
    author = IdentityContext(org, user_id=uuid4(), grants=(Grant("rules.create", root, True),))
    assert permits(author, "rule.create", Resource(org, root), frozenset({root}))
    assert not permits(author, "rule.edit", Resource(org, root), frozenset({root}))
    assert not permits(author, "rule.delete", Resource(org, root), frozenset({root}))
    assert not permits(author, "people.manage", Resource(org, root), frozenset({root}))
    assert not permits(author, "audit.read", Resource(org, child), frozenset({root, child}))


def test_team_grants_reach_down_the_tree_but_not_up():
    org, root, team, sub = uuid4(), uuid4(), uuid4(), uuid4()
    senior = IdentityContext(org, user_id=uuid4(), grants=(Grant("rules.edit", team, True),))
    assert permits(senior, "rule.edit", Resource(org, team), frozenset({root, team}))
    assert permits(senior, "rule.edit", Resource(org, sub), frozenset({root, team, sub}))
    # A company-wide rule lives at the root, above the team: out of reach.
    assert not permits(senior, "rule.edit", Resource(org, root), frozenset({root}))


def test_own_grants_match_only_the_owners_resources():
    org, root, team = uuid4(), uuid4(), uuid4()
    me, colleague = uuid4(), uuid4()
    junior = IdentityContext(
        org, user_id=me, grants=(Grant("agents.manage", root, True, own=True),)
    )
    mine = Resource(org, team, uuid4(), owner_id=me)
    theirs = Resource(org, team, uuid4(), owner_id=colleague)
    assert permits(junior, "agent.configure", mine, frozenset({root, team}))
    assert not permits(junior, "agent.configure", theirs, frozenset({root, team}))
    # An own grant stored at the root must never behave like company-wide access.
    assert not permits(junior, "agent.configure", Resource(org, root), frozenset({root}))


def test_admin_implies_everything():
    org, root = uuid4(), uuid4()
    admin = IdentityContext(org, user_id=uuid4(), grants=(Grant("admin", root, True),))
    for action in ("rule.delete", "people.manage", "subscription.rules", "unit.manage"):
        assert permits(admin, action, Resource(org, root), frozenset({root}))
