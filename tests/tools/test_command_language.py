from unittest.mock import Mock

import pytest

from penhin_code.agent.session import PLAN_CHOICES
from penhin_code.interaction import Choice, InputRequest
from penhin_code.permissions import ApprovalFlow
from penhin_code.cli import main, outputs, ui


@pytest.mark.parametrize(
    "language, expected",
    [
        ("en", ("allow once", "allow the listed commands for this session", "reject")),
        ("zh", ("允许一次", "本会话允许所列待确认命令", "拒绝")),
    ],
)
def test_tool_approval_localizes_only_display_labels(monkeypatch, language, expected):
    monkeypatch.setattr(ui, "get_language", lambda: language)
    prompt = Mock(return_value="2")
    monkeypatch.setattr(main.ui, "prompt_select", prompt)
    message, options = ApprovalFlow.request({
        "tool": "bash",
        "arguments": {"command": "git status && npm test"},
        "requires_approval": ["npm test"],
    })
    request = InputRequest("unchanged-request", "tool_approval", message, options)

    assert main.TerminalAgentAdapter().answer(request) == "2"

    prompt.assert_called_once_with(
        message,
        tuple((choice.action, label) for choice, label in zip(options, expected)),
        group_by_prefix=False,
    )
    assert request == InputRequest("unchanged-request", "tool_approval", message, options)


@pytest.mark.parametrize("language, labels", [("en", ("Implement plan", "Revise plan")), ("zh", ("实施计划", "计划有问题"))])
def test_plan_approval_localizes_labels_without_changing_plan(monkeypatch, language, labels):
    monkeypatch.setattr(ui, "get_language", lambda: language)
    prompt = Mock(return_value="2")
    monkeypatch.setattr(main.ui, "prompt_plan_choice", prompt)
    request = InputRequest("plan-request", "plan_review", "Keep this model-generated plan 原样", PLAN_CHOICES)

    assert main.TerminalAgentAdapter().answer(request) == "2"

    prompt.assert_called_once_with(request.message, (("plan.implement", labels[0]), ("plan.revise", labels[1])))
    assert request.options == (("1", "实施计划"), ("2", "计划有问题"))


@pytest.mark.parametrize("language, other", [("en", "Other"), ("zh", "其它")])
def test_question_keeps_model_options_and_localizes_host_other(monkeypatch, language, other):
    monkeypatch.setattr(ui, "get_language", lambda: language)
    prompt = Mock(return_value="4")
    monkeypatch.setattr(main.ui, "prompt_plan_choice", prompt)
    request = InputRequest("question-request", "question", "Which choice 哪一个？", (Choice("1", "Keep English"), Choice("2", "保留中文"), Choice("4", "其它", "question.other", en="Other")))

    assert main.TerminalAgentAdapter().answer(request) == "4"

    prompt.assert_called_once_with(request.message, (("1", "Keep English"), ("2", "保留中文"), ("question.other", other)))
    assert request.options[-1] == ("4", "其它")


def test_login_menu_reads_language_on_each_call(monkeypatch):
    from penhin_code.cli import providers as auth

    prompt = Mock(return_value="oauth")
    monkeypatch.setattr(auth.ui, "prompt_select", prompt)
    for language, title, account, key in (
        ("en", "Choose how to sign in", "Sign in with an account", "Sign in with an API key"),
        ("zh", "选择登录方式", "使用账号登录", "使用 API 密钥登录"),
    ):
        monkeypatch.setattr(ui, "get_language", lambda: language)
        assert auth._choose_login_auth_type() == "oauth"
        prompt.assert_called_with(title, (("oauth", account), ("api_key", key)), group_by_prefix=False)


def test_report_translation_keeps_summary_factual(monkeypatch):
    monkeypatch.setattr(ui, "get_language", lambda: "zh")
    report = outputs.report_text({
        "status": "failed",
        "commands": [{"command": "git status --short", "cancelled": False, "timeout": False, "returncode": 0}],
        "failures": [{"tool": "example", "error": "raw provider diagnostic"}],
        "usage": [{"input_tokens": 100, "output_tokens": 20}],
    })

    assert "本轮状态：failed" in report
    assert "命令：共 1 条记录，1 条退出码为 0" in report
    assert "过程记录含 1 次工具失败" in report
    assert "raw provider diagnostic" not in report
