"""The registered industry packs, and how a pack changes the agent version that runs it."""

from typing import Any

from app.industry_packs.base import IndustryPack
from app.industry_packs.healthcare.pack import HEALTHCARE_PACK
from app.industry_packs.hospitality.pack import HOSPITALITY_PACK

PACKS: dict[str, IndustryPack] = {}


def register_pack(pack: IndustryPack) -> None:
    PACKS[pack.name] = pack


def get_pack(name: str | None) -> IndustryPack | None:
    return PACKS.get(name) if name else None


def list_packs() -> list[IndustryPack]:
    return list(PACKS.values())


register_pack(HOSPITALITY_PACK)
register_pack(HEALTHCARE_PACK)


# ------------------------------------------------------------------ what a pack does to an agent version
def effective_tool_config(tool_config: dict[str, Any] | None, pack_name: str | None) -> dict[str, Any]:
    """The version's tool configuration with the pack's tools merged into `enabled_tools` (the version's own tools stay). No pack, or an
    unknown one: the configuration unchanged."""
    config = dict(tool_config or {})
    pack = get_pack(pack_name)
    if pack is None:
        return config
    config["enabled_tools"] = list(dict.fromkeys([*(config.get("enabled_tools") or []), *pack.effective_tools()]))
    return config


def effective_instructions(instructions: str, pack_name: str | None) -> str:
    """The version's instructions with the pack's prompt addition after them."""
    pack = get_pack(pack_name)
    if pack is None or not pack.system_prompt_addition.strip():
        return instructions
    return f"{instructions.rstrip()}\n\n{pack.system_prompt_addition.strip()}"


def effective_language_config(language_config: dict[str, Any] | None, pack_name: str | None) -> dict[str, Any]:
    """The version's language configuration; the pack's default language is the primary one when the version names none."""
    config = dict(language_config or {})
    pack = get_pack(pack_name)
    if pack is not None and not config.get("primary"):
        config["primary"] = pack.default_language
    return config
