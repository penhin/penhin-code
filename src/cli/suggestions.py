"""Terminal display lifetime and compatibility exports for editor suggestions."""

from penhin_code.interaction import opening_prompt
from penhin_code.suggestions import EditorHints as WorkspaceHints
from penhin_code.suggestions import SuggestionPolicy, Suggestions

__all__ = ["EditorHints", "SuggestionPolicy", "Suggestions", "opening_prompt"]


class EditorHints(WorkspaceHints):
    """A hint belongs to one idle draft. Typing or switching invalidates late replies."""

    def __init__(self):
        super().__init__()
        self.clear()

    def clear(self):
        self.ticket = object()
        self.prompt = self.reminder = ""
        self.expanded = self.opening = False

    def dismiss_prompt(self, *, accepted=False):
        if self.prompt and not self.opening:
            if accepted:
                self.policy.accepted()
            else:
                self.policy.ignored()
        self.ticket = object()
        self.prompt = ""

    def feedback(self, action, language):
        text = self.reminder_feedback(self.reminder, action, language)
        self.reminder, self.expanded = "", False
        return text
