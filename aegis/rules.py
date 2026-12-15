"""Runtime CRUD API for Aegis DSL rules."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aegis.compiler import PolicyAST, compile_dsl, compile_policies, parse_dsl


@dataclass
class _RuleRecord:
    shape_name: str
    dsl_text: str
    ast: PolicyAST
    active: bool = True


class RuleManager:
    """Manage in-memory Aegis DSL rules and hot-load them into a validator."""

    def __init__(self, validator: Any | None = None):
        self.validator = validator
        self._rules: dict[str, _RuleRecord] = {}

    def load_dsl(self, path: Path) -> list[PolicyAST]:
        """Load and parse policies from a DSL file."""
        return parse_dsl(path.read_text(encoding="utf-8"))

    def compile_to_shacl(self, dsl: str) -> str:
        """Compile DSL text to SHACL Turtle."""
        return compile_dsl(dsl)

    def add_rule(self, dsl_text: str) -> str:
        """Add one runtime rule and return its generated shape name."""
        policy = self._single_policy(dsl_text)
        shape_name = policy.shape_name
        if shape_name in self._rules:
            raise ValueError(f"Rule {shape_name!r} already exists")
        self._rules[shape_name] = _RuleRecord(shape_name, dsl_text.strip(), policy)
        self._reload_validator()
        return shape_name

    def remove_rule(self, shape_name: str) -> bool:
        """Remove a runtime rule by shape name."""
        normalized = _normalize_shape_name(shape_name)
        removed = self._rules.pop(normalized, None) is not None
        if removed:
            self._reload_validator()
        return removed

    def update_rule(self, shape_name: str, dsl_text: str) -> str:
        """Replace an existing rule and return the new generated shape name."""
        normalized = _normalize_shape_name(shape_name)
        if normalized not in self._rules:
            raise KeyError(f"Rule {normalized!r} does not exist")

        policy = self._single_policy(dsl_text)
        new_shape_name = policy.shape_name
        if new_shape_name != normalized and new_shape_name in self._rules:
            raise ValueError(f"Rule {new_shape_name!r} already exists")

        del self._rules[normalized]
        self._rules[new_shape_name] = _RuleRecord(new_shape_name, dsl_text.strip(), policy)
        self._reload_validator()
        return new_shape_name

    def list_rules(self) -> list[dict]:
        """List runtime rules as dictionaries suitable for API responses."""
        return [
            {
                "name": record.shape_name,
                "dsl_text": record.dsl_text,
                "active": record.active,
            }
            for record in self._rules.values()
        ]

    def export_all(self) -> str:
        """Export all active runtime rules as combined SHACL Turtle."""
        active = [record.ast for record in self._rules.values() if record.active]
        return compile_policies(active)

    def _reload_validator(self) -> None:
        if self.validator is not None and hasattr(self.validator, "replace_runtime_shapes"):
            self.validator.replace_runtime_shapes(self.export_all())

    @staticmethod
    def _single_policy(dsl_text: str) -> PolicyAST:
        policies = parse_dsl(dsl_text)
        if len(policies) != 1:
            raise ValueError("Rule CRUD methods accept exactly one policy")
        return policies[0]


def _normalize_shape_name(shape_name: str) -> str:
    if shape_name.startswith("http://aegis.dev/ontology#"):
        return f"aegis:{shape_name.rsplit('#', 1)[1]}"
    return shape_name
