"""An industry pack: a named bundle (tools, prompt addition, default language) an agent version can run instead of listing tools one by one.

A pack only NAMES tools (the names of `app.agent.tool_registry.TOOL_REGISTRY`); it carries no code. This module imports nothing from the agent,
so models and the registry can use it without a cycle."""

from dataclasses import dataclass, field

RECORDING_TOOL = "create_inquiry"  # the tool that gates recording a request: a pack that records requests needs it, whatever its list says


@dataclass(frozen=True)
class IndustryPack:
    name: str
    display_name: str
    description: str
    tools: list[str]  # what the pack is about (names from TOOL_REGISTRY)
    default_language: str
    system_prompt_addition: str
    inquiry_types: list[str] = field(default_factory=list)  # the kinds of request the pack records
    workflow_trigger: str = "inquiry_created"

    def effective_tools(self) -> list[str]:
        """`tools`, plus the recording tool when the pack records requests: without it the agent could collect a request and never save it."""
        names = list(self.tools)
        if self.inquiry_types and RECORDING_TOOL not in names:
            names.append(RECORDING_TOOL)
        return names
