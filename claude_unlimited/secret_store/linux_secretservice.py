"""Linux implementation of the secret-store interface, via the Secret
Service D-Bus API — through the `secret-tool` CLI (part of libsecret,
usually packaged as `libsecret-tools` / `libsecret`), the same "shell out to
a system CLI" shape macos_keychain.py uses for `security`. See
docs/adr/0002-pluggable-secret-store-and-daemon-installer.md — this is the
ONLY file that should ever shell out to `secret-tool` or know its shape.
Callers use claude_unlimited.secret_store, never this module directly.

UNVERIFIED: written to `secret-tool`'s documented command shape but not yet
exercised against a live Secret Service provider (GNOME Keyring, KWallet's
secret-service compat, etc.). See CONTRIBUTING.md's "third-OS smoke test"
guidance for what closes that gap.

Unlike macOS, where the Keychain is always present, a Secret Service provider
is not guaranteed to be usable: a headless install with no desktop session
may have neither a D-Bus session bus nor a provider, and gnome-keyring cannot
create a keyring without a display to ask for its password on. When
`secret-tool` cannot store a credential, it goes to encrypted_file.py's
encrypted file instead, never to disk in plain text, and a warning says so
once per process — see
docs/adr/0012-encrypted-file-secret-store-on-headless-linux.md.

The Secret Service stays the preferred store: every save tries it first, and a
save that reaches it removes the file copy. The file therefore holds a
credential only while its newest save could not reach the keyring, which is
why reads look there first.
"""

from __future__ import annotations

import shutil
import subprocess
import sys

from . import encrypted_file

SERVICE = "claude-unlimited.oauth"
NAME = "Linux Secret Service (libsecret)"
# Stored and cleared again by backend_in_use(). Never a Profile id: those are hex.
_PROBE_ACCOUNT = "claude-unlimited-probe"

_warned_about_file_store = False


class SecretStoreError(RuntimeError):
    pass


def _require_secret_tool() -> None:
    if shutil.which("secret-tool") is None:
        raise SecretStoreError(
            "`secret-tool` was not found on PATH. Claude Unlimited stores credentials "
            "via the Secret Service API (libsecret) on Linux — install it with, e.g., "
            "`sudo apt install libsecret-tools` (Debian/Ubuntu) or `sudo dnf install "
            "libsecret` (Fedora), and make sure a provider (GNOME Keyring, KWallet, or "
            "similar) is running in your session."
        )


def _store(account: str, label: str, secret: str) -> None:
    _require_secret_tool()
    try:
        result = subprocess.run(
            ["secret-tool", "store", "--label", label, "service", SERVICE, "account", account],
            input=secret, capture_output=True, text=True,
        )
    except OSError as exc:
        raise SecretStoreError(f"secret-tool could not be run: {exc}") from None
    if result.returncode != 0:
        raise SecretStoreError(
            (result.stderr or result.stdout).strip() or f"secret-tool store exited {result.returncode}"
        )


def _clear(account: str) -> None:
    subprocess.run(
        ["secret-tool", "clear", "service", SERVICE, "account", account],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def _one_line(exc: Exception) -> str:
    return " ".join(str(exc).split())


def _warn_file_store_in_use(reason: Exception) -> None:
    # Once per process: a daemon refreshing tokens all day would otherwise
    # repeat it on every save.
    global _warned_about_file_store
    if _warned_about_file_store:
        return
    _warned_about_file_store = True
    print(
        f"The Secret Service could not store a credential ({_one_line(reason)}). "
        f"Credentials are kept in an encrypted file in {encrypted_file.SECRETS_DIR} instead; "
        "`claude-unlimited doctor` shows which store is in use.",
        file=sys.stderr,
    )


def set_token(profile_id: str, token: str) -> None:
    try:
        _store(profile_id, f"Claude Unlimited: {profile_id}", token)
    except SecretStoreError as exc:
        _warn_file_store_in_use(exc)
        encrypted_file.save(profile_id, token)
    else:
        encrypted_file.delete(profile_id)


def get_token(profile_id: str) -> str:
    stored = encrypted_file.load(profile_id)
    if stored is not None:
        return stored
    _require_secret_tool()
    result = subprocess.run(
        ["secret-tool", "lookup", "service", SERVICE, "account", profile_id],
        capture_output=True, text=True,
    )
    if result.returncode != 0 or not result.stdout:
        raise SecretStoreError(f"No stored credential found for profile {profile_id!r}.")
    # secret-tool lookup prints the secret with no trailing newline; strip
    # defensively, matching macos_keychain.get_token.
    return result.stdout.strip()


def delete_token(profile_id: str) -> None:
    encrypted_file.delete(profile_id)
    if shutil.which("secret-tool") is None:
        return  # nothing more to delete if the tool (and so the store) isn't even present
    _clear(profile_id)


def has_token(profile_id: str) -> bool:
    try:
        return bool(get_token(profile_id))
    except Exception:
        return False


def backend_in_use() -> str:
    """Where a credential saved now would land, for `doctor`. Found by storing
    and clearing a probe item, because a read cannot tell: a lookup in a
    keyring that cannot be unlocked or created exits 1, the same as one that
    finds nothing."""
    try:
        _store(_PROBE_ACCOUNT, "Claude Unlimited: storage check", "probe")
    except SecretStoreError as exc:
        return (f"encrypted file in {encrypted_file.SECRETS_DIR} "
                f"(the Secret Service cannot store credentials here: {_one_line(exc)})")
    _clear(_PROBE_ACCOUNT)
    held = encrypted_file.count()
    if not held:
        return NAME
    return (f"{NAME}, with {held} credential{'' if held == 1 else 's'} still in the encrypted file "
            f"in {encrypted_file.SECRETS_DIR} from when it could not store them")
