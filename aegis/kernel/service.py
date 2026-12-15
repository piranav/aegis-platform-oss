"""Trusted application services; adapters provide authentication and persistence."""

from collections import OrderedDict
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from rdflib import Graph
from sqlalchemy import delete, false, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from aegis.db.models import Agent, ApiKey, Organization, Rule, TenantConcept
from aegis.engine import PolicyEngine
from aegis.kernel.catalog import PLATFORM_PREFIX, from_aegis
from aegis.kernel.constraints import (
    ConstraintArtifact,
    check_registry,
    normalize,
    selector_metadata,
)
from aegis.kernel.models import (
    AdministrativeAudit,
    ConstraintPack,
    ConstraintPackAssignment,
    ConstraintPackVersion,
    EvaluationSnapshot,
    GovernanceState,
    Membership,
    OrganizationalUnit,
    RoleAssignment,
    RuleAssignment,
    RuleVersion,
    UnitClosure,
)
from aegis.kernel.policy import compile_artifact
from aegis.kernel.repository import AuthorizationRepository, SQLAlchemyAuthorizationRepository
from aegis.kernel.rule_counters import PostgresRuleCounters
from aegis.kernel.selection import SelectiveValidationMixin
from aegis.kernel.types import IdentityContext, KernelError, Resource, permits
from aegis.types import GovernanceDecision
from aegis.validator import SHACLValidator


class ScopedValidator(SelectiveValidationMixin, SHACLValidator):
    """Never merge the legacy tenant-wide shapes into a scoped snapshot."""

    async def load(self):
        if self._loaded:
            return
        from aegis.storage.graphs import (
            AEGIS_ONTOLOGY_GRAPH,
            AEGIS_SHAPES_GRAPH,
            TENANT_ONTOLOGY_GRAPH,
        )

        self._ontology_graph = await self.storage_backend.load_graph(
            self.tenant_id, AEGIS_ONTOLOGY_GRAPH
        )
        self._ontology_graph += await self.storage_backend.load_graph(
            self.tenant_id, TENANT_ONTOLOGY_GRAPH
        )
        if not getattr(self, "registry_enforced", False):
            self._base_shapes_graph = await self.storage_backend.load_graph(
                self.tenant_id, AEGIS_SHAPES_GRAPH
            )
        self._tenant_shapes_graph = Graph()
        self._loaded = True
        self._rebuild_shapes_graph()


class ProvenanceSink:
    def __init__(self, sink, provenance):
        self.sink = sink
        self.provenance = provenance

    async def publish(self, event):
        await self.sink.publish(
            replace(
                event,
                full_payload={
                    **event.full_payload,
                    "request": getattr(self, "request_context", {}),
                    "kernel": {
                        **self.provenance,
                        "constraint_selection": event.constraint_selection,
                        # Jev's probability for each described concept, and its source.
                        "concepts": event.concepts,
                    },
                },
            )
        )


