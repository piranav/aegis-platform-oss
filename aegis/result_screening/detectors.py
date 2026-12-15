"""Deterministic detectors for credentials and structured personal identifiers.

Each rule is a pattern plus an optional validator, so the table is the single place to
add a detector. Validators carry the precision: a 16-digit number is only a card number
if it passes the Luhn check, an SSN-shaped string is rejected if its area number was
never issued. Rules aim for high precision; recall for fuzzy categories (names, health
information in prose) is the semantic layer's job.

Findings never carry the matched value, only a masked preview, so screening results
can be audited without storing the secret they found.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum


class Sensitivity(StrEnum):
    CREDENTIAL = "credential"
    PII = "pii"


@dataclass(frozen=True)
class Rule:
    category: str
    sensitivity: Sensitivity
    pattern: re.Pattern[str]
    validate: Callable[[str], bool] | None = None
    # Group holding the sensitive value when the pattern also matches context
    # (e.g. ``password = <value>``); 0 means the whole match.
    group: int = 0


@dataclass(frozen=True)
class Finding:
    category: str
    sensitivity: Sensitivity
    start: int
    end: int
    preview: str


# ------------------------------------------------------------------------- validators


def _luhn(value: str) -> bool:
    digits = [int(c) for c in value if c.isdigit()]
    if not 13 <= len(digits) <= 19 or len(set(digits)) == 1:
        return False
    total = 0
    for index, digit in enumerate(reversed(digits)):
        if index % 2:
            digit *= 2
            digit = digit - 9 if digit > 9 else digit
        total += digit
    return total % 10 == 0


def _ssn(value: str) -> bool:
    area, group, serial = value.split("-")
    if area in {"000", "666"} or area.startswith("9") or group == "00" or serial == "0000":
        return False
    # Widely published placeholder numbers are examples, not people.
    return value not in {"078-05-1120", "219-09-9999", "123-45-6789"}


def _iban(value: str) -> bool:
    compact = value.replace(" ", "").upper()
    if not 15 <= len(compact) <= 34:
        return False
    rearranged = compact[4:] + compact[:4]
    numeric = "".join(str(int(c, 36)) for c in rearranged)
    return int(numeric) % 97 == 1


_PLACEHOLDER = re.compile(
    r"^(?:x+|\*+|<[^>]*>|\$\{[^}]*\}|\{\{[^}]*\}\}|changeme|password|secret|redacted|null|none|"
    r"your[_-]?\w*|example\w*|dummy\w*|test\w*|\.{3,})$",
    re.IGNORECASE,
)


_REFERENCE_PREFIXES = ("os.", "process.", "env.", "settings.", "config.", "$", "%")


def _real_secret(value: str) -> bool:
    """Assignments like ``password=***`` or ``token=${TOKEN}`` are not leaks."""

    value = value.strip().strip("'\"")
    if len(value) < 6 or _PLACEHOLDER.match(value):
        return False
    # Code that reads a secret from somewhere (os.environ[...], getenv(...), $VAR) is a
    # reference to the secret, not the secret.
    return not (value.startswith(_REFERENCE_PREFIXES) or any(c in value for c in "()[]{}"))


def _not_example_email(value: str) -> bool:
    domain = value.rsplit("@", 1)[-1].lower()
    return not (
        domain in {"example.com", "example.org", "example.net"}
        or domain.endswith((".example", ".test", ".invalid", ".localhost"))
    )


# ------------------------------------------------------------------------------ rules

RULES: tuple[Rule, ...] = (
    # Credentials: vendor key formats with distinctive prefixes.
    Rule(
        "aws_access_key",
        Sensitivity.CREDENTIAL,
        re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
        # AWS documentation keys (AKIAIOSFODNN7EXAMPLE) are deliberately invalid.
        validate=lambda value: not value.endswith("EXAMPLE"),
    ),
    Rule(
        "github_token",
        Sensitivity.CREDENTIAL,
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})\b"),
    ),
    Rule(
        "anthropic_api_key",
        Sensitivity.CREDENTIAL,
        re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}"),
    ),
    Rule(
        "openai_api_key",
        Sensitivity.CREDENTIAL,
        re.compile(r"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{32,}"),
    ),
    Rule(
        "stripe_secret_key",
        Sensitivity.CREDENTIAL,
        re.compile(r"\b(?:sk|rk)_live_[A-Za-z0-9]{20,}\b"),
    ),
    Rule("slack_token", Sensitivity.CREDENTIAL, re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    Rule("google_api_key", Sensitivity.CREDENTIAL, re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    Rule(
        "private_key",
        Sensitivity.CREDENTIAL,
        re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"),
    ),
    Rule(
        "jwt",
        Sensitivity.CREDENTIAL,
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    ),
    Rule(
        "connection_string_password",
        Sensitivity.CREDENTIAL,
        re.compile(r"\b[a-z][a-z0-9+.-]{1,20}://[^\s:/@]+:([^\s@/]+)@[^\s/]+", re.IGNORECASE),
        validate=_real_secret,
        group=1,
    ),
    Rule(
        "bearer_token",
        Sensitivity.CREDENTIAL,
        re.compile(r"\bBearer\s+([A-Za-z0-9._~+/=-]{20,})"),
        validate=_real_secret,
        group=1,
    ),
    Rule(
        "password_assignment",
        Sensitivity.CREDENTIAL,
        re.compile(
            r"(?i)\b(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|client[_-]?secret)"
            r"[\"']?\s*[:=]\s*[\"']?([^\s\"',;]{6,})"
        ),
        validate=_real_secret,
        group=1,
    ),
    # Personal identifiers with structure (and checksums where the format has one).
    Rule(
        "ssn",
        Sensitivity.PII,
        re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
        validate=_ssn,
    ),
    Rule(
        "credit_card",
        Sensitivity.PII,
        re.compile(r"\b(?:\d[ -]?){12,18}\d\b"),
        validate=_luhn,
    ),
    Rule(
        "iban",
        Sensitivity.PII,
        re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b"),
        validate=_iban,
    ),
    Rule(
        "email",
        Sensitivity.PII,
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        validate=_not_example_email,
    ),
    Rule(
        "phone",
        Sensitivity.PII,
        re.compile(r"(?<![\w-])(?:\+\d{1,3}[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?![\w-])"),
    ),
)

# Overlapping matches are resolved in rule order: a key inside a connection string is
# reported once, as the more specific rule above it.
MAX_SCAN_CHARS = 1_000_000


def scan(text: str, rules: Iterable[Rule] = RULES) -> list[Finding]:
    """Return non-overlapping findings in ``text``, most specific rule first."""

    text = text[:MAX_SCAN_CHARS]
    findings: list[Finding] = []
    taken: list[tuple[int, int]] = []
    for rule in rules:
        for match in rule.pattern.finditer(text):
            start, end = match.span()
            if any(start < b and a < end for a, b in taken):
                continue
            value = match.group(rule.group) or ""
            if rule.validate is not None and not rule.validate(value):
                continue
            taken.append((start, end))
            findings.append(Finding(rule.category, rule.sensitivity, start, end, mask(value)))
    return sorted(findings, key=lambda finding: finding.start)


def mask(value: str) -> str:
    """Enough to recognise a value in an investigation, never enough to use it."""

    value = value.strip()
    if len(value) <= 8:
        return "•" * len(value)
    return f"{value[:4]}{'•' * min(len(value) - 6, 12)}{value[-2:]}"
