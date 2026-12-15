"""Platform-reviewed rule presets for click-and-select IT configuration."""

RULE_CATALOG = {
    "block-destructive": {
        "name": "Block destructive actions",
        "summary": "Prevent agents from deleting or destructively modifying resources.",
        "source": (
            'policy "block-destructive"\n'
            "  when DestructiveAction\n"
            "  then deny\n"
            '  reason "Destructive actions are prohibited in this scope"'
        ),
    },
    "limit-email": {
        "name": "Limit outgoing email",
        "summary": "Allow at most ten email actions per agent per hour.",
        "source": (
            'policy "limit-email"\n'
            "  when EmailAction\n"
            "  limit 10 per 1 hour\n"
            "  then deny\n"
            '  reason "Email limit exceeded"'
        ),
    },
    "block-network": {
        "name": "Block network requests",
        "summary": "Prevent actions classified as network requests.",
        "source": (
            'policy "block-network"\n'
            "  when NetworkRequestAction\n"
            "  then deny\n"
            '  reason "Network requests are prohibited in this scope"'
        ),
    },
}

PLATFORM_PREFIX = "Platform: "


def from_aegis(rule) -> bool:
    """Rules AEGIS provides rather than the organization: the mandatory platform rules and
    published presets. Admins can turn them on or off; nobody rewrites them."""
    if (rule.name or "").startswith(PLATFORM_PREFIX):
        return True
    return any(
        preset["name"] == rule.name and preset["source"] == rule.dsl_source
        for preset in RULE_CATALOG.values()
    )
