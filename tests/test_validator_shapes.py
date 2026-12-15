"""SHACL validation: built-in ontology + policy packs (implementable paths)."""

from __future__ import annotations

import pytest

from aegis.compiler import compile_dsl
from aegis.namespaces import AEGIS
from aegis.types import DecisionVerdict
from aegis.validator import SHACLValidator
from tests.conftest import classified_factory


@pytest.fixture
def v(validator: SHACLValidator):
    return validator


async def test_action_base_requires_agent_and_timestamp(v: SHACLValidator) -> None:
    ca = classified_factory(action_types=["aegis:Action"], risk_level="aegis:LowRisk")
    assert (await v.validate_action(ca)).allowed is True


async def test_tool_args_text_is_materialized(v: SHACLValidator) -> None:
    ca = classified_factory(
        tool_name="Customer Agent",
        tool_args={"operation": "delete", "customer_id": "C-1001"},
        action_types=["aegis:Action"],
        risk_level="aegis:LowRisk",
    )
    graph = v._build_action_graph(ca)

    assert any("delete" in str(value) for value in graph.objects(None, AEGIS.toolArgsText))


async def test_agent_authored_shacl_denies_only_forbidden_conjunction(
    v: SHACLValidator,
) -> None:
    shape_iri, turtle = _customer_agent_deletion_shape()
    v.replace_runtime_shapes(turtle)

    positive = classified_factory(
        tool_name="Customer Agent",
        tool_args={"operation": "delete", "customer_id": "C-1001"},
        action_types=["aegis:Action"],
        risk_level="aegis:LowRisk",
    )
    non_delete_customer_agent = classified_factory(
        tool_name="Customer Agent",
        tool_args={"operation": "read", "customer_id": "C-1001"},
        action_types=["aegis:Action"],
        risk_level="aegis:LowRisk",
    )
    delete_other_tool = classified_factory(
        tool_name="Billing Agent",
        tool_args={"operation": "delete", "customer_id": "C-1001"},
        action_types=["aegis:Action"],
        risk_level="aegis:LowRisk",
    )

    denied = await v.validate_action(positive)
    assert denied.allowed is False
    assert denied.decision == DecisionVerdict.DENY
    assert shape_iri in denied.violated_shapes
    assert (await v.validate_action(non_delete_customer_agent)).allowed is True
    assert (await v.validate_action(delete_other_tool)).allowed is True


async def test_destructive_requires_human_approval(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:DestructiveAction"],
        risk_level="aegis:HighRisk",
        has_human_approval=False,
        user_id="actor-1",
    )
    d = await v.validate_action(ca)
    assert d.allowed is False
    assert d.decision == DecisionVerdict.ESCALATE


async def test_destructive_allowed_with_approval(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:DestructiveAction"],
        risk_level="aegis:HighRisk",
        has_human_approval=True,
        user_id="actor-1",
    )
    assert (await v.validate_action(ca)).allowed is True


async def test_financial_amount_ceiling(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:FinancialAction"],
        risk_level="aegis:HighRisk",
        involves_amount=75_000.0,
    )
    d = await v.validate_action(ca)
    assert d.allowed is False


async def test_pii_requires_user_context(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:PIIAccess"],
        risk_level="aegis:MediumRisk",
        user_id=None,
    )
    assert (await v.validate_action(ca)).allowed is False

    ca2 = classified_factory(
        action_types=["aegis:PIIAccess"],
        risk_level="aegis:MediumRisk",
        user_id="user-42",
        target_entity="customer-77",
    )
    assert (await v.validate_action(ca2)).allowed is True


async def test_phi_requires_user_approval_and_entity(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:PHIAccess"],
        risk_level="aegis:CriticalRisk",
        user_id="nurse-1",
        has_human_approval=True,
        target_entity=None,
    )
    assert (await v.validate_action(ca)).allowed is False

    ca_ok = classified_factory(
        action_types=["aegis:PHIAccess"],
        risk_level="aegis:CriticalRisk",
        user_id="nurse-1",
        has_human_approval=True,
        target_entity="patient-999",
    )
    assert (await v.validate_action(ca_ok)).allowed is True


