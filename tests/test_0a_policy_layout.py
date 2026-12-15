"""Task 0A: policy directory layout and discovery."""

from __future__ import annotations

from pathlib import Path


def test_aegis_builtin_contains_expected_packs(policies_dir: Path) -> None:
    builtin = policies_dir / "aegis-builtin"
    assert builtin.is_dir()
    names = {p.name for p in builtin.glob("*.ttl")}
    assert names >= {
        "general.ttl",
        "financial.ttl",
        "healthcare.ttl",
        "code_agents.ttl",
        "cross_sector.ttl",
        "governance_extended.ttl",
    }
    assert (builtin / "README.md").is_file()


def test_custom_dir_exists(policies_dir: Path) -> None:
    custom = policies_dir / "custom"
    assert custom.is_dir()
    assert (custom / ".gitkeep").is_file()


def test_no_orphan_ttl_at_policies_root(policies_dir: Path) -> None:
    """Built-ins and custom overrides live in subfolders (0A layout)."""
    root_ttls = list(policies_dir.glob("*.ttl"))
    assert root_ttls == []


async def test_validator_loads_nested_policy_files(policies_dir: Path, validator) -> None:
    await validator.load()
    ttl_loaded = list(policies_dir.rglob("*.ttl"))
    assert len(ttl_loaded) >= 6
    assert len(validator._shapes_graph) > 50
