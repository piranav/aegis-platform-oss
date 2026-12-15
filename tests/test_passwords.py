"""Signup and invitation password policy."""

import pytest

from aegis.api.passwords import password_error, password_problems


@pytest.mark.parametrize(
    "password",
    ["Example#2026", "Corr3ct-Horse", "Aa1!aaaa", "long pass Phrase 9!"],
)
def test_strong_passwords_pass(password):
    assert password_problems(password, "ana@example.test") == []


@pytest.mark.parametrize(
    ("password", "missing"),
    [
        ("Aa1!", "at least 8 characters"),
        ("lowercase1!", "an uppercase letter"),
        ("UPPERCASE1!", "a lowercase letter"),
        ("NoNumbers!", "a number"),
        ("NoSymbol123", "a symbol such as ! @ # $ %"),
        (" Spaced1!x ", "no spaces at the start or end"),
        ("ExampleUser#2026", "not your email address"),
    ],
)
def test_weak_passwords_name_what_is_missing(password, missing):
    assert missing in password_problems(password, "exampleuser@example.test")


def test_error_message_lists_everything():
    assert password_error("abc") == (
        "Password needs at least 8 characters, an uppercase letter, a number, "
        "a symbol such as ! @ # $ %."
    )


def test_error_message_for_forbidden_patterns():
    assert password_error("ExampleUser#2026", "exampleuser@example.test") == (
        "Password can't contain your email name."
    )
