from __future__ import annotations

import copy
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from ..capabilities.agent import AgentToolRuntime

if TYPE_CHECKING:
    from ..services.scrape_review_dispatch import ScrapeReviewRun

_TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_TOOL_RISKS = frozenset({"low", "medium", "high"})


@dataclass(frozen=True, slots=True)
class AgentToolSpec:
    """Provider-neutral description of one agent research/management tool.

    ``required_permission`` maps the tool to an AniPlayer business permission
    (empty = every agent.use holder may call it).  ``risk`` marks mutation
    tools; ``high`` tools run through the automatic risk reviewer before
    execution and are denied when the reviewer is unavailable.
    """

    name: str
    description: str
    parameters: Mapping[str, Any]
    required_permission: str = ""
    risk: str = "low"
    # Effect classification is server-side metadata, not a tool router. It lets
    # the harness require execution evidence for actions and normalize results.
    effect: str = "read"
    # Internal tools stay executable by other tools (e.g. the deterministic
    # netdisk planner) but are not offered in the model tool schema.
    model_visible: bool = True

    def __post_init__(self) -> None:
        if not _TOOL_NAME.fullmatch(self.name):
            raise ValueError(f"invalid agent tool name: {self.name!r}")
        if not self.description.strip():
            raise ValueError(f"agent tool {self.name!r} needs a description")
        if self.parameters.get("type") != "object":
            raise ValueError(f"agent tool {self.name!r} parameters must be an object schema")
        if self.risk not in _TOOL_RISKS:
            raise ValueError(f"agent tool {self.name!r} has unknown risk: {self.risk!r}")
        if self.effect not in {"read", "mutate", "submit", "approval"}:
            raise ValueError(f"agent tool {self.name!r} has unknown effect: {self.effect!r}")

    def as_function_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": copy.deepcopy(dict(self.parameters)),
            },
        }


@dataclass(slots=True)
class AgentToolContext:
    """Explicit capabilities exposed to tools during a single model loop.

    Tools receive declared research and domain capabilities. The runtime
    interface does not expose a Monitor, legacy module or AuthStore. The
    ``seen`` ledger is the provenance boundary used to reject model-invented
    identifiers when the final answer is assembled.  ``user_id`` scopes the
    per-user read-only tools (watch history); it is empty for anonymous or
    system-driven loops.  ``permissions``/``is_admin`` describe the requesting
    account; the registry hard-gates tools whose spec declares a business
    permission.  Both default to unrestricted for system-driven loops.
    """

    runtime: AgentToolRuntime
    seen: dict[str, set[int]]
    user_id: str = ""
    service: Any = None
    permissions: frozenset[str] | None = None
    is_admin: bool = False
    # Approval-required tools bind pending proposals to the current run and
    # append user-visible approval cards to this run-scoped sink.
    run_id: str = ""
    thread_id: str = ""
    query: str = ""
    approvals: list[dict[str, Any]] | None = None
    # URLs actually returned by this run's web/resource tools. Mutation tools
    # may only accept links from this whitelist, never model-invented URLs.
    seen_urls: set[str] | None = None
    scrape_review: ScrapeReviewRun | None = None


class AgentTool(Protocol):
    spec: AgentToolSpec

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]: ...


class AgentToolRegistry:
    """Ordered, duplicate-safe registry for model-callable research tools."""

    def __init__(self, tools: list[AgentTool] | tuple[AgentTool, ...] = ()) -> None:
        self._tools: dict[str, AgentTool] = {}
        for tool in tools:
            self.register(tool)

    def register(self, tool: AgentTool) -> None:
        name = tool.spec.name
        if name in self._tools:
            raise ValueError(f"duplicate agent tool: {name}")
        self._tools[name] = tool

    def definitions(self) -> list[dict[str, Any]]:
        return [
            tool.spec.as_function_tool()
            for tool in self._tools.values()
            if tool.spec.model_visible
        ]

    def definitions_for(self, permissions: frozenset[str] | None, is_admin: bool) -> list[dict[str, Any]]:
        """Definitions the requesting account may actually call.

        The model should not even see tools outside the user's permission
        scope; the hard gate still lives in ``execute``.  ``None`` permission
        means an unrestricted system-driven loop.  Internal tools
        (``model_visible=False``) stay callable by other tools but are not
        offered to the model.
        """
        return [
            tool.spec.as_function_tool()
            for tool in self._tools.values()
            if tool.spec.model_visible and self._allowed(tool.spec, permissions, is_admin)
        ]

    @staticmethod
    def _allowed(spec: AgentToolSpec, permissions: frozenset[str] | None, is_admin: bool) -> bool:
        if not spec.required_permission or is_admin or permissions is None:
            return True
        return spec.required_permission in permissions

    def spec(self, name: str) -> AgentToolSpec | None:
        tool = self._tools.get(name)
        return tool.spec if tool else None

    def execute(
        self,
        name: str,
        arguments: Mapping[str, Any],
        context: AgentToolContext,
    ) -> dict[str, Any]:
        tool = self._tools.get(name)
        if tool is None:
            return {"ok": False, "error": f"unknown tool {name}"}
        if not self._allowed(tool.spec, context.permissions, context.is_admin):
            return {
                "ok": False,
                "error": f"权限不足：此操作需要 {tool.spec.required_permission} 权限",
                "permission_required": tool.spec.required_permission,
            }
        return tool.execute(arguments, context)

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self._tools)
