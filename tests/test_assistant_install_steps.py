"""Install steps people copy from the dashboard and invite emails."""

from aegis.kernel.assistants import ASSISTANTS
from aegis.kernel.subscriptions import install_steps, render_steps


def test_claude_code_installs_from_the_terminal_over_https() -> None:
    claude = [s.text for s in ASSISTANTS["claude-code"].steps("aegc_x", "acme/plugins", "dev")]
    # GitHub shorthand would make Claude Code try SSH first; the HTTPS URL always works.
    assert claude[0] == "claude plugin marketplace add https://github.com/acme/plugins.git#dev"
    assert claude[1] == "claude plugin install aegis@aegis"
    local = ASSISTANTS["claude-code"].steps("aegc_x", "/srv/aegis-sdk", "")
    assert local[0].text == "claude plugin marketplace add /srv/aegis-sdk"


def test_emailed_steps_put_each_command_alone_on_its_line() -> None:
    settings = type("S", (), {"plugin_marketplace": "acme/plugins", "plugin_marketplace_ref": ""})
    for tool in ("claude-code", "codex"):
        steps = install_steps(tool, "aegc_x", settings)
        lines = render_steps(tool, steps)
        commands = [line for line in lines if line and not line[0].isdigit()]
        # Copying a command line yields exactly the command: no indentation, no notes.
        assert commands == [step.text for step in steps]
