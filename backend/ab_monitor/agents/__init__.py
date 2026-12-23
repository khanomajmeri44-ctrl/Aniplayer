"""Composable building blocks for AniPlayer's persistent discovery agent.

The public HTTP and worker compatibility facade remains
``ab_monitor.services.agent.AgentService``.  This package contains the small,
replaceable components used by that facade so adding a tool or changing the
execution lifecycle does not require extending the legacy service monolith.
"""

from .actions import AgentActionContext, AgentActionRegistry
from .context import AgentRunContext
from .contracts import AgentTool, AgentToolContext, AgentToolRegistry, AgentToolSpec

__all__ = [
    "AgentActionContext",
    "AgentActionRegistry",
    "AgentRunContext",
    "AgentTool",
    "AgentToolContext",
    "AgentToolRegistry",
    "AgentToolSpec",
]
