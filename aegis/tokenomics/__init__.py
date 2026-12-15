"""Tokenomics: which tools, MCP servers, connectors, skills, and subagents drive an
agent's token spend, on which models, and what it costs.

Tools don't spend tokens; model calls do. Attribution assigns each model call's tokens
to the components that caused them (``attribution``), stores per-session totals
(``models``, ``repository``), and prices them at read time (``queries``) so an
organization's price changes apply to history immediately.
"""