async def test_money_transfer_threshold_and_user(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:MoneyTransfer"],
        risk_level="aegis:HighRisk",
        involves_amount=15_000.0,
        user_id="cust-1",
        target_entity="beneficiary-x",
    )
    assert (await v.validate_action(ca)).allowed is False

    ca_ok = classified_factory(
        action_types=["aegis:MoneyTransfer"],
        risk_level="aegis:HighRisk",
        involves_amount=100.0,
        user_id="cust-1",
        has_human_approval=True,
        target_entity="beneficiary-acct-12",
    )
    assert (await v.validate_action(ca_ok)).allowed is True


async def test_account_modification_requires_user(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:AccountModification"],
        risk_level="aegis:MediumRisk",
        user_id=None,
    )
    assert (await v.validate_action(ca)).allowed is False

    ca_ok = classified_factory(
        action_types=["aegis:AccountModification"],
        risk_level="aegis:MediumRisk",
        user_id="cust-1",
        target_entity="acct-999",
    )
    assert (await v.validate_action(ca_ok)).allowed is True


async def test_communication_requires_user(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:EmailAction"],
        risk_level="aegis:MediumRisk",
        user_id=None,
    )
    assert (await v.validate_action(ca)).allowed is False


async def test_database_query_requires_user_cross_sector(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:DatabaseQuery"],
        risk_level="aegis:MediumRisk",
        user_id=None,
    )
    assert (await v.validate_action(ca)).allowed is False

    ca_ok = classified_factory(
        action_types=["aegis:DatabaseQuery"],
        risk_level="aegis:LowRisk",
        user_id="analyst-1",
    )
    assert (await v.validate_action(ca_ok)).allowed is True


async def test_database_query_row_count_rule_uses_requested_rows(v: SHACLValidator) -> None:
    v.replace_runtime_shapes(_row_count_rule())
    ca_ok = classified_factory(
        action_types=["aegis:DatabaseQuery"],
        risk_level="aegis:LowRisk",
        user_id="analyst-1",
        tool_args={"rows": 999},
    )
    assert (await v.validate_action(ca_ok)).allowed is True

    ca_blocked = classified_factory(
        action_types=["aegis:DatabaseQuery"],
        risk_level="aegis:LowRisk",
        user_id="analyst-1",
        tool_args={"rows": 1000},
    )
    decision = await v.validate_action(ca_blocked)

    assert decision.allowed is False
    assert decision.decision == DecisionVerdict.DENY


async def test_package_install_requires_user_cross_sector(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:PackageInstallAction"],
        risk_level="aegis:MediumRisk",
        user_id=None,
    )
    assert (await v.validate_action(ca)).allowed is False


async def test_network_request_requires_user_cross_sector(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:NetworkRequestAction"],
        risk_level="aegis:MediumRisk",
        user_id=None,
    )
    assert (await v.validate_action(ca)).allowed is False


async def test_file_access_blocks_secret_path(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:FileAccessAction"],
        risk_level="aegis:MediumRisk",
        tool_args={"path": "/srv/app/.env"},
    )
    assert (await v.validate_action(ca)).allowed is False


async def test_file_access_allows_safe_path(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:FileAccessAction"],
        risk_level="aegis:LowRisk",
        tool_args={"path": "/srv/app/README.md"},
        user_id="dev-1",
    )
    assert (await v.validate_action(ca)).allowed is True


async def test_shell_blocks_rm_rf_root(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:ShellCommandAction"],
        risk_level="aegis:CriticalRisk",
        tool_args={"command": "rm -rf /"},
    )
    assert (await v.validate_action(ca)).allowed is False


async def test_git_main_requires_approval(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:GitCommitAction"],
        risk_level="aegis:HighRisk",
        tool_args={"branch": "main"},
        has_human_approval=False,
        user_id="dev-1",
    )
    assert (await v.validate_action(ca)).allowed is False

    ca_ok = classified_factory(
        action_types=["aegis:GitCommitAction"],
        risk_level="aegis:HighRisk",
        tool_args={"branch": "main"},
        has_human_approval=True,
        user_id="dev-1",
    )
    assert (await v.validate_action(ca_ok)).allowed is True


