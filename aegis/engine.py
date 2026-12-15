"""Policy engine -- orchestrates the classify -> validate -> audit pipeline.

The engine depends on ``ClassifierProtocol`` and ``ValidatorProtocol``
(structural typing), so the concrete LLM classifier and SHACL validator can
be replaced without touching this module.
"""

from __future__ import annotations

import asyncio
import logging
import re
from time import perf_counter
from typing import Literal
from uuid import UUID

from aegis.audit import (
    AuditFanoutSink,
    AuditTrail,
    NoopAuditFanoutSink,
    build_audit_event_envelope,
)
from aegis.classifiers import create_action_classifier
from aegis.classifiers import signals as classifier_signals
from aegis.concepts import ConceptJudgement, FailureMode, call_text, unavailable
from aegis.observability import get_tracer
from aegis.output_classifier import create_output_classifier
from aegis.protocols import ClassifierProtocol
from aegis.result_screening import ResultClassifier
from aegis.rules import RuleManager
from aegis.storage.protocol import StorageBackend
from aegis.tool_code_inference import observed_types
from aegis.types import (
    ActionContext,
    ClassifiedAction,
    DecisionVerdict,
    EvaluationPhase,
    GovernanceDecision,
    ResultClassification,
    ToolResultContext,
)
from aegis.validator import SHACLValidator

logger = logging.getLogger(__name__)

SSN_PATTERN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")

CREDENTIAL_LIKE_IDENTIFIER_CATEGORIES = {
    "ssn",
    "social_security_number",
    "national_id",
    "national_identifier",
    "government_id",
    "passport",
    "passport_number",
    "driver_license",
    "drivers_license",
    "driver_license_number",
    "license_number",
    "taxpayer_id",
    "tax_id",
    "tin",
    "ein",
    "sin",
    "nid",
}


