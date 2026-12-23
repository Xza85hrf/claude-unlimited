"""Command-shape tests, plus the encrypted-file fallback.

These lock in what commands get run; they do not exercise a real Secret
Service provider or prove `secret-tool`'s behavior. See
linux_secretservice.py's module docstring. The fallback writes real files,
under the test's own directory (conftest points SECRETS_DIR there).
"""

from unittest.mock import MagicMock, patch

import pytest

from claude_unlimited.secret_store import encrypted_file
from claude_unlimited.secret_store import linux_secretservice as backend

LOCKED = "Cannot create an item in a locked collection"


def _ok(stdout="", returncode=0, stderr=""):
    return MagicMock(returncode=returncode, stdout=stdout, stderr=stderr)


@pytest.fixture(autouse=True)
def warning_not_yet_printed(monkeypatch):
    monkeypatch.setattr(backend, "_warned_about_file_store", False)


def test_set_token_calls_secret_tool_store_with_token_on_stdin():
    with patch.object(backend.shutil, "which", return_value="/usr/bin/secret-tool"), \
         patch.object(backend.subprocess, "run", return_value=_ok()) as mock_run:
        backend.set_token("profile-1", "secret-token")

    args, kwargs = mock_run.call_args
    cmd = args[0]
    assert cmd[:2] == ["secret-tool", "store"]
    assert "service" in cmd and "claude-unlimited.oauth" in cmd
    assert "account" in cmd and "profile-1" in cmd
    assert kwargs["input"] == "secret-token"


def test_get_token_calls_secret_tool_lookup_and_strips_output():
    with patch.object(backend.shutil, "which", return_value="/usr/bin/secret-tool"), \
         patch.object(backend.subprocess, "run", return_value=_ok(stdout="secret-token\n")) as mock_run:
        result = backend.get_token("profile-1")

    assert result == "secret-token"
    args = mock_run.call_args.args[0]
    assert args == ["secret-tool", "lookup", "service", "claude-unlimited.oauth", "account", "profile-1"]


def test_get_token_raises_when_lookup_fails():
    with patch.object(backend.shutil, "which", return_value="/usr/bin/secret-tool"), \
         patch.object(backend.subprocess, "run", return_value=_ok(stdout="", returncode=1)):
        with pytest.raises(backend.SecretStoreError):
            backend.get_token("profile-1")


def test_missing_secret_tool_falls_back_to_the_encrypted_file_and_says_why(capsys):
    with patch.object(backend.shutil, "which", return_value=None), \
         patch.object(backend.subprocess, "run") as mock_run:
        backend.set_token("profile-1", "secret-token")
        assert backend.get_token("profile-1") == "secret-token"
    mock_run.assert_not_called()
    assert encrypted_file.load("profile-1") == "secret-token"
    err = capsys.readouterr().err
    assert "secret-tool" in err and "libsecret-tools" in err   # the install hint still reaches the user
    assert str(encrypted_file.SECRETS_DIR) in err


def test_a_keyring_that_refuses_the_save_falls_back_to_the_encrypted_file():
    """A headless box: gnome-keyring cannot create or unlock a collection
    without a display, so `secret-tool store` exits 1."""
    with patch.object(backend.shutil, "which", return_value="/usr/bin/secret-tool"), \
         patch.object(backend.subprocess, "run", return_value=_ok(returncode=1, stderr=LOCKED)):
        backend.set_token("profile-1", "secret-token")
    assert encrypted_file.load("profile-1") == "secret-token"


def test_a_secret_tool_that_cannot_be_run_falls_back_too():
    with patch.object(backend.shutil, "which", return_value="/usr/bin/secret-tool"), \
         patch.object(backend.subprocess, "run", side_effect=PermissionError("denied")):
        backend.set_token("profile-1", "secret-token")
    assert encrypted_file.load("profile-1") == "secret-token"


