from penhin.auth.secrets import register_secret
from penhin_code.tools.artifacts import OutputStore
from penhin_code.tools.coding import read
from penhin_code.tools.workspace import Workspace, using_workspace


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
    monkeypatch.setattr("penhin_code.tools.artifacts.MAX_SAVED_OUTPUT_BYTES", 32)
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
