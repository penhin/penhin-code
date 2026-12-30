"""Exercise opt-in suggestions through the retained host's actual control pipe."""

import pytest
import test_live

exchange = test_live.exchange


@pytest.fixture(autouse=True)
def offline_editor(monkeypatch):
    fixture = test_live.LIVE_OFFLINE.replace("Offline.stream_message = collaboration", '''
Offline.stream_message = collaboration
def suggest(self, request):
    assert not request.tools and not request.continuation
    assert request.max_tokens == 512
    data = json.loads(request.messages[0]["content"])
    assert "check setup" in data["transcript"] and "private" not in data["transcript"]
    assert '"prompt"' in data["question"] and '"reminder"' in data["question"]
    reply = json.dumps({"prompt": "Check other hosts?", "reminder": "Linux only."})
    return LLMResponse([dict(type="text", text=reply)], "end_turn", LLMUsage(29, 7))
Offline.create_message = suggest
''')
    monkeypatch.setattr(test_live, "LIVE_OFFLINE", fixture)


def test_paid_editor_action_is_bounded_to_one_authorized_live_checkpoint(exchange):
    saved = exchange("chat", mode="solo", action={"op": "run", "text": "check setup"})
    revision = saved["revision"]
    settings = {
        "mode": "solo", "session": saved["session"], "language": "en", "expected_revision": revision,
        "provider": "openai", "model": "offline", "follow_up": True, "reminders": True,
    }
    for invalid in (
        {"follow_up": False, "reminders": False}, {"follow_up": 1},
        {"expected_revision": revision - 1}, {"draft": "private"},
    ):
        exchange("editor", error=True, **{**settings, **invalid})
    result = exchange("editor", **settings)
    assert result["revision"] == revision and result["session"] == saved["session"]
    assert result["prompt"] == "Check other hosts?" and "Linux only." in result["quote"]
    assert result["tokens"] == 36 and result["metered"] == result["calls"] == 1
    repeat = exchange("editor", **settings)
    assert not repeat["requested"] and repeat["calls"] == 1
    after = exchange("chat", mode="solo", action={"op": "read", "session": saved["session"]})
    assert after["turns"] == saved["turns"] and after["revision"] == revision
