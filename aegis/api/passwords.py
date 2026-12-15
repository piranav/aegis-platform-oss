"""Password policy shared by owner signup and invitation acceptance.

Mirrors ``dashboard/lib/password-policy.ts``: at least 8 characters with an uppercase letter,
a lowercase letter, a number, and a symbol, and not containing the email's name part.
"""

from __future__ import annotations

import re

MIN_LENGTH = 8
MAX_LENGTH = 128
RULES = (
    (re.compile(r"[A-Z]"), "an uppercase letter"),
    (re.compile(r"[a-z]"), "a lowercase letter"),
    (re.compile(r"[0-9]"), "a number"),
    (re.compile(r"[^A-Za-z0-9\s]"), "a symbol such as ! @ # $ %"),
)


def password_problems(password: str, email: str | None = None) -> list[str]:
    problems = []
    if len(password) < MIN_LENGTH:
        problems.append(f"at least {MIN_LENGTH} characters")
    if len(password) > MAX_LENGTH:
        problems.append(f"at most {MAX_LENGTH} characters")
    problems += [label for pattern, label in RULES if not pattern.search(password)]
    if password != password.strip():
        problems.append("no spaces at the start or end")
    local = (email or "").split("@", 1)[0].lower()
    if len(local) >= 3 and local in password.lower():
        problems.append("not your email address")
    return problems


def password_error(password: str, email: str | None = None) -> str | None:
    problems = password_problems(password, email)
    if not problems:
        return None
    needs = [p for p in problems if not p.startswith(("no ", "not "))]
    forbidden = {
        "no spaces at the start or end": "start or end with a space",
        "not your email address": "contain your email name",
    }
    avoid = [forbidden[p] for p in problems if p in forbidden]
    parts = []
    if needs:
        parts.append(f"needs {', '.join(needs)}")
    if avoid:
        parts.append(f"can't {' or '.join(avoid)}")
    return f"Password {' and '.join(parts)}."