class PolicyEngine:
    """Orchestrates classification, validation, and audit logging."""

    def __init__(
        self,
        ontology_dir: str | None = None,
        policies_dir: str | None = None,
        classifier_provider: Literal["auto", "openai", "anthropic", "gemini", "pattern"] = "auto",
        classifier_model: str | None = None,
        classifier_api_key: str | None = None,
        output_classifier_model: str = "gpt-4.1-nano",
        output_classifier_api_key: str | None = None,
        output_semantic_classifier: str = "auto",
        typesafe_api_key: str | None = None,
        typesafe_model: str = "jev-latest",
        classifier: ClassifierProtocol | None = None,
        validator: SHACLValidator | None = None,
        audit: AuditTrail | None = None,
        output_classifier: ResultClassifier | None = None,
        output_classifier_source: PolicyEngine | None = None,
        storage_backend: StorageBackend | None = None,
        tenant_id: UUID | None = None,
        audit_sink: AuditFanoutSink | None = None,
        concept_judge=None,
        concept_failure_mode: FailureMode = "closed",
    ):
        if validator is not None:
            storage_backend = storage_backend or getattr(validator, "storage_backend", None)
            tenant_id = tenant_id or getattr(validator, "tenant_id", None)
        if audit is not None:
            storage_backend = storage_backend or audit.storage_backend
            tenant_id = tenant_id or audit.tenant_id
        if storage_backend is None or tenant_id is None:
            raise ValueError("storage_backend and tenant_id are required")

        self.storage_backend = storage_backend
        self.tenant_id = tenant_id
        self.classifier = classifier or create_action_classifier(
            classifier_provider,
            classifier_model=classifier_model,
            api_key=classifier_api_key,
        )
        self.validator = validator or SHACLValidator(storage_backend, tenant_id)
        runtime_validator = self.validator if isinstance(self.validator, SHACLValidator) else None
        self.rules = RuleManager(runtime_validator)
        self.audit = audit if audit is not None else AuditTrail(storage_backend, tenant_id)
        self.audit_sink = audit_sink or NoopAuditFanoutSink()
        self._output_classifier = output_classifier
        self._output_classifier_model = output_classifier_model
        self._output_classifier_provider = classifier_provider
        self._output_classifier_api_key = output_classifier_api_key or classifier_api_key
        self._output_semantic_classifier = output_semantic_classifier
        self._typesafe_api_key = typesafe_api_key
        self._typesafe_model = typesafe_model
        # The organization's engine, whose result screener (and its HTTP client) a
        # per-agent engine shares instead of building its own for every call.
        self._output_classifier_source = output_classifier_source
        # Asks Jev about described concepts when the action classifier is not Jev.
        self._concept_judge = concept_judge
        # What an unanswered described concept counts as; see aegis/concepts.py.
        self.concept_failure_mode: FailureMode = concept_failure_mode

    @property
    def concept_judge(self):
        """The organization's judge for described concepts, built once from its TypeSafe key."""
        if self._concept_judge is None and self._output_classifier_source is not None:
            self._concept_judge = self._output_classifier_source.concept_judge
        if self._concept_judge is None and self._typesafe_api_key:
            from aegis.classifiers.jev_classifier import JevConceptJudge

            self._concept_judge = JevConceptJudge(
                self._typesafe_api_key, model=self._typesafe_model
            )
        return self._concept_judge

    @property
    def output_classifier(self) -> ResultClassifier:
        """Lazy-init: avoids requiring an API key until output eval is used."""
        if self._output_classifier is None and self._output_classifier_source is not None:
            self._output_classifier = self._output_classifier_source.output_classifier
        if self._output_classifier is None:
            self._output_classifier = create_output_classifier(
                provider=self._output_classifier_provider,
                model=self._output_classifier_model,
                api_key=self._output_classifier_api_key,
                semantic=self._output_semantic_classifier,
                typesafe_api_key=self._typesafe_api_key,
                typesafe_model=self._typesafe_model,
            )
        return self._output_classifier

    async def evaluate(
        self,
        ctx: ActionContext,
        *,
        audit_agent_id: UUID | None = None,
    ) -> GovernanceDecision:
        """Run the full governance pipeline for a single action.

        On LLM or validation failures the engine fails closed (deny).
        """
        tracer = get_tracer()
        tenant = str(self.tenant_id)
        start = perf_counter()
        classifier_signals.reset()
        with tracer.start_as_current_span("aegis.engine.evaluate") as ev_span:
            ev_span.set_attribute("tenant_id", tenant)
            ev_span.set_attribute("aegis.tool_name", ctx.tool_name)
            ev_span.set_attribute("aegis.agent_name", ctx.agent_name)

            classify_ms: float | None = None
            try:
                with tracer.start_as_current_span("aegis.engine.classify") as cspan:
                    cspan.set_attribute("tenant_id", tenant)
                    cspan.set_attribute("aegis.tool_name", ctx.tool_name)
                    classify_start = perf_counter()
                    described = self._described_concepts()
                    classified, concepts = await self._classify(ctx, described)
                    classified = _with_observed_types(classified, self._extractor_spec())
                    classify_ms = _elapsed_ms(classify_start)
                    self._record_classifier_cache_telemetry(cspan)
            except Exception as exc:
                logger.exception("Classification failed -- fail-closed")
                ev_span.set_attribute("aegis.error", "classification")
                decision = self._fail_closed(
                    ctx,
                    reason="Classification unavailable -- fail-closed",
                    cause=failure_cause(exc),
                    classify_ms=_elapsed_ms(start),
                    total_ms=_elapsed_ms(start),
                )
                self._annotate_decision_span(ev_span, decision)
                return await self._record_input_decision(
                    decision,
                    tenant=tenant,
                    audit_agent_id=audit_agent_id,
                    classifier_signals=classifier_signals.current(),
                )

            validate_ms: float | None = None
            validate_start = perf_counter()
            try:
                with tracer.start_as_current_span("aegis.engine.validate") as vspan:
                    vspan.set_attribute("tenant_id", tenant)
                    vspan.set_attribute(
                        "aegis.action_types",
                        ",".join(classified.action_types),
                    )
                    decision, selection = await self._validate_action(classified, concepts)
                    validate_ms = _elapsed_ms(validate_start)
                    if decision.violated_shapes:
                        vspan.set_attribute(
                            "aegis.violated_shapes",
                            ",".join(str(s) for s in decision.violated_shapes[:32]),
                        )
            except Exception as exc:
                logger.exception("SHACL validation failed -- fail-closed")
                ev_span.set_attribute("aegis.error", "validation")
                decision = self._fail_closed(
                    ctx,
                    reason="SHACL validation error -- fail-closed",
                    cause=failure_cause(exc),
                    classified=classified,
                    classify_ms=classify_ms,
                    validate_ms=_elapsed_ms(validate_start),
                    total_ms=_elapsed_ms(start),
                )
                self._annotate_decision_span(ev_span, decision)
                return await self._record_input_decision(
                    decision,
                    tenant=tenant,
                    audit_agent_id=audit_agent_id,
                )

            decision.classify_ms = classify_ms
            decision.validate_ms = validate_ms
            decision.total_ms = _elapsed_ms(start)
            self._annotate_decision_span(ev_span, decision)

            return await self._record_input_decision(
                decision,
                tenant=tenant,
                audit_agent_id=audit_agent_id,
                constraint_selection=selection,
                classifier_signals=classifier_signals.current(),
                concepts=self._concept_audit(concepts, described),
            )

    async def evaluate_result(
        self,
        ctx: ActionContext,
        result: str,
        input_decision: GovernanceDecision,
        result_metadata: dict | None = None,
        audit_agent_id: UUID | None = None,
    ) -> GovernanceDecision:
        """Post-execution evaluation of tool result.

        Only runs if the input evaluation returned ALLOW.  Records the output
        evaluation in the audit trail as a linked event (shared action ID).
        If the output violates policy the result should be redacted / blocked.
        """
        if input_decision.decision != DecisionVerdict.ALLOW:
            return input_decision

        tracer = get_tracer()
        tenant = str(self.tenant_id)
        start = perf_counter()
        result_ctx = ToolResultContext(
            action_context=ctx,
            result=result,
            result_metadata=result_metadata or {},
        )

        with tracer.start_as_current_span("aegis.engine.evaluate_result") as ev_span:
            ev_span.set_attribute("tenant_id", tenant)
            ev_span.set_attribute("aegis.tool_name", ctx.tool_name)
            ev_span.set_attribute("aegis.agent_name", ctx.agent_name)
            ev_span.set_attribute("aegis.input_audit_id", input_decision.action_id or "")

            classify_ms: float | None = None
            try:
                with tracer.start_as_current_span("aegis.engine.classify_output") as cspan:
                    cspan.set_attribute("tenant_id", tenant)
                    classify_start = perf_counter()
                    classification = await self.output_classifier.classify_result(result_ctx)
                    _promote_credential_like_identifiers(classification, result)
                    classify_ms = _elapsed_ms(classify_start)
            except Exception as exc:
                logger.exception("Output classification failed -- fail-closed")
                ev_span.set_attribute("aegis.error", "output_classification")
                decision = self._fail_closed_output(
                    input_decision,
                    reason="Output classification unavailable -- fail-closed",
                    result_classification=ResultClassification(
                        risk_assessment="The tool's result could not be checked, so it was "
                        "blocked.",
                        reasoning=f"Cause: {failure_cause(exc)}",
                    ),
                    classify_ms=_elapsed_ms(start),
                    total_ms=_elapsed_ms(start),
                )
                self._annotate_decision_span(ev_span, decision)
                return await self._record_output_decision(
                    decision,
                    tenant=tenant,
                    audit_agent_id=audit_agent_id,
                    input_action_id=input_decision.action_id or "",
                    result_content=result,
                )

            validate_ms: float | None = None
            validate_start = perf_counter()
            try:
                with tracer.start_as_current_span("aegis.engine.validate_output") as vspan:
                    vspan.set_attribute("tenant_id", tenant)
                    vspan.set_attribute(
                        "aegis.action_types",
                        ",".join(input_decision.action.action_types),
                    )
                    decision, selection = await self._validate_result(
                        input_decision.action,
                        classification,
                        result_ctx.result_metadata,
                    )
                    validate_ms = _elapsed_ms(validate_start)
                    if decision.violated_shapes:
                        vspan.set_attribute(
                            "aegis.violated_shapes",
                            ",".join(str(s) for s in decision.violated_shapes[:32]),
                        )
            except Exception as exc:
                logger.exception("Output SHACL validation failed -- fail-closed")
                ev_span.set_attribute("aegis.error", "output_validation")
                decision = self._fail_closed_output(
                    input_decision,
                    reason="Output SHACL validation error -- fail-closed",
                    result_classification=classification.model_copy(
                        update={"reasoning": f"Cause: {failure_cause(exc)}"}
                    ),
                    classify_ms=classify_ms,
                    validate_ms=_elapsed_ms(validate_start),
                    total_ms=_elapsed_ms(start),
                )
                self._annotate_decision_span(ev_span, decision)
                return await self._record_output_decision(
                    decision,
                    tenant=tenant,
                    audit_agent_id=audit_agent_id,
                    input_action_id=input_decision.action_id or "",
                    result_content=result,
                )

            decision.action_id = input_decision.action_id
            decision.evaluation_phase = EvaluationPhase.OUTPUT
            decision.result_classification = classification
            decision.classify_ms = classify_ms
            decision.validate_ms = validate_ms
            decision.total_ms = _elapsed_ms(start)
            self._annotate_decision_span(ev_span, decision)

            return await self._record_output_decision(
                decision,
                tenant=tenant,
                audit_agent_id=audit_agent_id,
                input_action_id=input_decision.action_id or "",
                result_content=result,
                constraint_selection=selection,
            )

    async def query_audit(self, sparql: str) -> list[dict[str, str]]:
        """Run a SPARQL query against the audit trail."""
        return await self.audit.query(sparql)

    async def get_violations(self) -> list[dict[str, str]]:
        """Convenience: return all denied / escalated actions."""
        return await self.audit.query(
            """
            PREFIX aegis: <http://aegis.dev/ontology#>
            SELECT ?action ?agent ?tool ?decision ?violation
            WHERE {
                ?action aegis:performedBy ?agent ;
                        aegis:toolName ?tool ;
                        aegis:hasDecision ?decision ;
                        aegis:violatesPolicy ?violation .
                FILTER (?decision IN (aegis:Deny, aegis:Escalate))
            }
            ORDER BY DESC(?action)
            """
        )

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _described_concepts(self) -> dict:
        collect = getattr(self.validator, "described_concepts", None)
        return collect() if collect else {}

    def _extractor_spec(self):
        collect = getattr(self.validator, "extractor_spec", None)
        return collect() if collect else None

    async def _classify(self, ctx: ActionContext, described: dict):
        """Classify the call and judge the described concepts its rules use, together.

        A Jev classifier asks both in one request. Any other classifier runs next to the
        organization's concept judge. Concepts nobody can answer follow
        ``concept_failure_mode``: closed counts them as matched, open as not matched.
        """
        if not described:
            return await self.classifier.classify(ctx), {}
        concepts = [concept for concept, _ in described.values()]
        mode = self.concept_failure_mode
        with_concepts = getattr(self.classifier, "classify_with_concepts", None)
        if with_concepts is not None:
            return await with_concepts(ctx, concepts, mode)
        judge = self.concept_judge
        if judge is None:
            classifier_signals.record(concept_error="No TypeSafe key for described concepts")
            classified = await self.classifier.classify(ctx)
            return classified, unavailable(concepts, call_text(ctx.tool_args), mode)
        return await asyncio.gather(
            self.classifier.classify(ctx), judge.judge(ctx, concepts, mode)
        )

    def _concept_audit(self, concepts: dict[str, ConceptJudgement], described: dict) -> list[dict]:
        """Why a concept rule matched: each concept's probability, threshold and source."""
        rules = {identity: names for identity, (_, names) in described.items()}
        return [
            {
                **judgement.public(),
                "failure_mode": self.concept_failure_mode
                if judgement.source == "unavailable"
                else None,
                "rules": rules.get(identity, []),
            }
            for identity, judgement in concepts.items()
        ]

    async def _validate_action(
        self, classified, concepts: dict[str, ConceptJudgement] | None = None
    ) -> tuple[GovernanceDecision, dict]:
        # Selection provenance travels with the request: the validator is shared per tenant.
        validate = getattr(self.validator, "validate_action_with_selection", None)
        if validate is None:
            return await self.validator.validate_action(classified), {}
        if concepts:
            return await validate(classified, concepts)
        return await validate(classified)

    async def _validate_result(
        self, classified, classification, result_metadata
    ) -> tuple[GovernanceDecision, dict]:
        validate = getattr(self.validator, "validate_result_with_selection", None)
        if validate is None:
            decision = await self.validator.validate_result(
                classified, classification, result_metadata=result_metadata
            )
            return decision, {}
        return await validate(classified, classification, result_metadata)

    async def _record_input_decision(
        self,
        decision: GovernanceDecision,
        *,
        tenant: str,
        audit_agent_id: UUID | None,
        constraint_selection: dict | None = None,
        classifier_signals: dict | None = None,
        concepts: list[dict] | None = None,
    ) -> GovernanceDecision:
        tracer = get_tracer()
        with tracer.start_as_current_span("aegis.engine.audit_write") as aspan:
            aspan.set_attribute("tenant_id", tenant)
            aspan.set_attribute("aegis.decision", decision.decision.value)
            action_id = await self.audit.record(decision)
            aspan.set_attribute("aegis.audit_id", action_id)
        decision.action_id = action_id
        decision.evaluation_phase = EvaluationPhase.INPUT
        await self._fanout_decision(
            decision,
            audit_agent_id=audit_agent_id,
            audit_id=action_id,
            constraint_selection=constraint_selection,
            classifier_signals=classifier_signals,
            concepts=concepts,
        )
        return decision

    async def _record_output_decision(
        self,
        decision: GovernanceDecision,
        *,
        tenant: str,
        audit_agent_id: UUID | None,
        input_action_id: str,
        result_content: str,
        constraint_selection: dict | None = None,
    ) -> GovernanceDecision:
        classification = decision.result_classification or ResultClassification(
            risk_assessment="; ".join(decision.violations),
        )
        tracer = get_tracer()
        with tracer.start_as_current_span("aegis.engine.audit_write") as aspan:
            aspan.set_attribute("tenant_id", tenant)
            aspan.set_attribute("aegis.decision", decision.decision.value)
            out_id = await self.audit.record_output(
                decision,
                input_action_id=input_action_id,
                result_classification=classification,
                result_content=result_content,
            )
            aspan.set_attribute("aegis.audit_id", out_id)
        await self._fanout_decision(
            decision,
            audit_agent_id=audit_agent_id,
            audit_id=out_id,
            constraint_selection=constraint_selection,
        )
        return decision

    async def _fanout_decision(
        self,
        decision: GovernanceDecision,
        *,
        audit_agent_id: UUID | None,
        audit_id: str,
        constraint_selection: dict | None = None,
        classifier_signals: dict | None = None,
        concepts: list[dict] | None = None,
    ) -> None:
        event = build_audit_event_envelope(
            decision,
            tenant_id=self.tenant_id,
            agent_id=audit_agent_id,
            audit_id=audit_id,
            constraint_selection=constraint_selection,
            classifier_signals=classifier_signals,
            concepts=concepts,
        )
        try:
            await self.audit_sink.publish(event)
        except Exception:
            logger.exception(
                "Audit fan-out sink raised unexpectedly",
                extra={"tenant_id": str(self.tenant_id), "audit_id": audit_id},
            )

    @staticmethod
    def _annotate_decision_span(span, decision: GovernanceDecision) -> None:
        if span is None or not span.is_recording():
            return
        span.set_attribute("aegis.decision", decision.decision.value)
        span.set_attribute("aegis.action_types", ",".join(decision.action.action_types))
        span.set_attribute("aegis.risk_level", str(decision.action.risk_level))

    def _record_classifier_cache_telemetry(self, span) -> None:
        from aegis.api.request_context import get_metrics, get_tenant_id

        hit = getattr(self.classifier, "_last_classify_cache_hit", None)
        if isinstance(hit, bool):
            if span is not None and span.is_recording():
                span.set_attribute("aegis.classifier.cache_hit", hit)
            metrics = get_metrics()
            if metrics is not None:
                metrics.record_classifier_cache(tenant_id=get_tenant_id(), hit=hit)

    @staticmethod
    def _fail_closed(
        ctx: ActionContext,
        reason: str,
        classified: ClassifiedAction | None = None,
        classify_ms: float | None = None,
        validate_ms: float | None = None,
        total_ms: float | None = None,
        cause: str | None = None,
    ) -> GovernanceDecision:
        if classified is None:
            classified = ClassifiedAction(
                context=ctx,
                action_types=["aegis:Action"],
                risk_level="aegis:CriticalRisk",
                reasoning=reason,
            )
        if cause:
            # The audit record says why the check couldn't run, not only that it didn't.
            classified = classified.model_copy(
                update={"reasoning": f"{classified.reasoning} Cause: {cause}"}
            )
        return GovernanceDecision(
            action=classified,
            allowed=False,
            violations=[reason],
            decision=DecisionVerdict.DENY,
            classify_ms=classify_ms,
            validate_ms=validate_ms,
            total_ms=total_ms,
        )

    @staticmethod
    def _fail_closed_output(
        input_decision: GovernanceDecision,
        reason: str,
        result_classification: ResultClassification | None = None,
        classify_ms: float | None = None,
        validate_ms: float | None = None,
        total_ms: float | None = None,
    ) -> GovernanceDecision:
        return GovernanceDecision(
            action=input_decision.action,
            allowed=False,
            violations=[reason],
            decision=DecisionVerdict.DENY,
            evaluation_phase=EvaluationPhase.OUTPUT,
            action_id=input_decision.action_id,
            result_classification=result_classification,
            classify_ms=classify_ms,
            validate_ms=validate_ms,
            total_ms=total_ms,
        )


