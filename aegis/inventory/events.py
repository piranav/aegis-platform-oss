"""Wire contract for agent inventory reports.

Two report shapes reach the gateway:

- A **manifest** (``PUT /v1/inventory/manifest``) is a snapshot of what an agent is
  configured with, as a component tree. It replaces the previous manifest for the same
  ``scope``, so removing a tool from an agent removes its declaration.
- **Usage** (``POST /v1/inventory/usage``) reports components the runtime used that
  Aegis does not already observe through ``/v1/evaluate`` (MCP tools without
  guardrails, hosted connector calls, handoffs). Items are validated one at a time so
  one bad item never discards the batch.

Manifests describe configuration, which is where credentials tend to live, so the
contract has no field that could carry one: no env, no headers, no arguments, and
locators are reduced to scheme, host, and path on the server even if a client sends more.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any
from urllib.parse import urlsplit, urlunsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
)

from aegis.inventory.components import (
    MAX_NAME_CHARS,
    ComponentKind,
    ComponentPath,
    InvalidComponentPathError,
    PathSegment,
)

MAX_MANIFEST_COMPONENTS = 2000
MAX_USAGE_ITEMS = 500
MAX_USES_PER_ITEM = 1_000_000
MAX_DESCRIPTION_CHARS = 1000
MAX_LOCATOR_CHARS = 512
MAX_ATTRIBUTES = 16
MAX_ATTRIBUTE_VALUE_CHARS = 256

Label = Annotated[str, Field(min_length=1, max_length=128)]
Name = Annotated[str, Field(min_length=1, max_length=MAX_NAME_CHARS)]
AttributeValue = str | int | float | bool | None


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _truncate(limit: int):
    def truncate(value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value if len(value) <= limit else value[: limit - 1] + "…"

    return truncate


def sanitize_locator(value: str | None) -> str | None:
    """Reduce where a component runs to something safe to store and display.

    URLs keep scheme, host, port, and path; credentials, query strings, and fragments
    are dropped because that is where tokens appear. Anything else is treated as a
    command and reduced to its executable name, since arguments can carry secrets.
    """

    if value is None or not value.strip():
        return None
    value = value.strip()
    parts = urlsplit(value)
    if parts.scheme and parts.netloc:
        host = parts.hostname or ""
        netloc = f"{host}:{parts.port}" if parts.port else host
        cleaned = urlunsplit((parts.scheme.lower(), netloc, parts.path, "", ""))
    else:
        executable = value.split()[0]
        cleaned = executable.rstrip("/").rsplit("/", 1)[-1] or executable
    return cleaned[:MAX_LOCATOR_CHARS]


def _check_attributes(value: dict[str, AttributeValue]) -> dict[str, AttributeValue]:
    if len(value) > MAX_ATTRIBUTES:
        raise ValueError(f"at most {MAX_ATTRIBUTES} attributes are allowed")
    for key, item in value.items():
        if not key or len(key) > 64:
            raise ValueError("attribute keys must be 1-64 characters")
        if isinstance(item, str) and len(item) > MAX_ATTRIBUTE_VALUE_CHARS:
            raise ValueError(f"attribute {key!r} exceeds {MAX_ATTRIBUTE_VALUE_CHARS} characters")
    return value


Timestamp = Annotated[datetime, AfterValidator(_as_utc)]
Description = Annotated[str | None, AfterValidator(_truncate(MAX_DESCRIPTION_CHARS))]
Locator = Annotated[str | None, AfterValidator(sanitize_locator)]
Attributes = Annotated[dict[str, AttributeValue], AfterValidator(_check_attributes)]


class ComponentNode(BaseModel):
    """One declared component and the components it contains."""

    # Newer SDKs may add fields; ignoring them keeps older gateways compatible.
    model_config = ConfigDict(extra="ignore")

    kind: ComponentKind
    name: Name
    description: Description = None
    version: Label | None = None
    provider: Label | None = Field(default=None, description="Vendor, e.g. openai or github")
    transport: Label | None = Field(default=None, description="stdio, http, sse, hosted, ...")
    locator: Locator = Field(default=None, description="Where it runs: a URL or executable")
    fingerprint: Annotated[str, Field(max_length=128)] | None = Field(
        default=None, description="Client hash of the definition (schema, instructions)"
    )
    attributes: Attributes = Field(default_factory=dict)
    children: list[ComponentNode] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value


class ManifestRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    scope: Annotated[str, Field(min_length=1, max_length=128)] = Field(
        default="runtime",
        description=(
            "Which configuration this snapshot covers. A manifest only replaces earlier "
            "declarations from the same scope, so a coding assistant can report each "
            "project separately without one project's manifest undeclaring another's."
        ),
    )
    framework: Label | None = None
    components: list[ComponentNode] = Field(default_factory=list)


@dataclass(frozen=True)
class DeclaredComponent:
    """A manifest node flattened to its path, with a hash of its declared configuration."""

    path: ComponentPath
    node: ComponentNode
    config_hash: str

    def details(self) -> dict[str, Any]:
        """Agent-specific configuration kept on the dependency edge."""

        detail = {
            "version": self.node.version,
            "transport": self.node.transport,
            "locator": self.node.locator,
            **({"attributes": self.node.attributes} if self.node.attributes else {}),
        }
        return {key: value for key, value in detail.items() if value is not None}


class InvalidManifestError(ValueError):
    """Raised when a manifest is structurally invalid; the whole snapshot is refused."""


def flatten_manifest(manifest: ManifestRequest) -> list[DeclaredComponent]:
    """Flatten the tree, parents first, rejecting invalid nesting or oversized snapshots.

    Each node's config hash covers its own declaration and its children's hashes, so a
    change to any tool definition also changes the hash of the server that provides it:
    the dashboard can flag "this MCP server's tools changed" at the server level.
    """

    flattened: dict[str, DeclaredComponent] = {}

    def visit(node: ComponentNode, parent: ComponentPath | None) -> str:
        try:
            path = (
                parent.child(node.kind, node.name)
                if parent
                else ComponentPath((PathSegment(node.kind, node.name),))
            )
        except InvalidComponentPathError as exc:
            raise InvalidManifestError(f"{node.kind} {node.name!r}: {exc}") from exc
        child_hashes = sorted(visit(child, path) for child in node.children)
        config_hash = _config_hash(node, child_hashes)
        if len(flattened) >= MAX_MANIFEST_COMPONENTS and path.identity not in flattened:
            raise InvalidManifestError(
                f"manifests are limited to {MAX_MANIFEST_COMPONENTS} components"
            )
        # Duplicate declarations of one path merge; the last one's metadata wins.
        flattened[path.identity] = DeclaredComponent(path, node, config_hash)
        return config_hash

    for root in manifest.components:
        visit(root, None)
    return sorted(flattened.values(), key=lambda declared: declared.path.depth)


def _config_hash(node: ComponentNode, child_hashes: Sequence[str]) -> str:
    canonical = json.dumps(
        {
            "description": node.description,
            "version": node.version,
            "provider": node.provider,
            "transport": node.transport,
            "locator": node.locator,
            "fingerprint": node.fingerprint,
            "attributes": node.attributes,
            "children": list(child_hashes),
        },
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


class ManifestResult(BaseModel):
    declared: int = Field(description="Components in the snapshot, including ancestors")
    changed: int = Field(description="Declarations whose configuration changed")
    undeclared: int = Field(description="Earlier declarations in this scope now removed")


# ---------------------------------------------------------------------------- usage


class _Segment(BaseModel):
    kind: ComponentKind
    name: Name


class UsageItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    component: Annotated[list[_Segment], Field(min_length=1)]
    count: Annotated[int, Field(ge=1, le=MAX_USES_PER_ITEM)] = 1
    occurred_at: Timestamp

    def path(self) -> ComponentPath:
        return ComponentPath(tuple(PathSegment(s.kind, s.name.strip()) for s in self.component))


class UsageBatchRequest(BaseModel):
    usages: list[dict[str, Any]] = Field(min_length=1, max_length=MAX_USAGE_ITEMS)


class RejectedUsage(BaseModel):
    index: int
    reason: str


class UsageResult(BaseModel):
    accepted: int
    rejected: list[RejectedUsage] = Field(default_factory=list)


@dataclass(frozen=True)
class Usage:
    """A validated observation: ``count`` uses of ``path`` up to ``occurred_at``."""

    path: ComponentPath
    count: int
    occurred_at: datetime


_USAGE_ADAPTER = TypeAdapter(UsageItem)


def parse_usages(raw: Sequence[Mapping[str, Any]]) -> tuple[list[Usage], list[RejectedUsage]]:
    usages: list[Usage] = []
    rejected: list[RejectedUsage] = []
    for index, item in enumerate(raw):
        try:
            parsed = _USAGE_ADAPTER.validate_python(item)
            usages.append(Usage(parsed.path(), parsed.count, parsed.occurred_at))
        except ValidationError as exc:
            error = exc.errors(include_url=False, include_input=False)[0]
            location = ".".join(str(part) for part in error["loc"])
            rejected.append(RejectedUsage(index=index, reason=f"{location}: {error['msg']}"))
        except InvalidComponentPathError as exc:
            rejected.append(RejectedUsage(index=index, reason=f"component: {exc}"))
    return usages, rejected