def test_the_fallback_warning_is_printed_once_per_process(capsys):
    with patch.object(backend.shutil, "which", return_value="/usr/bin/secret-tool"), \
         patch.object(backend.subprocess, "run", return_value=_ok(returncode=1, stderr=LOCKED)):
        backend.set_token("profile-1", "one")
        backend.set_token("profile-2", "two")
    err = capsys.readouterr().err
    assert err.count("encrypted file") == 1
    assert LOCKED in err


def test_a_save_that_reaches_the_keyring_removes_the_file_copy():
    encrypted_file.save("profile-1", "saved-while-headless")
    with patch.object(backend.shutil, "which", return_value="/usr/bin/secret-tool"), \
         patch.object(backend.subprocess, "run", return_value=_ok()):
        backend.set_token("profile-1", "newer")
    assert encrypted_file.load("profile-1") is None


def test_get_token_prefers_the_file_copy_over_an_older_keyring_one():
    """The file holds a credential only when its newest save could not reach
    the keyring, so a keyring copy of the same Profile is the older one. A
    rotated refresh token makes the older one dead."""
    encrypted_file.save("profile-1", "newer")
    with patch.object(backend.shutil, "which", return_value="/usr/bin/secret-tool"), \
         patch.object(backend.subprocess, "run", return_value=_ok(stdout="older")) as mock_run:
        assert backend.get_token("profile-1") == "newer"
    mock_run.assert_not_called()


def test_delete_token_clears_both_stores():
    encrypted_file.save("profile-1", "secret-token")
    with patch.object(backend.shutil, "which", return_value="/usr/bin/secret-tool"), \
         patch.object(backend.subprocess, "run", return_value=_ok()) as mock_run:
        backend.delete_token("profile-1")
    assert encrypted_file.load("profile-1") is None
    assert mock_run.call_args.args[0] == [
        "secret-tool", "clear", "service", "claude-unlimited.oauth", "account", "profile-1"]


def test_backend_in_use_names_the_secret_service_and_removes_its_probe():
    with patch.object(backend.shutil, "which", return_value="/usr/bin/secret-tool"), \
         patch.object(backend.subprocess, "run", return_value=_ok()) as mock_run:
        assert backend.backend_in_use() == "Linux Secret Service (libsecret)"
    store_cmd, clear_cmd = (c.args[0] for c in mock_run.call_args_list)
    assert store_cmd[:2] == ["secret-tool", "store"] and store_cmd[-1] == backend._PROBE_ACCOUNT
    assert clear_cmd == ["secret-tool", "clear", "service", "claude-unlimited.oauth",
                         "account", backend._PROBE_ACCOUNT]


def test_backend_in_use_names_the_encrypted_file_and_why_when_the_keyring_refuses():
    with patch.object(backend.shutil, "which", return_value="/usr/bin/secret-tool"), \
         patch.object(backend.subprocess, "run", return_value=_ok(returncode=1, stderr=LOCKED)):
        where = backend.backend_in_use()
    assert where.startswith(f"encrypted file in {encrypted_file.SECRETS_DIR}")
    assert LOCKED in where


def test_backend_in_use_counts_credentials_still_in_the_file():
    encrypted_file.save("profile-1", "one")
    encrypted_file.save("profile-2", "two")
    with patch.object(backend.shutil, "which", return_value="/usr/bin/secret-tool"), \
         patch.object(backend.subprocess, "run", return_value=_ok()):
        where = backend.backend_in_use()
    assert where.startswith("Linux Secret Service (libsecret), with 2 credentials still in the encrypted file")


def test_delete_token_is_a_noop_when_secret_tool_missing():
    with patch.object(backend.shutil, "which", return_value=None), \
         patch.object(backend.subprocess, "run") as mock_run:
        backend.delete_token("profile-1")  # must not raise
    mock_run.assert_not_called()


def test_has_token_false_on_any_failure():
    with patch.object(backend.shutil, "which", return_value="/usr/bin/secret-tool"), \
         patch.object(backend.subprocess, "run", return_value=_ok(returncode=1)):
        assert backend.has_token("profile-1") is False
