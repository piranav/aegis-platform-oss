"""Agent inventory: the components each agent is built from and depends on at runtime.

An agent's bill of materials is a forest of components (models, tools, MCP servers,
connectors, skills, plugins, subagents) linked to the agent by a dependency edge that
records two independent facts: whether the agent *declares* the component (its
manifest) and whether it was *observed* using it (governed tool calls, model calls,
and SDK usage reports). Comparing the two is the point: declared-but-unused components
are excess privilege, used-but-undeclared ones are shadow dependencies.

Layers mirror ``aegis.telemetry``: ``components`` (domain identity), ``events`` (wire
contract), ``resolution`` (tool call -> components), ``models`` (persistence),
``repository`` (ports and SQLAlchemy adapters), ``service`` and ``queries``
(application services), and ``views`` (API read models).
"""
