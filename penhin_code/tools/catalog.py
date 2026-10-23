"""Immutable tool catalogs used to isolate a runtime's available tools."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

from penhin_code.result import Result


class ToolCategory(Enum):
    readonly = 0
    state = 1
    write = 2
    shell = 3


ToolInput = dict[str, Any]
ToolSchema = dict[str, Any]
ApprovalKey = Callable[[ToolInput], str]
ToolHandler = Callable[..., Result]


@dataclass
class ToolApproval:
    requires_approval: bool = False
    key: ApprovalKey | None = None

    def approval_key(self, tool_name: str, tool_input: ToolInput) -> str:
        if self.key is None:
            return tool_name
        return f"{tool_name}:{self.key(tool_input)}"


@dataclass
class ToolSpec:
    name: str
    description: str
    input_schema: ToolSchema
    category: ToolCategory
    handler: ToolHandler | None
    approval: ToolApproval = field(default_factory=ToolApproval)

def tool_schema(spec: ToolSpec) -> ToolSchema:
    return {
        "name": spec.name,
        "description": spec.description,
        "input_schema": spec.input_schema,
    }


class ToolCatalog:
    """A stable, injectable view of the tools available to one runtime.

    The catalog owns a snapshot of its specs so registering a future plugin cannot
    mutate another running agent's tool surface.
    """

    def __init__(self, specs: Mapping[str, ToolSpec] | Iterable[ToolSpec]) -> None:
        items = specs.items() if isinstance(specs, Mapping) else ((spec.name, spec) for spec in specs)
        catalog: dict[str, ToolSpec] = {}
        for name, spec in items:
            if name != spec.name:
                raise ValueError(f"Tool catalog key {name!r} does not match spec name {spec.name!r}")
            if name in catalog:
                raise ValueError(f"Duplicate tool name: {name}")
            catalog[name] = spec
        self._specs = MappingProxyType(catalog)

    @property
    def specs(self) -> Mapping[str, ToolSpec]:
        return self._specs

    def get(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def schemas(self) -> list[ToolSchema]:
        return [tool_schema(spec) for spec in self._specs.values()]

    def names(self) -> set[str]:
        return set(self._specs)

    def description_lines(self) -> list[str]:
        return [f"- {tool['name']}: {tool['description']}" for tool in self.schemas()]

    def merged(self, *catalogs: ToolCatalog) -> ToolCatalog:
        """Return a new catalog without mutating any running catalog."""
        specs = dict(self._specs)
        for catalog in catalogs:
            duplicates = set(specs) & set(catalog.specs)
            if duplicates:
                raise ValueError(f"Duplicate tool names: {', '.join(sorted(duplicates))}")
            specs.update(catalog.specs)
        return ToolCatalog(specs)
