"""Terminal adapter for Agent events and correlated input requests."""
from penhin_code.cli import ui
from penhin import InterruptedTool
from penhin_code.cli.tool_preview import terminal_text


def report_text(summary):
    lines = [f"Task: {summary.get('status', 'unknown')}"]
    if summary.get("save_error"):
        lines.append(f"Report could not be saved: {summary['save_error']}")
    for item in summary.get("changes", []):
        existing = " (already modified before this task)" if item["preexisting_change"] else ""
        lines.append(f"{item['operation']}: {item['path']}{existing}")
    for item in summary.get("commands", []):
        status = "cancelled" if item["cancelled"] else "timeout" if item["timeout"] else f"exit {item['returncode']}"
        lines.append(f"Command [{status}]: {item['command']}")
        for channel, output in zip(("stdout", "stderr"), item.get("outputs", [])):
            if output["bytes"]:
                suffix = " (saved prefix reached 32 MiB limit)" if output["storage_truncated"] else ""
                lines.append(f"  {channel}: {output['output']}{suffix}")
    for output in summary.get("outputs", []):
        lines.append(f"Saved result: {output['output']} ({output['saved_bytes']} bytes retained)")
    for item in summary.get("failures", []):
        lines.append(f"Tool failure: {item['tool']} — {item['error']}")
    usage = summary.get("usage", [])
    if usage:
        lines.append(f"Model usage: {sum(item['input_tokens'] for item in usage)} input / "
                     f"{sum(item['output_tokens'] for item in usage)} output tokens")
    return terminal_text("\n".join(lines))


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
        elif kind == 'tool_output':
            ui.append_tool_output(self._cards.get(payload['call_id']), payload['text'])
        elif kind == 'context_compacted':
            ui.print_info(f"Context compacted: ~{payload['before_tokens']} → ~{payload['after_tokens']} tokens")
        elif kind == 'run_summary':
            for card in self._cards.values():
                ui.finish_tool_call(card, ok=False)
            self._cards.clear()
            ui.print_info(report_text(payload['summary']))

    def answer(self, request) -> str:
        if request.kind == 'text':
            return ui.prompt_text(request.message)
        if request.kind == 'tool_approval':
            return ui.prompt_select(terminal_text(request.message), request.options, group_by_prefix=False)
        return ui.prompt_plan_choice(request.message, request.options)


def drive_runner(runner, query: str | None = None, *, adapter=None):
    """Interactive hosts answer requests; headless hosts use Runner directly."""
    adapter = adapter or TerminalAgentAdapter()
    pending = runner.input_request
    if runner.recovery_info() is not None:
        ui.print_info("A tool's result needs verification. Use /recover to inspect it and record the observed result.")
        return None
    try:
        state = runner.resume(pending.id, query) if pending is not None and query is not None else runner.run(query)
    except InterruptedTool:
        ui.print_info("A tool's result needs verification. Use /recover before continuing.")
        return None
    while (request := runner.input_request) is not None:
        try:
            reply = adapter.answer(request)
        except (EOFError, KeyboardInterrupt):
            return state
        state = runner.resume(request.id, reply)
    if state.status in {"limit", "cancelled"}:
        command = "/recover" if runner.recovery_info() else "/continue"
        ui.print_info(f"Run {state.status}; use {command}")
    return state