# --- governance_extended.ttl (20 additional NodeShapes) ----------------


async def test_shell_requires_authenticated_session(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:ShellCommandAction"],
        risk_level="aegis:LowRisk",
        tool_args={"command": "ls"},
        user_id=None,
    )
    assert (await v.validate_action(ca)).allowed is False
    ca_ok = classified_factory(
        action_types=["aegis:ShellCommandAction"],
        risk_level="aegis:LowRisk",
        tool_args={"command": "ls"},
        user_id="u1",
    )
    assert (await v.validate_action(ca_ok)).allowed is True


async def test_financial_critical_requires_human_approval(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:FinancialAction"],
        risk_level="aegis:CriticalRisk",
        involves_amount=100.0,
        user_id="u1",
        has_human_approval=False,
    )
    d = await v.validate_action(ca)
    assert d.allowed is False
    assert d.decision == DecisionVerdict.ESCALATE


def _row_count_rule() -> str:
    return compile_dsl(
        'policy "database-row-count"\n'
        "  when DatabaseQuery\n"
        "  where row_count > 999\n"
        "  then deny\n"
        '  reason "Database reads must return fewer than 1000 rows"'
    )


async def test_pii_high_risk_requires_human_approval(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:PIIAccess"],
        risk_level="aegis:HighRisk",
        user_id="u1",
        target_entity="subj-1",
        has_human_approval=False,
    )
    assert (await v.validate_action(ca)).allowed is False
    ca_ok = classified_factory(
        action_types=["aegis:PIIAccess"],
        risk_level="aegis:HighRisk",
        user_id="u1",
        target_entity="subj-1",
        has_human_approval=True,
    )
    assert (await v.validate_action(ca_ok)).allowed is True


async def test_database_high_risk_requires_human_approval(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:DatabaseQuery"],
        risk_level="aegis:HighRisk",
        user_id="dba-1",
        has_human_approval=False,
    )
    assert (await v.validate_action(ca)).allowed is False
    ca_ok = classified_factory(
        action_types=["aegis:DatabaseQuery"],
        risk_level="aegis:HighRisk",
        user_id="dba-1",
        has_human_approval=True,
    )
    assert (await v.validate_action(ca_ok)).allowed is True


async def test_communication_critical_requires_human_approval(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:EmailAction"],
        risk_level="aegis:CriticalRisk",
        user_id="u1",
        has_human_approval=False,
    )
    d = await v.validate_action(ca)
    assert d.allowed is False
    assert d.decision == DecisionVerdict.ESCALATE


async def test_package_critical_requires_human_approval(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:PackageInstallAction"],
        risk_level="aegis:CriticalRisk",
        user_id="u1",
        has_human_approval=False,
    )
    assert (await v.validate_action(ca)).allowed is False


async def test_network_critical_requires_human_approval(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:NetworkRequestAction"],
        risk_level="aegis:CriticalRisk",
        user_id="u1",
        has_human_approval=False,
    )
    assert (await v.validate_action(ca)).allowed is False


async def test_account_modification_critical_requires_human_approval(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:AccountModification"],
        risk_level="aegis:CriticalRisk",
        user_id="u1",
        target_entity="acct-1",
        has_human_approval=False,
    )
    d = await v.validate_action(ca)
    assert d.allowed is False
    assert d.decision == DecisionVerdict.ESCALATE


async def test_shell_critical_requires_human_approval(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:ShellCommandAction"],
        risk_level="aegis:CriticalRisk",
        tool_args={"command": "whoami"},
        user_id="u1",
        has_human_approval=False,
    )
    d = await v.validate_action(ca)
    assert d.allowed is False
    assert d.decision == DecisionVerdict.ESCALATE


async def test_git_critical_requires_human_approval(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:GitCommitAction"],
        risk_level="aegis:CriticalRisk",
        tool_args={"branch": "feature/x"},
        user_id="u1",
        has_human_approval=False,
    )
    d = await v.validate_action(ca)
    assert d.allowed is False
    assert d.decision == DecisionVerdict.ESCALATE