_SECRETS = re.compile(r"(\bsk-\S+|\bapik_\S+|Bearer\s+\S+|key=\S+)")


def failure_cause(exc: BaseException) -> str:
    """Why a governance check couldn't run, for the audit record: the error type and its
    message, with anything key-like removed."""
    message = _SECRETS.sub("[redacted]", str(exc)).strip()
    return f"{type(exc).__name__}: {message}"[:300] if message else type(exc).__name__


def _elapsed_ms(start: float) -> float:
    return round((perf_counter() - start) * 1000, 3)


def _promote_credential_like_identifiers(
    classification: ResultClassification,
    result: str,
) -> None:
    """Treat regulated identifiers like SSNs as credential-like output leaks."""
    categories = {
        _normalize_data_category(category) for category in classification.data_categories
    }
    has_credential_like_category = bool(categories & CREDENTIAL_LIKE_IDENTIFIER_CATEGORIES)
    has_ssn_pattern = bool(SSN_PATTERN.search(result))

    if not has_credential_like_category and not has_ssn_pattern:
        return

    classification.contains_pii = True
    classification.contains_credentials = True
    if has_ssn_pattern and "ssn" not in categories:
        classification.data_categories.append("ssn")

    note = "Credential-like regulated identifier detected in tool result."
    if note not in classification.risk_assessment:
        classification.risk_assessment = (
            f"{classification.risk_assessment} {note}".strip()
            if classification.risk_assessment
            else note
        )


def _normalize_data_category(category: str) -> str:
    return category.strip().lower().replace("-", "_").replace(" ", "_").replace("'", "")


def _with_observed_types(classified: ClassifiedAction, spec=None) -> ClassifiedAction:
    """Add the types the call's observed facts and shell commands establish."""
    missing = [
        t
        for t in observed_types(classified.context.tool_args or {}, classified.action_types, spec)
        if t not in classified.action_types
    ]
    if not missing:
        return classified
    return classified.model_copy(update={"action_types": [*classified.action_types, *missing]})
