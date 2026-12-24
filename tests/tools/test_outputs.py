from penhin.auth.secrets import register_secret
from penhin_code.tools.outputs import OutputStore
from penhin_code.tools.files import read
from penhin_code.tools.workspace import Workspace, using_workspace


def test_short_readiness_log_is_visible_while_stream_is_still_open(tmp_path, monkeypatch):
    from penhin_code.tools import outputs

    monkeypatch.setattr(outputs, "registered_secrets", lambda: ("long-synthetic-credential-for-stream-test",))
    seen = []
    store = outputs.OutputStore(tmp_path)
    with store.stream(seen.append) as stream:
        stream.write(b"ready 12345\n")
        assert stream.text == "ready 12345\n"
        assert seen == ["ready 12345\n"]
        assert store.read(stream.reference).message == "ready 12345\n"


def test_stream_keeps_only_potential_secret_prefix_until_next_chunk(tmp_path, monkeypatch):
    from penhin_code.tools import outputs

    secret = "synthetic-secret-value"
    monkeypatch.setattr(outputs, "registered_secrets", lambda: (secret,))
    store = outputs.OutputStore(tmp_path)
    with store.stream() as stream:
        stream.write(b"ready\nsynthetic-")
        assert stream.text == "ready\n"
        stream.write(b"secret-value\nhealthy\n")
        assert stream.text == "ready\n<redacted>\nhealthy\n"


def test_redaction_is_independent_of_chunk_split_with_overlapping_secrets(tmp_path, monkeypatch):
    from penhin_code.tools import outputs

    secrets = ("synthetic-token-long", "synthetic-token", "token-long-suffix")
    monkeypatch.setattr(outputs, "registered_secrets", lambda: secrets)
    original = "就绪\nsynthetic-token-long / synthetic-token / token-long-suffix\n"
    expected = original
    for secret in sorted(secrets, key=len, reverse=True):
        expected = expected.replace(secret, "<redacted>")
    raw = original.encode()
    store = outputs.OutputStore(tmp_path)
    for cut in range(1, len(raw)):
        with store.stream() as stream:
            stream.write(raw[:cut])
            assert not any(secret in stream.text for secret in secrets)
            stream.write(raw[cut:])
        assert stream.text == expected


def test_stream_redacts_chunk_boundaries_without_losing_unicode(tmp_path):
    secret = "a-unique-output-secret"
    register_secret(secret)
    shown = []
    store = OutputStore(tmp_path)
    original = "开始\n" + secret + "\n" + "结束" * 10
    with store.stream(shown.append) as output:
        for byte in original.encode():
            output.write(bytes([byte]))
    expected = original.replace(secret, "<redacted>")
    assert output.text == expected
    assert "".join(shown) == expected
    chunks, offset = [], 0
    while True:
        result = store.read(output.reference, offset=offset, limit=5)
        assert result.ok
        chunks.append(result.message)
        offset = result.data["next_offset"]
        if offset is None:
            break
    assert "".join(chunks) == expected


def test_saved_output_limit_is_explicit_and_tail_remains_available(
    tmp_path, monkeypatch
):
    monkeypatch.setattr("penhin_code.tools.outputs.MAX_SAVED_OUTPUT_BYTES", 32)
    store = OutputStore(tmp_path)
    with store.stream() as output:
        output.write(b"a" * 30)
        output.write("你好".encode())
        output.write(b"last")
    assert output.details()["storage_truncated"]
    assert output.text.endswith("last")
    assert store.read(output.reference).message == "a" * 30
    assert not store.read("output:../../outside").ok


def test_read_tool_can_continue_saved_output_after_reopening_workspace(tmp_path):
    first = Workspace(tmp_path)
    reference = first.outputs.save("hello world")["output"]
    with using_workspace(Workspace(tmp_path)):
        result = read.handler(reference, limit=5)
        assert result.value["message"] == "hello"
        assert result.value["data"]["next_offset"] == 6
        assert read.handler(reference, offset=6).value["message"] == " world"
