"""Terminal adapter for Agent events and correlated input requests."""
from penhin_code.cli import ui


class TerminalAgentAdapter:
    def __init__(self) -> None:
        self._stream = None
        self._cards = {}

    def emit(self, kind: str, **payload) -> None:
        if kind == 'assistant_started':
            self._stream = ui.start_assistant_message()
        elif kind == 'text_delta':
            self._stream.write(payload['text'])
        elif kind == 'assistant_finished':
            ui.finish_stream(self._stream, tokens=payload.get('tokens'))
            self._stream = None
        elif kind == 'tool_started':
            call = payload['call']
            if call.tool_use_id not in self._cards:
                self._cards[call.tool_use_id] = ui.start_tool_call(call.tool_name, call.tool_input)
        elif kind == 'tool_finished':
            card = self._cards.pop(payload['call'].tool_use_id, None)
            ui.finish_tool_call(card, ok=payload['ok'])

    def answer(self, request) -> str:
        if request.kind == 'text':
            return ui.prompt_text(request.message)
        if request.kind == 'tool_approval':
            return ui.prompt_select(request.message, request.options, group_by_prefix=False)
        return ui.prompt_plan_choice(request.message, request.options)


def drive_runner(runner, query: str | None = None, *, adapter=None):
    """Interactive hosts answer requests; headless hosts use Runner directly."""
    adapter = adapter or TerminalAgentAdapter()
    pending = runner.input_request
    state = runner.resume(pending.id, query) if pending is not None and query is not None else runner.run(query)
    while (request := runner.input_request) is not None:
        try:
            reply = adapter.answer(request)
        except (EOFError, KeyboardInterrupt):
            return state
        state = runner.resume(request.id, reply)
    if state.status in {"limit", "cancelled"}:
        ui.print_info(f"Run {state.status}; resume this session to continue")
    return state
