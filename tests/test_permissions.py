import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from penhin_code.permissions import (
    PermissionMode,
    normalize_permission_mode,
)


def test_permission_modes_are_runtime_parent_modes_only() -> None:
    assert {mode.value for mode in PermissionMode} == {
        "default",
        "auto-review",
        "full-access",
    }


def test_normalize_permission_mode_rejects_unknown_mode() -> None:
    raised = False
    try:
        normalize_permission_mode("verification")
    except ValueError:
        raised = True

    assert raised is True
