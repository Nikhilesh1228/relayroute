from dataclasses import dataclass

from app.schemas.ai import SkillSummary


@dataclass(frozen=True)
class SkillDefinition:
    name: str
    description: str
    allowed_roles: tuple[str, ...]
    allowed_tools: tuple[str, ...]
    hitl_tools: tuple[str, ...]
    guidance: str


SKILLS: dict[str, SkillDefinition] = {
    "delivery-tracking": SkillDefinition(
        name="delivery-tracking",
        description="Track live deliveries, estimate Haversine route ETA, and query SOPs.",
        allowed_roles=("customer", "courier", "dispatcher"),
        allowed_tools=("get_delivery_tracking", "query_delivery_knowledge"),
        hitl_tools=(),
        guidance="Always cite real delivery IDs or verified dispatch policies.",
    ),
    "relay-dispatch": SkillDefinition(
        name="relay-dispatch",
        description="Locate nearby Redis GEO couriers and manage high-risk reassignments.",
        allowed_roles=("courier", "dispatcher"),
        allowed_tools=(
            "find_nearby_couriers",
            "reassign_delivery_courier",
            "cancel_delivery",
        ),
        hitl_tools=("reassign_delivery_courier", "cancel_delivery"),
        guidance="Reassignments and in-transit cancellations require dispatcher HITL approval.",
    ),
    "handoff-ops": SkillDefinition(
        name="handoff-ops",
        description="Inspect open courier relay handoff offers and relay policies.",
        allowed_roles=("courier", "dispatcher"),
        allowed_tools=("list_open_handoffs", "query_delivery_knowledge"),
        hitl_tools=(),
        guidance="Verify expiry and relay limits before recommending handoff acceptance.",
    ),
}


def list_skills() -> list[SkillSummary]:
    return [
        SkillSummary(
            name=skill.name,
            description=skill.description,
            allowed_roles=list(skill.allowed_roles),
            allowed_tools=list(skill.allowed_tools),
            hitl_tools=list(skill.hitl_tools),
        )
        for skill in SKILLS.values()
    ]


def resolve_skill_for_tool(tool_name: str, preferred_skill: str | None = None) -> SkillDefinition:
    if preferred_skill is not None:
        skill = SKILLS.get(preferred_skill)
        if skill is None:
            raise ValueError(f"Unknown skill: {preferred_skill}")
        if tool_name not in skill.allowed_tools:
            raise PermissionError(
                f"Tool '{tool_name}' is not permitted inside skill '{preferred_skill}'"
            )
        return skill

    for skill in SKILLS.values():
        if tool_name in skill.allowed_tools:
            return skill
    raise ValueError(f"No skill owns tool: {tool_name}")
