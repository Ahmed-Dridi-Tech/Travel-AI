"""Industry packs: named bundles of tools, prompt and language that an agent version can run (hospitality, healthcare)."""

from app.industry_packs.base import IndustryPack
from app.industry_packs.registry import get_pack, list_packs, register_pack

__all__ = ["IndustryPack", "get_pack", "list_packs", "register_pack"]
