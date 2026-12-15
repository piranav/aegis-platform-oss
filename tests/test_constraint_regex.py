"""The verified regex profile agrees with Python's ``re.search``."""

import random
import re

import pytest
import z3

from aegis.kernel.constraint_regex import regex_formula
from aegis.kernel.constraints import ConstraintVerificationError

PATTERNS = [
    # Platform baseline patterns, which use the case-insensitive flag and inner anchors.
    (
        ".*(\\.env($|[/\\\\])|\\.ssh(/|$)|(^|/)secrets/|(^|/)credentials/|\\.pem$"
        "|\\.key($|[/\\\\])).*",
        "i",
    ),
    (
        ".*(rm\\s+[^;]*-rf\\s+/|rm\\s+-rf\\s+/|drop\\s+table|truncate\\s+table|mkfs\\."
        "|dd\\s+if=/dev/zero).*",
        "i",
    ),
    ("^(main|master)$", "i"),
    ("(?i)k[a-c]s", ""),
    ("[^k]", "i"),
    ("[a\\d]x", "i"),
    ("\\w+\\s\\d", ""),
    ("^^a", ""),
    ("a$\n", ""),
    ("$", ""),
    ("x$|^y", ""),
    ("a\\Z", ""),
    ("(^|b)c($|d)", ""),
    ("\\Ak", "i"),
]
ALPHABET = list("aAbcdkKsSxy0 9/._;-\nenvENVmainrtf") + ["K", "ſ", "ı", "İ"]
SAMPLES = ["", "\n", ".env", "x/.ENV", "a/secrets/b", "MAIN", "main\n", "K", "rm -rf /"]


def _matches(pattern: str, flags: str, value: str) -> bool:
    solver = z3.Solver()
    solver.add(regex_formula(z3.StringVal(value), pattern, flags))
    return solver.check() == z3.sat


@pytest.mark.parametrize(("pattern", "flags"), PATTERNS)
def test_translation_agrees_with_python_search(pattern: str, flags: str) -> None:
    compiled = re.compile(pattern, re.IGNORECASE if "i" in flags else 0)
    rng = random.Random(pattern)
    values = SAMPLES + [
        "".join(rng.choice(ALPHABET) for _ in range(rng.randint(0, 8))) for _ in range(60)
    ]
    for value in values:
        assert _matches(pattern, flags, value) == bool(compiled.search(value)), repr(value)


@pytest.mark.parametrize("flags", ["m", "s", "x"])
def test_flags_other_than_ignorecase_are_rejected(flags: str) -> None:
    with pytest.raises(ConstraintVerificationError):
        regex_formula(z3.String("value"), "a", flags)
