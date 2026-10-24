from tests.helpers import text


def test_compaction_uses_core_store_and_preserves_history(make_runner):
    runner, provider = make_runner(
        text("x" * 5000), text("y" * 5000), text("z" * 5000), text("Short summary")
    )
    for query in ("first", "second", "third"):
        runner.run(query)
    revision = runner.session.revision
    original = runner.session.messages
    runner.compact("Preserve API decisions")
    assert len(str(runner.session.messages)) < len(str(original))
    assert "Short summary" in runner.session.messages[0]["content"]
    assert (
        runner.session.core.store.load(runner.session.core.id, revision).messages
        == original
    )
    assert "Preserve API decisions" in provider.requests[-1].system
