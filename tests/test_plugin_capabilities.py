from penhin_code.plugins.capabilities import PluginCapabilityBroker
from penhin_code.tools.execution import PermissionPolicy


def broker(declared, allowed):
    return PluginCapabilityBroker("sample", set(declared), PermissionPolicy(set(allowed)), {"service": "raw-secret-value"})


def test_undeclared_or_disallowed_capabilities_are_blocked() -> None:
    denied = broker({"state"}, {"state"})
    assert denied.request("network.fetch", "get", {"url": "https://example.com"}).meta["code"] == "undeclared_capability"
    disallowed = broker({"state"}, set())
    assert disallowed.request("state", "get", {"key": "x"}).meta["code"] == "capability_not_allowed"


def test_plugin_state_is_namespaced_by_identity_and_scope() -> None:
    first = broker({"state"}, {"state"})
    second = PluginCapabilityBroker("other", {"state"}, PermissionPolicy({"state"}))
    assert first.request("state", "set", {"scope": "project", "key": "theme", "value": "dark"}).ok
    assert first.request("state", "get", {"scope": "project", "key": "theme"}).data == {"value": "dark"}
    assert second.request("state", "get", {"scope": "project", "key": "theme"}).data == {"value": None}


def test_credentials_are_handles_and_never_raw_values() -> None:
    instance = broker({"credential.handle"}, {"credential.handle"})
    result = instance.request("credential.handle", "get", {"name": "service"})
    assert result.ok
    assert result.data == {"handle": "service"}
    assert "raw-secret-value" not in result.message


def test_capability_audit_and_logs_include_allowed_and_blocked_calls(caplog) -> None:
    import logging
    instance = broker({"state"}, {"state"})
    with caplog.at_level(logging.INFO, logger="penhin_code.plugins"):
        instance.request("state", "get", {"key": "a"})
        instance.request("network.fetch", "get", {"url": "https://example.test"})
    assert [entry["capability"] for entry in instance.audit] == ["state", "network.fetch"]
    assert "blocked" not in instance.audit[0]
    assert instance.audit[1]["blocked"] == "undeclared_capability"
    assert "status=allowed" in caplog.messages[0]
    assert "status=blocked" in caplog.messages[1]
    assert "example.test" not in caplog.text