class Kernel:
    _policy_cache = OrderedDict()

    def __init__(
        self,
        session: AsyncSession,
        context: IdentityContext,
        engine_provider=None,
        authorization_repository: AuthorizationRepository | None = None,
    ):
        self.session = session
        self.authorization_repository = (
            authorization_repository or SQLAlchemyAuthorizationRepository(session)
        )
        self.context = context
        self.engine_provider = engine_provider

    @classmethod
    async def identify(cls, session, principal, engine_provider=None):
        org = await session.get(Organization, principal.organization_id)
        if org is None or org.status != "active":
            raise KernelError(403, "Organization is inactive")
        state = await session.get(GovernanceState, org.id)
        if state is None:
            raise KernelError(503, "Organization governance is not provisioned")
        if principal.kind == "api_key":
            key = await session.get(ApiKey, principal.api_key_id)
            now = datetime.now(UTC)
            if (
                key is None
                or key.organization_id != org.id
                or key.revoked_at is not None
                or (key.expires_at is not None and key.expires_at <= now)
                or key.agent_id is None
                or "evaluate" not in key.scopes
            ):
                raise KernelError(
                    401, "Agent key is expired, revoked, or not scoped for evaluation"
                )
            agent = await session.get(Agent, key.agent_id)
            if agent is None or agent.organization_id != org.id or agent.status != "active":
                raise KernelError(403, "Agent is inactive")
            if agent.kind == "subscription":
                # A subscription acts for its person; it stops when their membership does.
                member_active = await session.scalar(
                    select(Membership.active).where(
                        Membership.organization_id == org.id,
                        Membership.user_id == agent.owner_id,
                    )
                )
                if not member_active:
                    raise KernelError(403, "Organization membership is inactive")
            context = IdentityContext(org.id, agent_id=agent.id, revision=state.revision)
        else:
            if principal.user_id is None or principal.session_version != 2:
                raise KernelError(401, "Sign in again to activate your governance session")
            member = await session.scalar(
                select(Membership).where(
                    Membership.organization_id == org.id,
                    Membership.user_id == principal.user_id,
                    Membership.active.is_(True),
                )
            )
            if member is None:
                raise KernelError(403, "Organization membership is inactive")
            grants = await SQLAlchemyAuthorizationRepository(session).grants(
                org.id, principal.user_id
            )
            context = IdentityContext(
                org.id, user_id=principal.user_id, grants=grants, revision=state.revision
            )
        return cls(session, context, engine_provider)

    @property
    def org_id(self):
        return self.context.organization_id

    async def root(self):
        root = await self.session.scalar(
            select(OrganizationalUnit).where(
                OrganizationalUnit.organization_id == self.org_id,
                OrganizationalUnit.parent_id.is_(None),
            )
        )
        if root is None:
            raise KernelError(503, "Organization root is missing")
        return root

    async def ancestors(self, unit_id):
        return await self.authorization_repository.ancestors(self.org_id, unit_id)

    async def authorize(self, action, resource):
        if resource.organization_id != self.org_id:
            raise KernelError(404, "Resource not found")
        ancestors = await self.ancestors(resource.unit_id) if resource.unit_id else frozenset()
        if not permits(self.context, action, resource, ancestors):
            raise KernelError(403, "Access is not granted in this scope")

    @property
    def is_admin(self):
        # Admin is granted only at company scope (the root team), so any admin grant counts.
        return any(g.role == "admin" and not g.own for g in self.context.grants)

    async def admin(self):
        if not self.is_admin:
            raise KernelError(403, "Admin access is required")

    async def require(self, action):
        """Require an organization-level capability: admin, or the action at company scope."""
        await self.authorize(action, Resource(self.org_id, (await self.root()).id))

    def owns(self, action):
        """True if an "own"-scoped grant allows the action on the person's own resources."""
        from aegis.kernel.types import ROLE_PERMISSIONS

        return any(
            g.own
            and (
                action in ROLE_PERMISSIONS.get(g.role, ())
                or "*" in ROLE_PERMISSIONS.get(g.role, ())
            )
            for g in self.context.grants
        )

    async def can_anywhere(self, action):
        return bool(await self.allowed_units(action)) or self.owns(action)

    async def allowed_units(self, action):
        from aegis.kernel.types import ROLE_PERMISSIONS

        if self.context.agent_id is not None:
            return set()
        # Own-scoped grants never widen team-based visibility; callers add owned items.
        matching = [
            g
            for g in self.context.grants
            if not g.own
            and (
                action in ROLE_PERMISSIONS.get(g.role, ())
                or "*" in ROLE_PERMISSIONS.get(g.role, ())
            )
        ]
        direct = {g.unit_id for g in matching}
        inherited = {g.unit_id for g in matching if g.descendants}
        if not inherited:
            return direct
        descendants = await self.authorization_repository.descendants(self.org_id, inherited)
        return direct | descendants

    async def agent(self, agent_id, action="agent.read"):
        agent = await self.session.scalar(
            select(Agent).where(Agent.organization_id == self.org_id, Agent.id == agent_id)
        )
        if agent is None:
            raise KernelError(404, "Agent not found")
        await self.authorize(
            action, Resource(self.org_id, agent.unit_id, agent.id, owner_id=agent.owner_id)
        )
        return agent

    async def effective_access(self, resource):
        from aegis.kernel.types import ROLE_PERMISSIONS

        ancestors = await self.ancestors(resource.unit_id)
        candidates = set().union(*ROLE_PERMISSIONS.values()) - {"*"}
        return {
            "capabilities": sorted(
                a for a in candidates if permits(self.context, a, resource, ancestors)
            ),
            "grants": [
                {
                    "role": g.role,
                    "unit_id": str(g.unit_id),
                    "descendants": g.descendants,
                    "own": g.own,
                }
                for g in self.context.grants
                if (g.own and resource.owner_id == self.context.user_id)
                or (
                    not g.own
                    and (
                        g.unit_id == resource.unit_id or (g.descendants and g.unit_id in ancestors)
                    )
                )
            ],
        }

    async def lock(self):
        # Serialize topology, grants, and publications within an organization.
        await self.session.execute(
            select(GovernanceState)
            .where(GovernanceState.organization_id == self.org_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if self.context.user_id is not None:
            refreshed = await Kernel.identify(
                self.session,
                SimpleNamespace(
                    organization_id=self.org_id,
                    kind="jwt",
                    user_id=self.context.user_id,
                    session_version=2,
                ),
            )
            self.context = refreshed.context

    async def record(self, action, resource_id=None, details=None):
        self.session.add(
            AdministrativeAudit(
                organization_id=self.org_id,
                actor_id=self.context.user_id,
                action=action,
                resource_id=resource_id,
                details=details or {},
            )
        )
        await self.session.execute(
            update(GovernanceState)
            .where(GovernanceState.organization_id == self.org_id)
            .values(revision=GovernanceState.revision + 1)
        )
        await self.session.flush()

    async def rule_resource(self, rule=None, *, scope=None, unit_id=None, owner_id=None):
        """The resource a rule lives at: company (root), a team, or its creator's own."""
        scope = rule.scope if rule is not None else scope
        if scope == "team":
            return Resource(
                self.org_id, rule.unit_id if rule is not None else unit_id, kind="rule"
            )
        root = (await self.root()).id
        if scope == "own":
            # Personal rules sit at company level with an owner: their creator (own grants) and
            # company-wide rule managers can act on them; team-scoped managers can't.
            owner = rule.created_by if rule is not None else owner_id
            return Resource(self.org_id, root, kind="rule", owner_id=owner)
        return Resource(self.org_id, root, kind="rule")

    async def authorize_rule(self, action, rule):
        if rule.scope == "company":
            await self.require_rule_admin()
        await self.authorize(action, await self.rule_resource(rule))

    async def can_author_rules(self) -> bool:
        """Admins, and anyone who may write or edit rules somewhere: the Assistant's users."""
        return (
            self.is_admin
            or await self.can_anywhere("rule.create")
            or await self.can_anywhere("rule.edit")
        )

    async def own_agent_ids(self) -> frozenset:
        """Agents this person owns, their coding assistants included. Everyone sees their own
        agents' activity and sessions, whatever their team access."""
        if self.context.user_id is None:
            return frozenset()
        return frozenset(
            await self.session.scalars(
                select(Agent.id).where(
                    Agent.organization_id == self.org_id,
                    Agent.owner_id == self.context.user_id,
                )
            )
        )

    async def own_rule_ids(self) -> frozenset:
        """Rules this person wrote: their authors see every action those rules decided."""
        if self.context.user_id is None:
            return frozenset()
        return frozenset(
            await self.session.scalars(
                select(Rule.id).where(
                    Rule.organization_id == self.org_id,
                    Rule.created_by == self.context.user_id,
                )
            )
        )

    async def default_rule_home(self):
        """Where a new rule goes when its author doesn't say: company-wide for admins, else
        the highest team they may write rules for, else their own agents."""
        if self.is_admin:
            return "company", None
        teams = {
            unit.id: unit
            for unit in await self.session.scalars(
                select(OrganizationalUnit).where(
                    OrganizationalUnit.id.in_(await self.allowed_units("rule.create"))
                )
            )
            if unit.parent_id is not None
        }
        top = sorted((u for u in teams.values() if u.parent_id not in teams), key=lambda u: u.name)
        if top:
            return "team", top[0].id
        if self.owns("rule.create"):
            return "own", None
        raise KernelError(403, "Rule authoring access is required")

    async def require_rule_admin(self):
        """Organization-wide rules, including AEGIS's own, belong to admins."""
        if not self.is_admin:
            raise KernelError(403, "Only admins can change organization-wide rules")

    def wrote(self, rule):
        """True when this person created ``rule``."""
        return rule.created_by is not None and rule.created_by == self.context.user_id

    async def can_edit_rule(self, rule):
        """Only admins change organization-wide rules. A team or personal rule's author may
        always rewrite it, including turning it on or off; anyone else needs Edit rules
        where it lives."""
        if rule.scope == "company":
            return self.is_admin
        if self.wrote(rule):
            return True
        resource = await self.rule_resource(rule)
        ancestors = await self.ancestors(resource.unit_id) if resource.unit_id else frozenset()
        return permits(self.context, "rule.edit", resource, ancestors)

    async def authorize_rule_edit(self, rule):
        if not await self.can_edit_rule(rule):
            raise KernelError(403, "Access is not granted in this scope")

    async def visible_rule_ids(self):
        """Rules this person may see: company rules, team rules in or above a team they can
        read, and every rule they created. Other people's personal rules are visible only
        to company-wide rule managers. ``None`` means every rule."""
        from aegis.db.models import Rule

        if self.is_admin:
            return None
        read_units = await self.allowed_units("rule.read")
        if not read_units and not self.owns("rule.read"):
            # Without rule access people still see the rules they wrote.
            return set(
                await self.session.scalars(
                    select(Rule.id).where(
                        Rule.organization_id == self.org_id,
                        Rule.deleted_at.is_(None),
                        Rule.created_by == self.context.user_id,
                    )
                )
            )
        root = await self.root()
        manage_units = await self.allowed_units("rule.edit") | await self.allowed_units(
            "rule.delete"
        )
        sees_personal = root.id in manage_units
        visible_units = set(read_units)
        for unit_id in read_units:
            visible_units |= set(await self.ancestors(unit_id))
        everything_in_teams = root.id in read_units
        rows = await self.session.execute(
            select(Rule.id, Rule.scope, Rule.unit_id, Rule.created_by).where(
                Rule.organization_id == self.org_id, Rule.deleted_at.is_(None)
            )
        )
        visible = set()
        for rule_id, scope, unit_id, created_by in rows.all():
            if (
                (scope == "company" and read_units)
                or (scope == "team" and (everything_in_teams or unit_id in visible_units))
                or (scope == "own" and sees_personal)
                # People always see the rules they wrote.
                or created_by == self.context.user_id
            ):
                visible.add(rule_id)
        return visible

    async def compile_rule(self, source, rule_id=None, version=1, *, authorized=False):
        """``authorized`` when the caller already checked access to this rule (its author
        rewriting it needs no rule permission)."""
        if not authorized and not (
            await self.can_anywhere("rule.create") or await self.can_anywhere("rule.edit")
        ):
            raise KernelError(403, "Rule authoring access is required")
        concepts = list(
            await self.session.scalars(
                select(TenantConcept).where(
                    TenantConcept.organization_id == self.org_id,
                    TenantConcept.status == "approved",
                )
            )
        )
        payload = [
            {"label": c.label, "kind": c.kind, "bindings": c.bindings, "aliases": c.aliases}
            for c in concepts
        ]
        return compile_artifact(source, rule_id or uuid4(), version, payload)

    async def publish(
        self,
        name,
        source,
        rule_id=None,
        enabled=True,
        scope="company",
        unit_id=None,
        *,
        apply=True,
        examples=None,
        extractors=None,
    ):
        """``apply=False`` leaves a new rule unassigned, for callers that assign it themselves
        (presets are applied to the team they were chosen for). ``examples`` (else the rule's
        own) guide the field extractors written for it; ``extractors`` are reviewed ones to
        store instead."""
        await self.lock()
        rule = await self.session.get(Rule, rule_id) if rule_id else None
        if rule_id and (
            rule is None or rule.organization_id != self.org_id or rule.deleted_at is not None
        ):
            raise KernelError(404, "Rule not found")
        if rule is not None:
            # Its author may always rewrite it; others need Edit rules where it lives.
            await self.authorize_rule_edit(rule)
            if from_aegis(rule) and (source != rule.dsl_source or name != rule.name):
                raise KernelError(
                    409, "Rules from AEGIS can't be changed. Turn it off and write your own."
                )
        else:
            if scope not in {"company", "team", "own"}:
                raise KernelError(422, "Choose company, team, or own scope")
            if scope == "team":
                unit = await self.session.get(OrganizationalUnit, unit_id) if unit_id else None
                if unit is None or unit.organization_id != self.org_id:
                    raise KernelError(422, "Choose the team this rule belongs to")
                if unit.parent_id is None:
                    scope, unit_id = "company", None
            else:
                unit_id = None
            if scope == "company":
                await self.require_rule_admin()
            await self.authorize(
                "rule.create",
                await self.rule_resource(
                    scope=scope, unit_id=unit_id, owner_id=self.context.user_id
                ),
            )
        identity = rule.id if rule else uuid4()
        version = rule.version + 1 if rule else 1
        turtle = await self.compile_rule(source, identity, version, authorized=True)
        normalized = normalize(Graph().parse(data=turtle, format="turtle"))
        if rule is not None:
            previous = await self.session.scalar(
                select(RuleVersion).where(
                    RuleVersion.organization_id == self.org_id,
                    RuleVersion.rule_id == rule.id,
                    RuleVersion.version == rule.version,
                )
            )
            if previous and previous.normalized.get("platform"):
                normalized.update(platform=True, legacy_shape=previous.normalized["legacy_shape"])
        else:
            previous = None
        if extractors is not None:
            normalized.update(extractors=extractors, extractor_status={"status": "reviewed"})
        elif not normalized.get("platform"):
            normalized.update(
                await self._rule_extractors(
                    source,
                    examples if examples is not None else (rule.examples if rule else None),
                    previous.normalized.get("extractors") if previous else None,
                )
            )
        if enabled:
            await self.validate_constraint(
                ConstraintArtifact(str(identity), name, version, normalized, turtle)
            )
        created = rule is None
        if created:
            rule = Rule(
                id=identity,
                organization_id=self.org_id,
                name=name,
                created_by=self.context.user_id,
                scope=scope,
                unit_id=unit_id,
            )
            self.session.add(rule)
        rule.updated_by = self.context.user_id
        rule.name = name
        rule.dsl_source = source
        rule.shape_iri = f"urn:aegis:rule:{identity}:v{version}:0"
        rule.version = version
        rule.enabled = enabled
        await self.session.flush()
        self.session.add(
            RuleVersion(
                organization_id=self.org_id,
                rule_id=identity,
                version=version,
                dsl_source=source,
                turtle=turtle,
                normalized=normalized,
                selectors=selector_metadata(normalized),
                created_by=self.context.user_id,
            )
        )
        if created and apply and scope != "own":
            # A company rule applies to everyone and a team rule to its team, agents and coding
            # assistants alike. Narrow it afterwards under Where they apply. Personal rules are
            # added to an agent by their author.
            self.session.add(
                RuleAssignment(
                    organization_id=self.org_id,
                    rule_id=identity,
                    unit_id=unit_id if scope == "team" else (await self.root()).id,
                    assigned_by=self.context.user_id,
                    mandatory=True,
                )
            )
        await self.record("rule.publish", identity, {"version": version, "enabled": enabled})
        await self.session.refresh(rule)
        return rule

    async def _approved_concepts(self):
        concepts = await self.session.scalars(
            select(TenantConcept).where(
                TenantConcept.organization_id == self.org_id,
                TenantConcept.status == "approved",
            )
        )
        return [
            {"label": c.label, "kind": c.kind, "bindings": c.bindings, "aliases": c.aliases}
            for c in concepts
        ]

    async def stored_extractors(self, exclude_rule_id=None):
        """Field extractor additions stored with the current version of each rule."""
        rows = await self.session.scalars(
            select(RuleVersion.selectors)
            .join(
                Rule,
                (RuleVersion.rule_id == Rule.id)
                & (RuleVersion.organization_id == Rule.organization_id)
                & (RuleVersion.version == Rule.version),
            )
            .where(
                Rule.organization_id == self.org_id,
                Rule.deleted_at.is_(None),
                *([Rule.id != exclude_rule_id] if exclude_rule_id else []),
            )
        )
        return [(selectors or {}).get("extractors") for selectors in rows]

    async def _rule_extractors(self, source, examples, previous):
        """Field extractors a model writes for a rule, checked against every rule's tests.

        When none pass (or no model is configured) the previous version's are kept; calls
        whose fields can't be read are then held for a person rather than allowed.
        """
        from aegis.extractor_author import author_extractors, rule_fields
        from aegis.extractors import spec_for

        fields = rule_fields(source, await self._approved_concepts())
        if not fields:
            return {}
        others = await self.stored_extractors()
        authored = await author_extractors(
            dsl_source=source,
            examples=[dict(e) for e in examples or []],
            existing=spec_for(others),
            fields=fields,
        )
        out = {"extractor_status": {"status": authored.status, "failures": authored.failures[:10]}}
        if authored.additions or previous:
            out["extractors"] = authored.additions or previous
        return out

    async def propose_rule_extractors(self, rule_id, tool_name, tool_args, action_types):
        """Extractor additions that would read a held call's fields, for a person to review."""
        from aegis.extractor_author import learn_from_call, rule_fields
        from aegis.extractors import spec_for

        rule = await self.session.get(Rule, rule_id)
        if rule is None or rule.organization_id != self.org_id or rule.deleted_at is not None:
            raise KernelError(404, "Rule not found")
        await self.authorize_rule_edit(rule)
        authored = await learn_from_call(
            dsl_source=rule.dsl_source,
            examples=rule.examples,
            existing=spec_for(await self.stored_extractors()),
            fields=rule_fields(rule.dsl_source, await self._approved_concepts()),
            tool_name=tool_name,
            tool_args=tool_args,
            action_types=action_types,
        )
        return {
            "status": authored.status,
            "additions": authored.additions,
            "failures": authored.failures,
        }

    async def store_rule_extractors(self, rule_id, additions):
        """Publish a new version of a rule with reviewed extractor additions, once every
        rule's tests still pass with them. Its DSL is unchanged; published versions are
        immutable, so the change is a version of its own."""
        from aegis.extractors import ExtractorSpec, run_tests, spec_for

        rule = await self.session.get(Rule, rule_id)
        if rule is None or rule.organization_id != self.org_id or rule.deleted_at is not None:
            raise KernelError(404, "Rule not found")
        await self.authorize_rule_edit(rule)
        version = await self.session.scalar(
            select(RuleVersion).where(
                RuleVersion.organization_id == self.org_id,
                RuleVersion.rule_id == rule.id,
                RuleVersion.version == rule.version,
            )
        )
        if (version.normalized or {}).get("platform"):
            raise KernelError(409, "Rules from AEGIS use the built-in extractors.")
        try:
            extra = ExtractorSpec.model_validate(additions)
        except ValueError as exc:
            raise KernelError(422, f"Not a valid extractor spec: {exc}") from exc
        current = (version.normalized or {}).get("extractors")
        combined = ExtractorSpec.model_validate(current or {}).merged(extra)
        failures = run_tests(
            spec_for(await self.stored_extractors(exclude_rule_id=rule.id)).merged(combined)
        )
        if failures:
            raise KernelError(422, "Extractor tests fail: " + "; ".join(failures[:5]))
        stored = combined.model_dump(exclude_defaults=True)
        await self.publish(rule.name, rule.dsl_source, rule.id, rule.enabled, extractors=stored)
        return stored

    async def constraint_artifacts(self):
        rows = (
            await self.session.execute(
                select(Rule, RuleVersion)
                .join(
                    RuleVersion,
                    (RuleVersion.rule_id == Rule.id)
                    & (RuleVersion.organization_id == Rule.organization_id)
                    & (RuleVersion.version == Rule.version),
                )
                .where(Rule.organization_id == self.org_id, Rule.enabled.is_(True))
            )
        ).all()
        return [
            ConstraintArtifact(
                str(rule.id),
                rule.name,
                version.version,
                version.normalized
                or normalize(Graph().parse(data=version.turtle, format="turtle")),
                version.turtle,
            )
            for rule, version in rows
        ]

    async def validate_constraint(self, artifact):
        import asyncio
        from time import perf_counter

        # Z3 contexts are confined to a worker thread; HTTP workers stay responsive.
        artifacts = await self.constraint_artifacts()
        from aegis.kernel.constraints import builtin_artifacts

        platform_imported = bool(
            await self.session.scalar(
                select(RuleVersion.id)
                .where(
                    RuleVersion.organization_id == self.org_id,
                    RuleVersion.normalized["platform"].as_boolean().is_(True),
                )
                .limit(1)
            )
        )
        if not platform_imported:
            # Before migration/provisioning, never omit mandatory shipped constraints.
            artifacts += builtin_artifacts()
        started = perf_counter()
        try:
            return await asyncio.to_thread(check_registry, artifact, artifacts)
        finally:
            if hasattr(self, "metrics"):
                self.metrics.constraint_solver_duration.observe(perf_counter() - started)

    async def set_constraint_enabled(self, constraint_id, enabled):
        await self.lock()
        rule = await self.session.get(Rule, constraint_id)
        if rule is None or rule.organization_id != self.org_id or rule.deleted_at is not None:
            raise KernelError(404, "Constraint not found")
        await self.authorize_rule_edit(rule)
        if enabled and not rule.enabled:
            version = await self.session.scalar(
                select(RuleVersion).where(
                    RuleVersion.organization_id == self.org_id,
                    RuleVersion.rule_id == rule.id,
                    RuleVersion.version == rule.version,
                )
            )
            await self.validate_constraint(
                ConstraintArtifact(
                    str(rule.id),
                    rule.name,
                    rule.version,
                    version.normalized
                    or normalize(Graph().parse(data=version.turtle, format="turtle")),
                    version.turtle,
                )
            )
        rule.enabled = enabled
        await self.record("constraint.activation", rule.id, {"enabled": enabled})
        await self.session.refresh(rule)
        return rule

    async def registry_preflight(self):
        import asyncio

        from aegis.kernel.constraints import ConstraintVerificationError

        await self.admin()
        artifacts = await self.constraint_artifacts()

        def inspect():
            diagnostics = []
            checked = []
            for artifact in artifacts:
                try:
                    check_registry(artifact, [])
                except ConstraintVerificationError as exc:
                    diagnostics.append({**exc.diagnostic, "proposed": artifact.reference()})
                    continue
                try:
                    check_registry(artifact, checked)
                except ConstraintVerificationError as exc:
                    diagnostics.append({**exc.diagnostic, "proposed": artifact.reference()})
                checked.append(artifact)
            return {
                "ok": not diagnostics,
                "constraint_count": len(artifacts),
                "diagnostics": diagnostics,
            }

        return await asyncio.to_thread(inspect)

    async def activate_registry(self):
        await self.lock()
        report = await self.registry_preflight()
        if not report["ok"]:
            from aegis.kernel.constraints import ConstraintVerificationError

            raise ConstraintVerificationError(
                "preflight_blocked", "Resolve preflight diagnostics before cutover", report=report
            )
        state = await self.session.get(GovernanceState, self.org_id)
        state.registry_enforced = True
        await self.record("constraint_registry.activate", details=report)
        return report

    async def publish_pack(self, name, constraint_ids, pack_id=None):
        await self.lock()
        await self.admin()
        ids = list(dict.fromkeys(constraint_ids))
        for constraint_id in ids:
            constraint = await self.session.get(Rule, constraint_id)
            if (
                constraint is None
                or constraint.organization_id != self.org_id
                or not constraint.enabled
            ):
                raise KernelError(
                    422, "Packs may contain only active constraints in this organization"
                )
        # Membership must not bypass verification of legacy active constraints.
        report = await self.registry_preflight()
        if not report["ok"]:
            from aegis.kernel.constraints import ConstraintVerificationError

            raise ConstraintVerificationError(
                "preflight_blocked",
                "Pack publication requires a compatible registry",
                report=report,
            )
        pack = await self.session.get(ConstraintPack, pack_id) if pack_id else None
        if pack_id and (pack is None or pack.organization_id != self.org_id):
            raise KernelError(404, "Constraint pack not found")
        if pack is None:
            pack = ConstraintPack(id=uuid4(), organization_id=self.org_id, name=name, version=1)
            self.session.add(pack)
        else:
            pack.name = name
            pack.version += 1
        await self.session.flush()
        self.session.add(
            ConstraintPackVersion(
                organization_id=self.org_id,
                pack_id=pack.id,
                version=pack.version,
                constraint_ids=[str(i) for i in ids],
            )
        )
        await self.record(
            "constraint_pack.publish",
            pack.id,
            {"version": pack.version, "constraint_ids": [str(i) for i in ids]},
        )
        return pack

    async def update_rule_details(self, rule_id, **details):
        """Change a rule's plain-language description, group, or examples; the enforced rule
        and its version stay as they are."""
        from aegis.api.rules_service import apply_rule_metadata

        await self.lock()
        rule = await self.session.get(Rule, rule_id)
        if rule is None or rule.organization_id != self.org_id or rule.deleted_at is not None:
            raise KernelError(404, "Rule not found")
        await self.authorize_rule_edit(rule)
        if from_aegis(rule):
            raise KernelError(409, "Rules from AEGIS can't be changed")
        apply_rule_metadata(
            rule,
            description=details.get("description", rule.description),
            category=details.get("category", rule.category),
            examples=details.get("examples", rule.examples),
        )
        rule.updated_by = self.context.user_id
        await self.record("rule.describe", rule.id, {"fields": sorted(details)})
        await self.session.refresh(rule)
        return rule

    async def delete_rule(self, rule_id):
        """Retire a rule: it stops applying everywhere. Versions stay for audit history."""
        await self.lock()
        rule = await self.session.get(Rule, rule_id)
        if rule is None or rule.organization_id != self.org_id or rule.deleted_at is not None:
            raise KernelError(404, "Rule not found")
        await self.authorize_rule("rule.delete", rule)
        if (rule.name or "").startswith(PLATFORM_PREFIX):
            raise KernelError(409, "Built-in platform rules can be turned off but not deleted")
        await self.session.execute(
            delete(RuleAssignment).where(
                RuleAssignment.organization_id == self.org_id, RuleAssignment.rule_id == rule.id
            )
        )
        rule.enabled = False
        rule.deleted_at = datetime.now(UTC)
        # Free the name for reuse; names are unique per organization.
        rule.name = f"{rule.name} (deleted {str(rule.id)[:8]})"
        await self.record("rule.delete", rule.id)
        return rule

    async def create_unit(self, name, parent_id):
        await self.lock()
        await self.require("unit.manage")
        parent = await self.session.get(OrganizationalUnit, parent_id)
        if parent is None or parent.organization_id != self.org_id:
            raise KernelError(404, "Parent unit not found")
        unit = OrganizationalUnit(
            id=uuid4(), organization_id=self.org_id, name=name, parent_id=parent_id
        )
        self.session.add(unit)
        await self.session.flush()
        paths = await self.session.scalars(
            select(UnitClosure).where(
                UnitClosure.organization_id == self.org_id, UnitClosure.descendant_id == parent_id
            )
        )
        for path in paths:
            self.session.add(
                UnitClosure(
                    organization_id=self.org_id,
                    ancestor_id=path.ancestor_id,
                    descendant_id=unit.id,
                    depth=path.depth + 1,
                )
            )
        self.session.add(
            UnitClosure(
                organization_id=self.org_id, ancestor_id=unit.id, descendant_id=unit.id, depth=0
            )
        )
        await self.record("unit.create", unit.id, {"parent_id": str(parent_id)})
        return unit

    async def rebuild_closure(self):
        units = list(
            await self.session.scalars(
                select(OrganizationalUnit).where(OrganizationalUnit.organization_id == self.org_id)
            )
        )
        parents = {u.id: u.parent_id for u in units}
        paths = []
        for unit in units:
            cursor = unit.id
            visited = set()
            depth = 0
            while cursor is not None:
                if cursor in visited or cursor not in parents:
                    raise KernelError(409, "Invalid or cyclic organizational hierarchy")
                visited.add(cursor)
                paths.append(
                    UnitClosure(
                        organization_id=self.org_id,
                        ancestor_id=cursor,
                        descendant_id=unit.id,
                        depth=depth,
                    )
                )
                cursor = parents[cursor]
                depth += 1
        await self.session.execute(
            delete(UnitClosure).where(UnitClosure.organization_id == self.org_id)
        )
        self.session.add_all(paths)
        await self.session.flush()

    async def resolve_policies(self, agent):
        cache_key = (self.org_id, agent.unit_id, agent.id, self.context.revision)
        if cache_key in self._policy_cache:
            self._policy_cache.move_to_end(cache_key)
            return deepcopy(self._policy_cache[cache_key])
        ancestors = await self.ancestors(agent.unit_id)
        is_subscription = getattr(agent, "kind", "custom") == "subscription"
        state = await self.session.get(GovernanceState, self.org_id)
        registry_enforced = bool(state and state.registry_enforced)
        query = (
            select(RuleAssignment, Rule, RuleVersion)
            .join(
                Rule,
                (Rule.id == RuleAssignment.rule_id)
                & (Rule.organization_id == RuleAssignment.organization_id),
            )
            .join(
                RuleVersion,
                (RuleVersion.rule_id == Rule.id)
                & (RuleVersion.organization_id == Rule.organization_id)
                & (RuleVersion.version == Rule.version),
            )
            .where(
                Rule.organization_id == self.org_id,
                Rule.enabled.is_(True),
                (RuleAssignment.unit_id.in_(ancestors))
                | (RuleAssignment.agent_id == agent.id)
                # Person-level rules govern only that person's subscriptions.
                | ((RuleAssignment.user_id == agent.owner_id) if is_subscription else false()),
                RuleAssignment.applies_to.in_(
                    ("all", "subscriptions" if is_subscription else "agents")
                ),
            )
            .options(
                load_only(RuleVersion.rule_id, RuleVersion.version, RuleVersion.selectors),
                load_only(Rule.id, Rule.name, Rule.version),
            )
        )
        policies = []
        if not registry_enforced:
            # Before cutover these are enforced by the original baseline loader.
            query = query.where(RuleVersion.normalized["platform"].as_boolean().is_not(True))
        for assignment, rule, version in (await self.session.execute(query)).all():
            policies.append(
                {
                    "assignment_id": str(assignment.id),
                    "rule_id": str(rule.id),
                    "name": rule.name,
                    "version": version.version,
                    "unit_id": str(assignment.unit_id) if assignment.unit_id else None,
                    "agent_id": str(assignment.agent_id) if assignment.agent_id else None,
                    "user_id": str(assignment.user_id) if assignment.user_id else None,
                    "applies_to": assignment.applies_to,
                    "mandatory": assignment.mandatory,
                    "inherited": assignment.agent_id is None,
                    "normalized": version.selectors,
                }
            )
        packs = (
            await self.session.execute(
                select(ConstraintPackAssignment, ConstraintPack, ConstraintPackVersion)
                .join(
                    ConstraintPack,
                    (ConstraintPack.id == ConstraintPackAssignment.pack_id)
                    & (ConstraintPack.organization_id == ConstraintPackAssignment.organization_id),
                )
                .join(
                    ConstraintPackVersion,
                    (ConstraintPackVersion.pack_id == ConstraintPack.id)
                    & (ConstraintPackVersion.organization_id == ConstraintPack.organization_id)
                    & (ConstraintPackVersion.version == ConstraintPack.version),
                )
                .where(
                    ConstraintPack.organization_id == self.org_id,
                    (ConstraintPackAssignment.unit_id.in_(ancestors))
                    | (ConstraintPackAssignment.agent_id == agent.id),
                )
            )
        ).all()
        for assignment, pack, pack_version in packs:
            rows = (
                await self.session.execute(
                    select(Rule, RuleVersion)
                    .join(
                        RuleVersion,
                        (RuleVersion.rule_id == Rule.id)
                        & (RuleVersion.organization_id == Rule.organization_id)
                        & (RuleVersion.version == Rule.version),
                    )
                    .where(
                        Rule.organization_id == self.org_id,
                        Rule.enabled.is_(True),
                        Rule.id.in_(pack_version.constraint_ids),
                        RuleVersion.normalized["platform"].as_boolean().is_not(True)
                        if not registry_enforced
                        else True,
                    )
                    .options(
                        load_only(RuleVersion.rule_id, RuleVersion.version, RuleVersion.selectors),
                        load_only(Rule.id, Rule.name, Rule.version),
                    )
                )
            ).all()
            for rule, version in rows:
                policies.append(
                    {
                        "assignment_id": str(assignment.id),
                        "rule_id": str(rule.id),
                        "name": rule.name,
                        "version": version.version,
                        "pack_id": str(pack.id),
                        "pack_version": pack.version,
                        "unit_id": str(assignment.unit_id) if assignment.unit_id else None,
                        "agent_id": str(assignment.agent_id) if assignment.agent_id else None,
                        "mandatory": assignment.mandatory,
                        "inherited": assignment.unit_id is not None,
                        "normalized": version.selectors,
                    }
                )
        result = ("", policies)
        self._policy_cache[cache_key] = deepcopy(result)
        if len(self._policy_cache) > 256:
            self._policy_cache.popitem(last=False)
        return result

    async def build_engine(self, agent, turtle, policies, provenance_unit_id=None):
        base = await self.engine_provider.get_engine(self.org_id, revision=self.context.revision)
        validator = ScopedValidator(
            base.storage_backend,
            self.org_id,
            counters=PostgresRuleCounters(self.session, self.org_id),
        )
        state = await self.session.get(GovernanceState, self.org_id)
        validator.registry_enforced = bool(state and state.registry_enforced)
        validator.metrics = getattr(self, "metrics", None)
        await validator.load()
        manifest = list({(p["rule_id"], p["version"]): p for p in policies}.values())

        async def load_selected(selected):
            if not selected:
                return []
            identities = [(p["rule_id"], p["version"]) for p in selected]
            artifacts = list(
                await self.session.scalars(
                    select(RuleVersion.turtle).where(
                        RuleVersion.organization_id == self.org_id,
                        tuple_(RuleVersion.rule_id, RuleVersion.version).in_(identities),
                    )
                )
            )
            if len(artifacts) != len(set(identities)):
                raise KernelError(503, "An immutable constraint version is unavailable")
            return artifacts

        validator.configure_registry(manifest, load_selected)
        # Legacy snapshots retain their original graph in addition to immutable manifests.
        if turtle:
            validator.replace_runtime_shapes(turtle)
            validator.legacy_snapshot_graph = Graph().parse(data=turtle, format="turtle")
        provenance = {
            "unit_id": str(provenance_unit_id or agent.unit_id),
            "owner_id": str(agent.owner_id),
            "revision": self.context.revision,
            "policies": [{k: v for k, v in p.items() if k != "normalized"} for p in policies],
        }
        return PolicyEngine(
            storage_backend=base.storage_backend,
            tenant_id=self.org_id,
            classifier=base.classifier,
            validator=validator,
            audit=base.audit,
            audit_sink=ProvenanceSink(base.audit_sink, provenance),
            # One result screener per organization, built with all of its settings: a
            # per-agent copy missing the TypeSafe key made every Jev result check fail.
            output_classifier=base._output_classifier,
            classifier_provider=base._output_classifier_provider,
            output_classifier_model=base._output_classifier_model,
            output_classifier_api_key=base._output_classifier_api_key,
            output_semantic_classifier=base._output_semantic_classifier,
            typesafe_api_key=base._typesafe_api_key,
            typesafe_model=base._typesafe_model,
            output_classifier_source=base,
            concept_failure_mode=await concept_failure_mode(self.session, self.org_id, agent),
        )

    async def evaluate(self, agent_id, action):
        if self.context.agent_id is None:
            raise KernelError(403, "An agent machine identity is required for evaluation")
        agent = await self.agent(agent_id, "agent.evaluate")
        turtle, policies = await self.resolve_policies(agent)
        # Identity fields in tool payloads are descriptive, never authoritative.
        identity = {"agent_name": agent.name}
        if agent.kind == "subscription":
            # A coding-assistant subscription is one person's: its key authenticates them,
            # so rules that need a signed-in user see its owner, never a claimed user_id.
            identity["user_id"] = str(agent.owner_id)
        action = action.model_copy(update=identity)
        engine = await self.build_engine(agent, turtle, policies)
        engine.audit_sink.request_context = {
            "prompt": getattr(action, "prompt", None),
            # Who confirmed this call in the conversation, when a rule asked them to.
            "confirmation": getattr(action, "confirmation", None),
        }
        decision = await engine.evaluate(action, audit_agent_id=agent.id)
        snapshot_policies = list(policies)
        state = await self.session.get(GovernanceState, self.org_id)
        if state and not state.registry_enforced:
            # The legacy baseline is still active, even when imported copies are
            # disabled for remediation. Preserve it across a later cutover too.
            baselines = (
                await self.session.execute(
                    select(Rule.id, Rule.name, RuleVersion.version, RuleVersion.selectors)
                    .join(
                        RuleVersion,
                        (RuleVersion.rule_id == Rule.id)
                        & (RuleVersion.organization_id == Rule.organization_id)
                        & (RuleVersion.version == Rule.version),
                    )
                    .where(
                        Rule.organization_id == self.org_id,
                        RuleVersion.normalized["platform"].as_boolean().is_(True),
                    )
                )
            ).all()
            snapshot_policies.extend(
                {
                    "rule_id": str(identity),
                    "name": name,
                    "version": version,
                    "normalized": selectors,
                    "mandatory": True,
                    "inherited": True,
                    "unit_id": str(agent.unit_id),
                    "agent_id": None,
                    "assignment_id": "legacy-baseline",
                }
                for identity, name, version, selectors in baselines
            )
        self.session.add(
            EvaluationSnapshot(
                organization_id=self.org_id,
                audit_id=decision.action_id,
                agent_id=agent.id,
                unit_id=agent.unit_id,
                revision=self.context.revision,
                turtle=turtle,
                policies=snapshot_policies,
                decision=decision.model_dump(mode="json"),
                expires_at=datetime.now(UTC) + timedelta(hours=24),
            )
        )
        await self.session.flush()
        return decision

    async def evaluate_result(self, agent_id, evaluation_id, result, metadata):
        if self.context.agent_id is None:
            raise KernelError(403, "An agent machine identity is required for evaluation")
        agent = await self.agent(agent_id, "agent.evaluate")
        snapshot = await self.session.scalar(
            select(EvaluationSnapshot).where(
                EvaluationSnapshot.organization_id == self.org_id,
                EvaluationSnapshot.audit_id == evaluation_id,
                EvaluationSnapshot.agent_id == agent.id,
                EvaluationSnapshot.expires_at > datetime.now(UTC),
            )
        )
        if snapshot is None:
            raise KernelError(404, "Unknown or expired evaluation for this agent")
        current, policies = await self.resolve_policies(agent)
        graph = Graph()
        if snapshot.turtle:
            graph.parse(data=snapshot.turtle, format="turtle")
        if current:
            graph += Graph().parse(data=current, format="turtle")
        engine = await self.build_engine(
            agent,
            graph.serialize(format="turtle") if len(graph) else "",
            snapshot.policies + policies,
            provenance_unit_id=snapshot.unit_id,
        )
        original = GovernanceDecision.model_validate(snapshot.decision)
        return await engine.evaluate_result(
            original.action.context,
            result,
            original,
            result_metadata=metadata,
            audit_agent_id=agent.id,
        )


async def concept_failure_mode(session, org_id, agent):
    """What a described concept counts as when Jev cannot judge it in time.

    A subscription follows its organization's failure mode, the same one its plugin
    applies when Aegis itself is unreachable (open unless an admin chose closed).
    Other agents fail closed, like the rest of evaluation.
    """
    if getattr(agent, "kind", "custom") != "subscription":
        return "closed"
    org = await session.get(Organization, org_id)
    mode = ((org.settings if org else None) or {}).get("subscription_failure_mode", "open")
    return "closed" if mode == "closed" else "open"


async def provision_organization(session, org_id, user_id):
    """Provision the first owner at signup, in the signup transaction."""
    root = OrganizationalUnit(id=uuid4(), organization_id=org_id, name="Organization")
    session.add(root)
    await session.flush()
    await provision_platform_constraints(session, org_id, root.id)

    session.add_all(
        [
            Membership(organization_id=org_id, user_id=user_id, active=True),
            GovernanceState(organization_id=org_id, revision=1),
            UnitClosure(
                organization_id=org_id, ancestor_id=root.id, descendant_id=root.id, depth=0
            ),
        ]
    )
    await session.flush()
    session.add(
        RoleAssignment(
            organization_id=org_id,
            user_id=user_id,
            role="admin",
            unit_id=root.id,
            descendants=True,
        )
    )
    await session.flush()


async def provision_platform_constraints(session, org_id, root_id):
    from uuid import NAMESPACE_URL, uuid5

    from aegis.kernel.constraints import builtin_artifacts, semantic_fingerprint

    seen, identities = set(), []
    for artifact in builtin_artifacts():
        fingerprint = semantic_fingerprint(artifact.ir)
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        identity = uuid5(NAMESPACE_URL, f"aegis:{org_id}:{artifact.id}")
        identities.append(str(identity))
        source = f"# Imported platform constraint: {artifact.id}"
        session.add(
            Rule(
                id=identity,
                organization_id=org_id,
                name=f"Platform: {artifact.name}",
                dsl_source=source,
                shape_iri=artifact.id,
                enabled=True,
                version=1,
            )
        )
        await session.flush()
        session.add(
            RuleVersion(
                organization_id=org_id,
                rule_id=identity,
                version=1,
                dsl_source=source,
                turtle=artifact.turtle,
                normalized={**artifact.ir, "platform": True, "legacy_shape": artifact.id},
                selectors=selector_metadata(artifact.ir),
            )
        )
        session.add(
            RuleAssignment(
                organization_id=org_id, rule_id=identity, unit_id=root_id, mandatory=True
            )
        )
    pack = ConstraintPack(
        id=uuid5(NAMESPACE_URL, f"aegis:{org_id}:platform-pack"),
        organization_id=org_id,
        name="Platform baseline",
        version=1,
    )
    session.add(pack)
    await session.flush()
    session.add(
        ConstraintPackVersion(
            organization_id=org_id, pack_id=pack.id, version=1, constraint_ids=identities
        )
    )
