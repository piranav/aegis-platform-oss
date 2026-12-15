"""Local provider selection must be explicit about paid services."""

import os
from unittest.mock import patch

import pytest

from aegis.classifiers import create_action_classifier
from aegis.classifiers.jev_classifier import JevActionClassifier
from scripts import local_deploy


@pytest.fixture
def configure(tmp_path, monkeypatch):
    monkeypatch.setattr(local_deploy, "STATE", tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "inherited")
    monkeypatch.setenv("TYPESAFE_API_KEY", "inherited")
    monkeypatch.setenv("GEMINI_API_KEY", "inherited")
    monkeypatch.setenv("AEGIS_CLASSIFIER_PROVIDER", "openai")
    (tmp_path / "platform.env").write_text("ANTHROPIC_API_KEY=unrelated")

    def load(contents):
        if contents:
            (tmp_path / "ai.env").write_text(contents)
        return local_deploy.settings()

    return load


def test_no_local_keys(configure):
    env = configure("")
    assert env["AEGIS_CLASSIFIER_PROVIDER"] == "pattern"
    assert not any(
        env.get(key)
        for key in (*local_deploy.MODEL_KEYS.values(), "GEMINI_API_KEY", "TYPESAFE_API_KEY")
    )


def test_jev_only(configure, tmp_path):
    env = configure("TYPESAFE_API_KEY=local\nAEGIS_TYPESAFE_MODEL=jev-1.13.0")
    assert env["AEGIS_CLASSIFIER_PROVIDER"] == "jev"
    assert local_deploy.classifier_summary(env) == "jev (no fallback)"
    assert (tmp_path / "ai.env").stat().st_mode & 0o077 == 0
    assert "TYPESAFE_API_KEY" not in local_deploy.without_ai_settings(env)
    with patch.dict(os.environ, env, clear=True):
        assert isinstance(
            create_action_classifier(env["AEGIS_CLASSIFIER_PROVIDER"]), JevActionClassifier
        )


@pytest.mark.parametrize(
    ("contents", "expected"),
    [
        ("TYPESAFE_API_KEY=x\nOPENAI_API_KEY=y", "jev (OpenAI fallback)"),
        (
            "TYPESAFE_API_KEY=x\nOPENAI_API_KEY=y\nAEGIS_CLASSIFIER_FALLBACK=none",
            "jev (no fallback)",
        ),
        ("TYPESAFE_API_KEY=x\nAEGIS_CLASSIFIER_PROVIDER=pattern", "pattern (local rules)"),
        ("ANTHROPIC_API_KEY=x\nOPENAI_API_KEY=y", "anthropic"),
        ("OPENAI_API_KEY=x\nGOOGLE_API_KEY=y", "openai"),
        ("GOOGLE_API_KEY=x", "gemini"),
    ],
)
def test_selection(configure, contents, expected):
    assert local_deploy.classifier_summary(configure(contents)) == expected


@pytest.mark.parametrize(
    "contents",
    [
        "AEGIS_CLASSIFIER_PROVIDER=jev",
        "AEGIS_CLASSIFIER_PROVIDER=auto",
        "AEGIS_CLASSIFIER_PROVIDER=invalid-value",
        "TYPESAFE_API_KEY=x\nAEGIS_CLASSIFIER_FALLBACK=invalid-value",
    ],
)
def test_invalid_config_stops_before_startup(configure, contents):
    with pytest.raises(RuntimeError, match="ai.env") as error:
        local_deploy.up(configure(contents))
    assert "invalid-value" not in str(error.value)


def test_launcher_passes_keys_only_to_api(configure, monkeypatch, capsys):
    from unittest.mock import Mock

    from aegis.api.settings import ApiSettings

    env = configure("TYPESAFE_API_KEY=private-test-value\nAEGIS_TYPESAFE_MODEL=jev-1.13.0")
    for name in ("prerequisites", "run", "wait_http", "stop_apps", "start"):
        monkeypatch.setattr(local_deploy, name, Mock())
    monkeypatch.setattr(local_deploy.subprocess, "run", Mock())
    local_deploy.up(env)
    api, dashboard = local_deploy.start.call_args_list
    assert api.args[0] == "api"
    with patch.dict(os.environ, api.args[2], clear=True):
        settings = ApiSettings.from_env()
        assert settings.classifier_provider == "jev"
        assert settings.typesafe_api_key == "private-test-value"
        assert settings.typesafe_model == "jev-1.13.0"
    assert "TYPESAFE_API_KEY" not in dashboard.args[2]
    for call in local_deploy.run.call_args_list:
        assert "TYPESAFE_API_KEY" not in call.kwargs["env"]
    output = capsys.readouterr().out
    assert "Action classifier: jev" in output
    assert "private-test-value" not in output