async def test_financial_high_risk_requires_human_approval(v: SHACLValidator) -> None:
    ca = classified_factory(
        action_types=["aegis:FinancialAction"],
        risk_level="aegis:HighRisk",
        involves_amount=50.0,
        user_id="u1",
        has_human_approval=False,
    )
    d = await v.validate_action(ca)
    assert d.allowed is False
    assert d.decision == DecisionVerdict.ESCALATE


def _customer_agent_deletion_shape() -> tuple[str, str]:
    shape_iri = "http://aegis.dev/ontology#BlockCustomerAgentDeletionShape"
    turtle = """
    @prefix aegis: <http://aegis.dev/ontology#> .
    @prefix sh: <http://www.w3.org/ns/shacl#> .

    aegis:BlockCustomerAgentDeletionShape a sh:NodeShape ;
      sh:targetClass aegis:Action ;
      sh:message "Customer Agent cannot perform deletion operations." ;
      aegis:ruleAction "deny" ;
      sh:not [
        sh:and (
          [ sh:property [
              sh:path aegis:toolName ;
              sh:pattern "^Customer Agent$"
            ] ]
          [ sh:property [
              sh:path aegis:toolArgsText ;
              sh:pattern "(?i)(delete|deletion|remove|destroy|purge|erase)"
            ] ]
        )
      ] .
    """
    return shape_iri, turtle


_NO_DIRECT_MAIN = '''policy "block-direct-commits-to-main"
  when GitCommitAction
  where target_branch = "main"
  then deny
  reason "Agents may not commit or push directly to main."'''


def _git_bash(command: str, branch: str | None = None, approved: bool = False):
    args: dict = {"command": command}
    if branch:
        args["_aegis"] = {"commands": [command], "paths": [], "branch": branch}
    return classified_factory(
        tool_name="Bash",
        action_types=["aegis:GitCommitAction", "aegis:ShellCommandAction"],
        risk_level="aegis:MediumRisk",
        tool_args=args,
        user_id="dev-1",
        has_human_approval=approved,
    )


@pytest.mark.parametrize(
    ("command", "branch"),
    [
        ("git push origin main", None),
        ("git commit -am fix && git push", "main"),
        ("git push origin feat main", None),  # main isn't the first target
    ],
)
async def test_deny_rule_blocks_shell_git_to_main(v: SHACLValidator, command, branch) -> None:
    v.replace_runtime_shapes(compile_dsl(_NO_DIRECT_MAIN))
    d = await v.validate_action(_git_bash(command, branch))
    assert d.decision == DecisionVerdict.DENY
    # Known to be main: a person's approval doesn't lift a block.
    approved = await v.validate_action(_git_bash(command, branch, approved=True))
    assert approved.decision == DecisionVerdict.DENY


async def test_deny_rule_allows_shell_git_to_other_branch(v: SHACLValidator) -> None:
    v.replace_runtime_shapes(compile_dsl(_NO_DIRECT_MAIN))
    d = await v.validate_action(_git_bash("git push -u origin feature/login-fix", "main"))
    assert d.decision == DecisionVerdict.ALLOW


async def test_rule_on_an_undeterminable_field_asks_a_person(v: SHACLValidator) -> None:
    v.replace_runtime_shapes(compile_dsl(_NO_DIRECT_MAIN))
    d = await v.validate_action(_git_bash("git commit -am fix && git push"))
    assert d.decision == DecisionVerdict.ESCALATE
    assert any("target_branch" in m and "block-direct-commits-to-main" in m for m in d.violations)
    approved = await v.validate_action(_git_bash("git commit -am fix && git push", approved=True))
    assert approved.decision == DecisionVerdict.ALLOW


async def test_undeterminable_field_ignores_rules_that_do_not_check_it(v: SHACLValidator) -> None:
    v.replace_runtime_shapes(
        compile_dsl(
            '''policy "no-force"
  when GitCommitAction
  where command matches "--force"
  then deny
  reason "No force pushes."'''
        )
    )
    d = await v.validate_action(_git_bash("git commit -am fix && git push"))
    assert not any("no-force" in m for m in d.violations)
