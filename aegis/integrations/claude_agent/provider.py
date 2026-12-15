"""Convenience wrapper for wiring Aegis into Claude Agent SDK options."""

from __future__ import annotations

from typing import Any

from aegis_sdk.integrations.claude_agent.provider import AegisClaudeGatewayProvider  # noqa: F401

from aegis.engine import PolicyEngine
from aegis.integrations.claude_agent.hooks import (
    AegisClaudeHooks,
    UserIdResolver,
)


class AegisClaudeProvider:
    """Build Claude Agent SDK options with Aegis governance hooks attached."""

    def __init__(
        self,
        aegis_or_engine: Any,
        *,
        matcher: str | None = None,
        timeout: int = 60,
        user_id_resolver: UserIdResolver | None = None,
    ) -> None:
        self.engine = _resolve_engine(aegis_or_engine)
        self.matcher = matcher
        self.timeout = timeout
        self.hooks = AegisClaudeHooks(self.engine, user_id_resolver=user_id_resolver)

    def get_options(self, **claude_options: Any) -> Any:
        """Return ``ClaudeAgentOptions`` with Aegis hooks prepended.

        ``claude_agent_sdk`` is imported lazily here so importing Aegis does not
        require installing the optional Claude extra.
        """
        try:
            from claude_agent_sdk import ClaudeAgentOptions, HookMatcher
        except ImportError as exc:  # pragma: no cover - message tested via unit fallback
            raise ImportError(
                "claude-agent-sdk is required for AegisClaudeProvider. "
                "Install it with `pip install -e '.[claude-agent]'`."
            ) from exc

        existing_hooks = claude_options.pop("hooks", None) or {}
        merged_hooks = {event: list(matchers) for event, matchers in existing_hooks.items()}

        pre_matcher = self._make_matcher(HookMatcher, self.hooks.pre_tool_use)
        post_matcher = self._make_matcher(HookMatcher, self.hooks.post_tool_use)

        merged_hooks["PreToolUse"] = [pre_matcher, *merged_hooks.get("PreToolUse", [])]
        merged_hooks["PostToolUse"] = [post_matcher, *merged_hooks.get("PostToolUse", [])]

        return ClaudeAgentOptions(hooks=merged_hooks, **claude_options)

    def _make_matcher(self, hook_matcher_type: Any, callback: Any) -> Any:
        kwargs = {"hooks": [callback], "timeout": self.timeout}
        if self.matcher is not None:
            kwargs["matcher"] = self.matcher
        return hook_matcher_type(**kwargs)


def _resolve_engine(aegis_or_engine: Any) -> PolicyEngine:
    if isinstance(aegis_or_engine, PolicyEngine):
        return aegis_or_engine
    engine = getattr(aegis_or_engine, "engine", None)
    if isinstance(engine, PolicyEngine):
        return engine
    raise TypeError("AegisClaudeProvider expects an Aegis instance or PolicyEngine")
