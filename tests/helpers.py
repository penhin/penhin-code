import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class ToolUseBlock:
    def __init__(self, block_id: str, name: str):
        self.type = "tool_use"
        self.id = block_id
        self.name = name
