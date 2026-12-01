"""Interactive command declarations shared by handlers and the router."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from penhin_code.agent.session import Session


CommandHandler = Callable[[list[str], Session | None], None]


@dataclass(frozen=True)
class CommandSpec:
    name: str
    description: str
    handler: CommandHandler
    description_zh: str = ""
