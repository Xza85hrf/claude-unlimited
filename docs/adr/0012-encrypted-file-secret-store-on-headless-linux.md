# An encrypted file when Linux has no usable Secret Service

Status: proposed

## Context

The Linux secret store saves every credential with `secret-tool`. On a server,
or over SSH with no desktop session, there is often no Secret Service that can
take a write: no D-Bus session bus, no provider, or gnome-keyring running but
unable to create its keyring, because creating one asks for a password through
a GTK prompt that exits with "cannot open display". `secret-tool store` fails,
and since the backend refused to fall back, the daemon could not keep a single
credential on such a machine: not after `add-account`, not after a refresh.

## Decision

When `secret-tool store` fails, the Linux backend saves the credential to
`~/.claude-unlimited/secrets/<profile id>.fernet` instead
(`secret_store/encrypted_file.py`): a Fernet token from `cryptography`, under a
random key kept in a sibling file. The directory is 0700 and every file is
created 0600. The Secret Service stays preferred. Every save tries it first,
and a save that reaches it removes the file copy, so the file only ever holds
the newer copy and reads look there first. The first fallback in a process
prints a warning, and `doctor` names where a save would land now, found by
storing and clearing a probe item.

This makes `secret_store/encrypted_file.py` the second module to import
`cryptography`, after `export_import.py`.

## Why encrypt, when the key sits beside the data

Whoever can read this user's home directory can read the key and decrypt every
credential. This is encryption at rest plus file permissions, and it does not
protect against that person. Claude Code is the fair comparison: on Linux it
keeps its own OAuth login in `~/.claude/.credentials.json` with file mode 0600,
as plain JSON, and on macOS it falls back to that same file when the Keychain
refuses a write. Against a process running as the user, this store is no
stronger than that, and no weaker.

A plain 0600 file, standard library only, gives the same protection against
that attacker, and it was the alternative. Encryption was chosen because:

- the README and SECURITY.md promise that credentials are never on disk in
  plain text; this keeps the promise instead of adding an exception to it;
- no file holds a usable token on its own, so a search, an indexer, or a tool
  that reads or pastes one file of the user's home picks up nothing usable;
- `cryptography` is already a required dependency, so this adds no package and
  no install step, only a second place that imports it.

A key derived from a passphrase would stop that attacker, but needs a person at
every daemon start, which a server restart does not have.

## Consequences

- Any failure of `secret-tool store` takes the fallback, a dismissed unlock
  prompt on a desktop included. The warning and `doctor` say so. Once the
  keyring takes writes again, an OAuth login moves back on its next refresh;
  an API key stays in the file until it is saved again, and `doctor` counts
  what is still there.
- `doctor` writes and clears one probe item in the keyring on Linux.
- macOS and Windows are unchanged. Deleting `~/.claude-unlimited` (`purge`)
  removes the key and the file store with it.
