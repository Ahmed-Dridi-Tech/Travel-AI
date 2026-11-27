"""The industry packs that exist, so a dashboard can offer them when an agent version is created. Public: no organization, no account, nothing
secret (the prompt a pack adds to an agent is not part of the answer)."""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from app.agent.tool_registry import TOOL_REGISTRY
from app.industry_packs.registry import get_pack, list_packs

router = APIRouter(prefix="/industry-packs", tags=["industry-packs"])


class PackTool(BaseModel):
    name: str
    description: str
    side_effect: str


class PackOut(BaseModel):
    name: str
    display_name: str
    description: str
    tools: list[str]  # what the pack is about
    effective_tools: list[str]  # what an agent running it can use (the recording tool is added when the pack records requests)
    default_language: str
    inquiry_types: list[str]
    workflow_trigger: str


class PackDetail(PackOut):
    tool_details: list[PackTool]


def _out(pack) -> PackOut:  # type: ignore[no-untyped-def]
    return PackOut(
        name=pack.name, display_name=pack.display_name, description=pack.description, tools=list(pack.tools), effective_tools=pack.effective_tools(),
        default_language=pack.default_language, inquiry_types=list(pack.inquiry_types), workflow_trigger=pack.workflow_trigger,
    )


@router.get("", response_model=list[PackOut])
async def list_industry_packs() -> list[PackOut]:
    return [_out(p) for p in list_packs()]


@router.get("/{name}", response_model=PackDetail)
async def get_industry_pack(name: str) -> PackDetail:
    pack = get_pack(name)
    if pack is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown industry pack")
    details = [
        PackTool(name=t.name, description=t.description, side_effect=t.side_effect) for t in (TOOL_REGISTRY.get(n) for n in pack.effective_tools()) if t is not None
    ]
    return PackDetail(**_out(pack).model_dump(), tool_details=details)
