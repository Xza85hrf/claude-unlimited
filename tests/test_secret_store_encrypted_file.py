"""The encrypted-file fallback the Linux secret store uses when no Secret
Service can store a credential. Real encryption and real files, all under the
test's own directory (conftest points SECRETS_DIR there)."""

import os
import stat

import pytest
from cryptography.fernet import Fernet

from claude_unlimited.secret_store import encrypted_file as store


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def test_the_suite_never_reaches_the_real_store(tmp_path):
    assert tmp_path in store.SECRETS_DIR.parents


def test_save_then_load_round_trips():
    store.save("profile-1", "secret-token")
    assert store.load("profile-1") == "secret-token"


def test_load_is_none_when_nothing_is_stored():
    assert store.load("never-stored") is None


def test_the_credential_is_never_written_in_plain_text():
    store.save("profile-1", "oauth-token-plaintext-marker")
    for path in store.SECRETS_DIR.iterdir():
        assert b"plaintext-marker" not in path.read_bytes()


def test_directory_and_files_are_private_to_the_user():
    store.save("profile-1", "secret-token")
    assert _mode(store.SECRETS_DIR) == 0o700
    assert _mode(store.SECRETS_DIR / store.KEY_NAME) == 0o600
    assert _mode(store._path_for("profile-1")) == 0o600


def test_an_existing_directory_is_narrowed_to_the_user(monkeypatch):
    store.SECRETS_DIR.mkdir(parents=True)
    narrowed = []
    monkeypatch.setattr(store.os, "chmod", lambda path, mode: narrowed.append((path, mode)))
    store.save("profile-1", "secret-token")
    assert (store.SECRETS_DIR, 0o700) in narrowed


def test_saving_again_replaces_the_credential_and_leaves_no_temp_files():
    store.save("profile-1", "old")
    store.save("profile-1", "new")
    assert store.load("profile-1") == "new"
    assert sorted(p.name for p in store.SECRETS_DIR.iterdir()) == [store.KEY_NAME, "profile-1.fernet"]


def test_delete_removes_only_that_credential():
    store.save("profile-1", "one")
    store.save("profile-2", "two")
    store.delete("profile-1")
    assert store.load("profile-1") is None
    assert store.load("profile-2") == "two"


def test_delete_is_a_noop_when_nothing_is_stored():
    store.delete("never-stored")  # must not raise, even with no directory yet


def test_count_counts_credentials_not_the_key():
    assert store.count() == 0
    store.save("profile-1", "one")
    store.save("profile-2", "two")
    assert store.count() == 2


def test_a_replaced_key_is_an_error_not_a_wrong_credential():
    store.save("profile-1", "secret-token")
    (store.SECRETS_DIR / store.KEY_NAME).write_bytes(Fernet.generate_key())
    with pytest.raises(store.FileStoreError, match="does not decrypt"):
        store.load("profile-1")


def test_a_missing_key_is_an_error_and_is_not_recreated_by_a_read():
    store.save("profile-1", "secret-token")
    (store.SECRETS_DIR / store.KEY_NAME).unlink()
    with pytest.raises(store.FileStoreError, match="cannot be read"):
        store.load("profile-1")
    assert not (store.SECRETS_DIR / store.KEY_NAME).exists()


def test_a_key_another_process_created_first_is_the_one_used(monkeypatch):
    """Two processes saving their first credential at once: the one that loses
    the race must encrypt with the winner's key, or the winner cannot read it."""
    theirs = Fernet.generate_key()
    real_link = os.link

    def lose_the_race(src, dst):
        with open(dst, "wb") as fh:
            fh.write(theirs)
        real_link(src, dst)   # raises FileExistsError, as it would for real

    monkeypatch.setattr(store.os, "link", lose_the_race)
    store.save("profile-1", "secret-token")

    assert (store.SECRETS_DIR / store.KEY_NAME).read_bytes() == theirs
    assert Fernet(theirs).decrypt(store._path_for("profile-1").read_bytes()) == b"secret-token"
    assert sorted(p.name for p in store.SECRETS_DIR.iterdir()) == [store.KEY_NAME, "profile-1.fernet"]
