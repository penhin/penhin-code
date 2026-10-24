import json

from penhin.auth.storage import CredentialStoreUnavailable
from penhin_code import auth


def test_existing_file_credentials_keep_their_location_and_core_precedence(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(auth, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(auth, "get_credential_backend", lambda: "file")
    monkeypatch.setenv("OPENAI_API_KEY", "environment-value")
    payload = {
        "schema_version": "penhin.auth/v1",
        "providers": {"openai": {"type": "api_key", "key": "stored-value"}},
    }
    path = tmp_path / "auth.json"
    path.write_text(json.dumps(payload))
    resolved = auth.auth_service().resolve("openai")
    assert resolved.credential.key == "stored-value"
    assert json.loads(path.read_text()) == payload


def test_environment_login_does_not_require_an_available_keyring(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "environment-value")

    def unavailable(*args):
        raise CredentialStoreUnavailable("unavailable")

    monkeypatch.setattr(auth, "credential_store", unavailable)
    assert auth.auth_service().resolve("openai").credential.key == "environment-value"
    assert auth.auth_resolver().status("openai")["configured"]
