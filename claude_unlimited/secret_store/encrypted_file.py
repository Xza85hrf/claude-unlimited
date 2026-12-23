"""Encrypted-file fallback for the Linux secret store, for a machine whose
Secret Service cannot store anything: a server, or an SSH session with no
desktop keyring. gnome-keyring cannot even create a keyring there, because
creating one asks for a password through a GTK prompt, which exits with
"cannot open display". Only linux_secretservice.py uses this module, and only
after `secret-tool` failed — see
docs/adr/0012-encrypted-file-secret-store-on-headless-linux.md.

The on-disk shape is the one windows_dpapi.py uses: one file per Profile
under ~/.claude-unlimited/secrets/, here holding a Fernet token (AES-128-CBC
with HMAC-SHA256, from `cryptography`). The key is a sibling file. The
directory is 0700 and every file is created 0600, never narrowed afterwards.

That is encryption at rest plus file permissions. No credential is written to
disk in plain text, but whoever can read this user's home directory can read
the key too, so it does not protect against them.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

from ..config import APP_DIR

SECRETS_DIR = APP_DIR / "secrets"
KEY_NAME = "fernet.key"
SUFFIX = ".fernet"


class FileStoreError(RuntimeError):
    pass


def _path_for(profile_id: str) -> Path:
    # profile_id is always a secrets.token_hex(8) value (profiles.py._new_id),
    # the same assumption windows_dpapi.py builds its paths on.
    return SECRETS_DIR / f"{profile_id}{SUFFIX}"


def _private_dir() -> Path:
    SECRETS_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(SECRETS_DIR, 0o700)
    return SECRETS_DIR


def _write_private(path: Path, data: bytes) -> str:
    """Writes `data` to a new temp file beside `path` and returns its name.
    mkstemp creates the file 0600, so no other user can open it at any point,
    not even between the write and a chmod."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
    except BaseException:
        os.unlink(tmp)
        raise
    return tmp


def _fernet(create: bool) -> Fernet:
    key_path = SECRETS_DIR / KEY_NAME
    if create and not key_path.exists():
        tmp = _write_private(key_path, Fernet.generate_key())
        try:
            # link, not replace: two processes saving their first credential at
            # the same moment must both end up on one key.
            os.link(tmp, key_path)
        except FileExistsError:
            pass
        finally:
            os.unlink(tmp)
    try:
        return Fernet(key_path.read_bytes())
    except (OSError, ValueError) as exc:
        raise FileStoreError(f"The key in {SECRETS_DIR} cannot be read: {exc}") from None


def save(profile_id: str, token: str) -> None:
    _private_dir()
    blob = _fernet(create=True).encrypt(token.encode("utf-8"))
    path = _path_for(profile_id)
    os.replace(_write_private(path, blob), path)


def load(profile_id: str) -> Optional[str]:
    """The stored credential, or None when this store holds none for the Profile."""
    try:
        blob = _path_for(profile_id).read_bytes()
    except FileNotFoundError:
        return None
    try:
        return _fernet(create=False).decrypt(blob).decode("utf-8")
    except InvalidToken:
        raise FileStoreError(
            f"The stored credential for profile {profile_id!r} does not decrypt with the key in "
            f"{SECRETS_DIR}: the key was replaced or the file is damaged. Reconnect the account."
        ) from None


def delete(profile_id: str) -> None:
    _path_for(profile_id).unlink(missing_ok=True)


def count() -> int:
    """How many credentials this store holds."""
    return len(list(SECRETS_DIR.glob(f"*{SUFFIX}")))
