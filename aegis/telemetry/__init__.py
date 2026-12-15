"""Session and LLM-call telemetry: what each agent run did, with which models, at what volume.

Layers: ``events`` (ingest wire contract), ``models`` (persistence), ``repository``
(read/write ports and SQLAlchemy adapters), ``ingest`` and ``queries`` (application
services), and ``views`` (API read models).
"""
