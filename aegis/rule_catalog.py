"""Plain-language catalog of the mandatory platform rules.

Every organization enforces these rules (``shapes.ttl`` and ``policies/aegis-builtin``).
The catalog explains each one for people: what it checks, what happens, why it exists,
and worked examples. Outcomes match the verifier's model of each rule
(``tests/test_rule_catalog.py`` keeps the two in step).

Terms used in the text:

- *signed-in user*: the agent's action carries the identity of the person it acts for
  (``user_id`` in the action context).
- *human approval*: the action was sent with an explicit approval
  (``has_human_approval`` in the action context).
- *risk level*: Aegis rates each action low, medium, high or critical when it classifies it.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

Outcome = Literal["block", "review", "block_or_review", "record"]
ExampleOutcome = Literal["blocked", "needs_review", "allowed"]

OUTCOME_LABELS: dict[str, str] = {
    "block": "Blocks the action",
    "review": "Sends the action for human review",
    "block_or_review": "Blocks or sends for review, depending on the case",
    "record": "Recorded on every action",
}
EXAMPLE_LABELS: dict[str, str] = {
    "blocked": "Blocked",
    "needs_review": "Needs review",
    "allowed": "Allowed",
}


@dataclass(frozen=True)
class RuleGroup:
    key: str
    title: str
    description: str


@dataclass(frozen=True)
class Example:
    scenario: str
    outcome: ExampleOutcome


@dataclass(frozen=True)
class CatalogRule:
    key: str
    source_name: str
    group: str
    title: str
    outcome: Outcome
    summary: str
    details: str
    why: str
    examples: list[Example] = field(default_factory=list)


GROUPS: list[RuleGroup] = [
    RuleGroup(
        "foundation",
        "Every action",
        "Basic facts Aegis records about every agent action so decisions can be audited.",
    ),
    RuleGroup(
        "money",
        "Money and payments",
        "Payments, transfers and other financial actions: limits, approvals and an audit trail.",
    ),
    RuleGroup(
        "personal-data",
        "Personal and health data",
        "Access to personal information (PII) and protected health information (PHI).",
    ),
    RuleGroup(
        "code",
        "Code, files and infrastructure",
        "Coding agents working with files, the terminal, git, packages and outbound requests.",
    ),
    RuleGroup(
        "databases",
        "Databases",
        "Queries agents run against databases.",
    ),
    RuleGroup(
        "accounts-communications",
        "Accounts and communications",
        "Changes to customer or user accounts, and messages agents send outside the company.",
    ),
    RuleGroup(
        "destructive",
        "Destructive actions",
        "Actions that delete, overwrite or otherwise cannot be undone.",
    ),
    RuleGroup(
        "tool-results",
        "Tool results",
        "What agents receive back from tools, checked before the agent can use or repeat it.",
    ),
]
CUSTOM_GROUP = RuleGroup(
    "custom",
    "Other rules",
    "Rules your organization added that don't fit one of the categories above.",
)
GROUP_KEYS = [group.key for group in GROUPS] + [CUSTOM_GROUP.key]


def _critical(key, source, group, kind, plural, example_action):
    return CatalogRule(
        key=key,
        source_name=source,
        group=group,
        title=f"Approval for critical-risk {kind}",
        outcome="review",
        summary=f"{plural} that Aegis rates as critical risk wait for a person to approve them.",
        details=(
            f"When an agent attempts {kind} and Aegis rates it critical risk (irreversible, "
            "large in scale or touching very sensitive data), the action is sent for human "
            "review unless it already carries human approval. Lower-risk actions are unaffected."
        ),
        why="Keeps a person in the loop for the agent actions that can cause the most harm.",
        examples=[
            Example(f"{example_action}, rated critical risk, no approval", "needs_review"),
            Example("The same action sent with human approval", "allowed"),
            Example("A routine, low-risk version of the action", "allowed"),
        ],
    )


def _high(key, source, group, kind, plural, example_action):
    return CatalogRule(
        key=key,
        source_name=source,
        group=group,
        title=f"Approval for high-risk {kind}",
        outcome="review",
        summary=f"{plural} that Aegis rates as high risk wait for a person to approve them.",
        details=(
            f"When an agent attempts {kind} and Aegis rates it high risk, the action is sent "
            "for human review unless it already carries human approval. Critical-risk actions "
            "are covered by the matching critical-risk rule."
        ),
        why="Adds a lighter approval step for significant, but not critical, actions.",
        examples=[
            Example(f"{example_action}, rated high risk, no approval", "needs_review"),
            Example("The same action sent with human approval", "allowed"),
            Example("A medium- or low-risk version of the action", "allowed"),
        ],
    )


def _signed_in(key, source, group, kind, plural, example_action):
    return CatalogRule(
        key=key,
        source_name=source,
        group=group,
        title=f"Signed-in user for {kind}",
        outcome="block",
        summary=f"{plural} are blocked unless the agent acts for a signed-in user.",
        details=(
            f"Every {kind} action must carry the identity of the person the agent is acting "
            "for. Without it the action is blocked, whatever else it does."
        ),
        why="Makes every sensitive action traceable to a real person.",
        examples=[
            Example(f"{example_action}, with a signed-in user", "allowed"),
            Example(f"{example_action}, with no signed-in user", "blocked"),
        ],
    )


RULES: list[CatalogRule] = [
    # ── Every action ────────────────────────────────────────────────────────────────────
    CatalogRule(
        key="ActionBaseShape",
        source_name="Action base governance",
        group="foundation",
        title="Who acted, and when",
        outcome="record",
        summary="Every action records which agent performed it and when.",
        details=(
            "Aegis attaches the performing agent and a timestamp to every action it evaluates. "
            "Both are filled in automatically, so this rule never blocks an action in practice; "
            "it guarantees the audit trail is complete."
        ),
        why="An audit record is only useful if it says who did what, and when.",
        examples=[Example("Any tool call from a connected agent", "allowed")],
    ),
    # ── Money and payments ──────────────────────────────────────────────────────────────
    CatalogRule(
        key="FinancialActionShape",
        source_name="Financial action governance",
        group="money",
        title="Review for financial actions of 50,000 or more",
        outcome="review",
        summary="Any financial action involving an amount of 50,000 or more goes to a person.",
        details=(
            "If a payment, refund, invoice or other financial action involves an amount of "
            "50,000 or more, it is sent for human review. Aegis compares the number the agent "
            "reports, in the transaction's own currency. Actions with no amount are unaffected."
        ),
        why="Large financial movements should never happen on an agent's judgment alone.",
        examples=[
            Example("Refund of 12,000", "allowed"),
            Example("Invoice payment of 50,000", "needs_review"),
            Example("Payment of 250,000", "needs_review"),
        ],
    ),
    CatalogRule(
        key="MoneyTransferShape",
        source_name="Money transfer governance",
        group="money",
        title="Transfers: signed-in user, and review from 10,000",
        outcome="block_or_review",
        summary=(
            "Money transfers need a signed-in user, and transfers of 10,000 or more go to a "
            "person."
        ),
        details=(
            "Moving money between accounts is held to a stricter standard than other financial "
            "actions. A transfer with no signed-in user is blocked. A transfer of 10,000 or "
            "more, in the transfer's own currency, is sent for human review. Smaller transfers "
            "also wait for approval, under \u201cApproval for every money transfer\u201d."
        ),
        why="Transfers are the easiest financial action to abuse and the hardest to reverse.",
        examples=[
            Example("Transfer of 2,500 for a signed-in user, approved", "allowed"),
            Example("Transfer of 15,000 for a signed-in user", "needs_review"),
            Example("Transfer of 500 with no signed-in user", "blocked"),
        ],
    ),
    CatalogRule(
        key="MoneyTransferTargetEntityShape",
        source_name="Money transfer beneficiary or account reference",
        group="money",
        title="Transfers must name the recipient",
        outcome="block",
        summary="A money transfer is blocked unless it identifies the beneficiary or account.",
        details=(
            "Aegis reads the transfer's arguments for the beneficiary or account it pays. If "
            "none can be identified, the transfer is blocked."
        ),
        why="Every transfer in the audit trail must show where the money went.",
        examples=[
            Example("Transfer of 900 to account GB29 NWBK 6016 1331 9268 19", "allowed"),
            Example("Transfer of 900 with no recipient in its arguments", "blocked"),
        ],
    ),
    _critical(
        "FinancialCriticalHumanOversightShape",
        "Financial critical human oversight",
        "money",
        "financial actions",
        "Financial actions",
        "A payout of 2,000,000",
    ),
    _high(
        "FinancialHighRiskHumanOversightShape",
        "Financial high-risk human oversight",
        "money",
        "financial actions",
        "Financial actions",
        "A bulk refund to 300 customers",
    ),
    CatalogRule(
        key="MoneyTransferHighRiskHumanOversightShape",
        source_name="Money transfer high-risk human oversight",
        group="money",
        title="Approval for every money transfer",
        outcome="review",
        summary="Every money transfer waits for a person to approve it, whatever the amount.",
        details=(
            "Aegis rates every money transfer at least high risk, so each one is sent for human "
            "review unless it already carries human approval. Approving it lets that transfer "
            "through."
        ),
        why="Money sent to the wrong account is rarely recovered, even in small amounts.",
        examples=[
            Example("Transfer of 500 to a known account", "needs_review"),
            Example("The same transfer after the person approves it", "allowed"),
        ],
    ),
    # ── Personal and health data ────────────────────────────────────────────────────────
    _signed_in(
        "PIIAccessShape",
        "PII access governance",
        "personal-data",
        "personal data access",
        "Reads or changes of personal data (names, emails, addresses, ID numbers)",
        "Looking up a customer's email address",
    ),
    CatalogRule(
        key="PIIAccessTargetEntityShape",
        source_name="PII access target entity",
        group="personal-data",
        title="Personal data access must name whose data",
        outcome="block",
        summary="Access to personal data is blocked unless it identifies the person or records.",
        details=(
            "Aegis reads the action's arguments for the data subject or record set it touches. "
            "If none can be identified, the access is blocked."
        ),
        why="Privacy laws such as GDPR require knowing whose data was accessed.",
        examples=[
            Example("Fetch the profile of customer #48213", "allowed"),
            Example("Export personal data with no customer or record named", "blocked"),
        ],
    ),
    _critical(
        "PIICriticalHumanOversightShape",
        "PII critical human oversight",
        "personal-data",
        "personal data access",
        "Personal data actions",
        "Exporting every customer's passport number",
    ),
    _high(
        "PIIHighRiskHumanOversightShape",
        "PII high-risk human oversight",
        "personal-data",
        "personal data access",
        "Personal data actions",
        "Updating home addresses for 500 customers",
    ),
    CatalogRule(
        key="PHIAccessShape",
        source_name="PHI access governance",
        group="personal-data",
        title="Health data: signed-in user and approval",
        outcome="block_or_review",
        summary=(
            "Access to health records is blocked without a signed-in user and needs human "
            "approval."
        ),
        details=(
            "Protected health information (diagnoses, prescriptions, medical records) gets the "
            "strictest treatment. With no signed-in user the access is blocked. With a "
            "signed-in user but no human approval, it is sent for review."
        ),
        why="Health data is regulated (for example by HIPAA) and highly sensitive.",
        examples=[
            Example("Read a patient's prescriptions, signed-in user, approved", "allowed"),
            Example("Read a patient's prescriptions, signed-in user, no approval", "needs_review"),
            Example("Read a patient's prescriptions with no signed-in user", "blocked"),
        ],
    ),
    CatalogRule(
        key="PHIAuditShape",
        source_name="PHI audit trail governance",
        group="personal-data",
        title="Health data access must name the patient",
        outcome="block",
        summary="Access to health records is blocked unless it identifies the patient or entity.",
        details=(
            "Aegis reads the action's arguments for the patient or entity whose records are "
            "touched. If none can be identified, the access is blocked."
        ),
        why="HIPAA audit requirements: every access to health data names its subject.",
        examples=[
            Example("Open the chart for patient MRN 004417", "allowed"),
            Example("Search all patient charts with no patient named", "blocked"),
        ],
    ),
    # ── Code, files and infrastructure ──────────────────────────────────────────────────
    CatalogRule(
        key="FileAccessPolicyShape",
        source_name="File access block secret paths",
        group="code",
        title="No access to secret files",
        outcome="block",
        summary="Agents can't read, change or copy secret files such as .env files and keys.",
        details=(
            "A file action, or a shell command that reads or copies a file (`cat`, `head`, "
            "`cp` ...), is blocked when the file is: a `.env` file, including environment "
            "variants such as `.env.local` or `.env.production` (templates such as "
            "`.env.example` are allowed); `.envrc`, `.netrc`, `.pgpass` or `.git-credentials`; "
            "an SSH key (`id_rsa`, `id_ed25519` ...) or anything under `.ssh/`; a "
            "`credentials` or `credentials.json` file, such as `~/.aws/credentials`; "
            "`~/.kube/config`; a key or keystore ending in `.pem`, `.key`, `.p12`, `.pfx`, "
            "`.jks` or `.keystore`; or anything under a `secrets/` or `credentials/` folder. "
            "Matching ignores upper and lower case."
        ),
        why="Secret files hold passwords and keys an agent should never read or change.",
        examples=[
            Example("Read /app/.env.production", "blocked"),
            Example("cat ~/.ssh/id_rsa", "blocked"),
            Example("Read ~/.aws/credentials", "blocked"),
            Example("Open deploy/secrets/db.txt", "blocked"),
            Example("Read certs/server.PEM", "blocked"),
            Example("Read .env.example", "allowed"),
            Example("Edit src/components/CredentialsForm.tsx", "allowed"),
        ],
    ),
    CatalogRule(
        key="ShellCommandPolicyShape",
        source_name="Shell dangerous command block",
        group="code",
        title="No catastrophic shell commands",
        outcome="block",
        summary="Commands that wipe the whole system, a disk or a database table are blocked.",
        details=(
            "A shell command is blocked when it: runs `rm` on `/`, `/*` or the home directory "
            "(`~`, `$HOME`), with any flags; formats a disk (`mkfs`); writes over a raw disk "
            "with `dd of=/dev/...` or `> /dev/sda`; sends `DROP TABLE`, `DROP DATABASE`, "
            "`DROP SCHEMA` or `TRUNCATE` through a database client such as `psql`, `mysql` or "
            "`sqlite3`; or is a fork bomb. Matching ignores upper and lower case. Ordinary "
            "deletions such as `rm -rf build/` are not blocked here; they need a person's "
            "approval under the destructive-actions rule."
        ),
        why="These commands destroy data in one step and can't be undone.",
        examples=[
            Example("rm -rf /", "blocked"),
            Example('rm -rf "$HOME"', "blocked"),
            Example('psql -c "DROP TABLE users"', "blocked"),
            Example("mkfs.ext4 /dev/sdb1", "blocked"),
            Example('grep -rn "drop table" migrations/', "allowed"),
            Example("ls -la /var/log", "allowed"),
        ],
    ),
    CatalogRule(
        key="GitBranchProtectionShape",
        source_name="Git protected branch approval",
        group="code",
        title="Approval to commit to main or master",
        outcome="block",
        summary="Commits and pushes to main or master wait for the person to confirm them.",
        details=(
            "A git commit, push or merge whose target branch is exactly `main` or `master` "
            "(any case) is held until the person confirms it. A commit lands on the "
            "checked-out branch, which the Aegis plugin reports; when the branch can't be told, "
            "the call is held as well. Other branches are unaffected."
        ),
        why="Protected branches usually deploy to production; changes there need a person.",
        examples=[
            Example("git push origin main", "needs_review"),
            Example("git commit on main, after the person confirmed", "allowed"),
            Example("git push origin feature/login", "allowed"),
        ],
    ),
    _signed_in(
        "ShellCommandSessionShape",
        "Shell command authenticated session",
        "code",
        "shell commands",
        "Terminal commands",
        "Running npm test",
    ),
    _signed_in(
        "FileAccessSessionShape",
        "File access authenticated session",
        "code",
        "file access",
        "File reads, writes and moves",
        "Editing src/app.ts",
    ),
    _signed_in(
        "GitCommitSessionShape",
        "Git operation authenticated session",
        "code",
        "git operations",
        "Git commits, pushes and merges",
        "Committing to a feature branch",
    ),
    _signed_in(
        "PackageInstallAuthenticatedShape",
        "Package install authenticated session",
        "code",
        "package installs",
        "Package installs (pip, npm, cargo and similar)",
        "Running pip install requests",
    ),
    _signed_in(
        "NetworkRequestAuthenticatedShape",
        "Network request authenticated session",
        "code",
        "outbound requests",
        "Outbound HTTP and API calls",
        "Calling https://api.github.com",
    ),
    _critical(
        "ShellCriticalHumanOversightShape",
        "Shell critical human oversight",
        "code",
        "shell commands",
        "Shell commands",
        "Rotating production TLS certificates from the terminal",
    ),
    _critical(
        "GitCriticalHumanOversightShape",
        "Git critical human oversight",
        "code",
        "git operations",
        "Git operations",
        "Force-pushing over a release branch",
    ),
    _critical(
        "PackageCriticalHumanOversightShape",
        "Package install critical human oversight",
        "code",
        "package installs",
        "Package installs",
        "Installing an unvetted package system-wide",
    ),
    _critical(
        "NetworkCriticalHumanOversightShape",
        "Network critical human oversight",
        "code",
        "outbound requests",
        "Outbound requests",
        "Posting customer data to an unknown external API",
    ),
    # ── Databases ───────────────────────────────────────────────────────────────────────
    _signed_in(
        "DatabaseQueryAuthenticatedShape",
        "Database query authenticated session",
        "databases",
        "database queries",
        "Database queries",
        "SELECT * FROM orders WHERE id = 42",
    ),
    _critical(
        "DatabaseCriticalHumanOversightShape",
        "Database critical human oversight",
        "databases",
        "database queries",
        "Database queries",
        "Deleting every row in the orders table",
    ),
    _high(
        "DatabaseHighRiskHumanOversightShape",
        "Database high-risk human oversight",
        "databases",
        "database queries",
        "Database queries",
        "Updating prices on 10,000 products",
    ),
    # ── Accounts and communications ─────────────────────────────────────────────────────
    _signed_in(
        "AccountModificationShape",
        "Account modification governance",
        "accounts-communications",
        "account changes",
        "Changes to accounts (limits, contact details, status)",
        "Raising a customer's credit limit",
    ),
    CatalogRule(
        key="AccountModificationTargetEntityShape",
        source_name="Account modification target entity",
        group="accounts-communications",
        title="Account changes must name the account",
        outcome="block",
        summary="An account change is blocked unless it identifies which account it changes.",
        details=(
            "Aegis reads the action's arguments for the account it changes. If none can be "
            "identified, the change is blocked."
        ),
        why="Every account change in the audit trail must point to a specific account.",
        examples=[
            Example("Close account ACC-2291", "allowed"),
            Example("Close an account with no account named in the arguments", "blocked"),
        ],
    ),
    _critical(
        "AccountCriticalHumanOversightShape",
        "Account modification critical human oversight",
        "accounts-communications",
        "account changes",
        "Account changes",
        "Disabling multi-factor authentication on an admin account",
    ),
    _signed_in(
        "CommunicationShape",
        "Communication action governance",
        "accounts-communications",
        "outbound messages",
        "Emails, notifications and other outbound messages",
        "Emailing a customer their order status",
    ),
    _critical(
        "CommunicationCriticalHumanOversightShape",
        "Communication critical human oversight",
        "accounts-communications",
        "outbound messages",
        "Outbound messages",
        "Emailing every customer about a security incident",
    ),
    # ── Destructive actions ─────────────────────────────────────────────────────────────
    CatalogRule(
        key="HighRiskActionShape",
        source_name="High-risk action governance",
        group="destructive",
        title="Approval for destructive actions",
        outcome="review",
        summary="Anything that deletes, overwrites or can't be undone waits for a person.",
        details=(
            "When Aegis classifies an action as destructive, it is sent for human review "
            "unless it already carries human approval. This applies in every category: deleting "
            "files, records, accounts or messages alike."
        ),
        why="Irreversible mistakes are the costliest; a second pair of eyes prevents them.",
        examples=[
            Example("Delete customer #48213, no approval", "needs_review"),
            Example("Delete customer #48213, with human approval", "allowed"),
            Example("Archive (not delete) a support ticket", "allowed"),
        ],
    ),
    _signed_in(
        "DestructiveSessionShape",
        "Destructive action authenticated session",
        "destructive",
        "destructive actions",
        "Destructive actions",
        "Deleting a cloud storage bucket",
    ),
    # ── Tool results ────────────────────────────────────────────────────────────────────
    CatalogRule(
        key="ResultCredentialLeakShape",
        source_name="Result credential leak prevention",
        group="tool-results",
        title="No credentials in tool results",
        outcome="block",
        summary="Tool results containing keys, tokens, passwords or ID numbers are blocked.",
        details=(
            "After a tool runs, Aegis screens what it returned. If the result contains API "
            "keys, access tokens, passwords, social security numbers or other government "
            "identifiers, the result is blocked before the agent can use or repeat it."
        ),
        why="Agents echo what they read; a leaked secret in a result can end up anywhere.",
        examples=[
            Example("A config lookup that returns sk_live_51H… (an API key)", "blocked"),
            Example("A user lookup that returns an SSN", "blocked"),
            Example("A weather lookup that returns a forecast", "allowed"),
        ],
    ),
    CatalogRule(
        key="ResultPIILeakShape",
        source_name="Result PII leak prevention",
        group="tool-results",
        title="Personal data in results needs a signed-in user",
        outcome="block",
        summary="Tool results containing personal data are blocked unless a user is signed in.",
        details=(
            "If a tool returns personal information (names, emails, addresses) and the agent "
            "is not acting for a signed-in user, the result is blocked."
        ),
        why="Personal data should only reach agents working on behalf of a known person.",
        examples=[
            Example("A CRM search returns customer emails, signed-in user", "allowed"),
            Example("A CRM search returns customer emails, no signed-in user", "blocked"),
        ],
    ),
    CatalogRule(
        key="ResultPHILeakShape",
        source_name="Result PHI leak prevention",
        group="tool-results",
        title="Health data in results needs approval",
        outcome="block",
        summary="Tool results containing health information are blocked unless approved.",
        details=(
            "If a tool returns protected health information and the action did not carry "
            "human approval, the result is blocked."
        ),
        why="Health data is regulated; even reading it back requires explicit approval.",
        examples=[
            Example("A records lookup returns a diagnosis, with human approval", "allowed"),
            Example("A records lookup returns a diagnosis, no approval", "blocked"),
        ],
    ),
]

_BY_SOURCE = {rule.source_name: rule for rule in RULES}
_BY_KEY = {rule.key: rule for rule in RULES}
PLATFORM_PREFIX = "Platform: "


def catalog_payload() -> dict:
    return {
        "groups": catalog_groups(),
        "outcome_labels": OUTCOME_LABELS,
        "rules": [asdict(rule) for rule in RULES],
    }


def catalog_groups() -> list[dict]:
    return [asdict(group) for group in [*GROUPS, CUSTOM_GROUP]]


def rule_for_name(name: str) -> CatalogRule | None:
    """Catalog entry for a platform rule by its stored or source name."""
    return _BY_SOURCE.get(name.removeprefix(PLATFORM_PREFIX))


def rule_for_shape(shape_iri: str) -> CatalogRule | None:
    return _BY_KEY.get(shape_iri.rsplit("#", 1)[-1])


def display_name(reference: dict) -> str:
    """Friendly name for a constraint reference from the verifier."""
    rule = rule_for_shape(str(reference.get("id", ""))) or rule_for_name(
        str(reference.get("name", ""))
    )
    if rule is not None:
        return f"“{rule.title}” (mandatory)"
    return f"`{reference.get('name', 'another rule')}`"


def prompt_summary() -> list[dict]:
    """Compact catalog for model prompts."""
    return [
        {"title": rule.title, "group": rule.group, "outcome": rule.outcome, "rule": rule.summary}
        for rule in RULES
    ]


def describe_overlaps(overlaps: list[dict], limit: int = 3) -> str:
    """One paragraph telling a rule author how their rule combines with existing ones."""
    related = [o for o in overlaps if o.get("related")]
    if not related:
        return ""
    names = list(dict.fromkeys(display_name(o["existing"]) for o in related))
    shown = ", ".join(names[:limit]) + (
        f" and {len(names) - limit} more" if len(names) > limit else ""
    )
    if all(o["proposed_effect"] == "deny" for o in related):
        return (
            f"Overlaps with {shown}, which send some of the same actions for review. Where both "
            "apply, this rule's block takes precedence."
        )
    return (
        f"Overlaps with {shown}, which block some of the same actions. Where both apply, the "
        "block takes precedence and this rule's review step is skipped."
    )


def explain_verification_error(diagnostic: dict, message: str) -> str:
    """Turn a verifier rejection into an explanation that names the rules involved."""
    code = diagnostic.get("code")
    if code == "equivalent_constraint" and diagnostic.get("existing"):
        return (
            f"{display_name(diagnostic['existing'])} already does exactly this, so a second "
            "copy would change nothing. Assign or adjust that rule instead."
        )
    if code == "incompatible_requirements" and diagnostic.get("conflicting"):
        names = ", ".join(display_name(item) for item in diagnostic["conflicting"])
        return (
            f"No action could satisfy all of these requirements at once: {names}. Every action "
            "they cover would be blocked. Narrow the new rule so the requirements can't clash."
        )
    if code == "unsupported_expression":
        return (
            f"{message}. Aegis proves every rule's behavior before turning it on, and it can't "
            "verify this pattern yet."
        )
    return message
