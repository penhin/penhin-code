"""Offline providers shared by coding-host integration tests."""

import json

from penhin.models import LLMResponse, LLMUsage


def call(name, arguments, identifier="call-1"):
    return [{"type": "tool_use", "id": identifier, "name": name, "input": arguments}]


def text(value="done"):
    return [{"type": "text", "text": value}]


class Provider:
    retry_errors = ()

    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def create_message(self, request):
        self.requests.append(request)
        try:
            content = next(self.responses)
        except StopIteration:
            # asyncio cannot deliver StopIteration from a model worker to its caller.
            raise AssertionError(f"No scripted model response for request {len(self.requests)}") from None
        if callable(content):
            content = content(request)
        return LLMResponse(
            content,
            "tool_use" if any(b["type"] == "tool_use" for b in content) else "end_turn",
            LLMUsage(),
        )

    def stream_message(self, request, callback):
        response = self.create_message(request)
        for block in response.content:
            if block["type"] == "text":
                callback(block["text"])
        return response


def display_session(provider="deepseek", model="deepseek-v4-flash", window=200_000):
    from penhin import ModelClient, Session as CoreSession
    from penhin_code.agent.session import Session

    client = ModelClient(Provider(), model, provider_id=provider, context_window=window)
    return Session(CoreSession(), client)


def results(session):
    return [
        json.loads(block["content"])
        for message in session.messages
        if isinstance(message["content"], list)
        for block in message["content"]
        if block.get("type") == "tool_result"
    ]


def submission(summary, identifier="submit"):
    return call("submit_report", {"summary": summary}, identifier)


def delivered(summary, identifier="submit"):
    return submission(summary, identifier), text(summary)
