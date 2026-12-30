import os
from pathlib import Path
import pytest

import claude_unlimited.anthropic_oauth as anthropic_oauth
import claude_unlimited.cli as cli
import claude_unlimited.profiles as profile_repo


class FakeSecretStore:
    def __init__(self):
        self.tokens = {}

    def set_token(self, profile_id, token):
        self.tokens[profile_id] = token

    def get_token(self, profile_id):
        return self.tokens[profile_id]

    def delete_token(self, profile_id):
        self.tokens.pop(profile_id, None)

    def has_token(self, profile_id):
        return profile_id in self.tokens


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(profile_repo, "secret_store", FakeSecretStore())
    monkeypatch.setattr("claude_unlimited.config.APP_DIR", tmp_path)
    monkeypatch.setattr("claude_unlimited.config.CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr("claude_unlimited.activity.APP_DIR", tmp_path)
    monkeypatch.setattr("claude_unlimited.activity.ACTIVITY_FILE", tmp_path / "activity.jsonl")


class _FakeCompletedProcess:
    def __init__(self, returncode=0, stdout=""):
        self.returncode = returncode
        self.stdout = stdout


def _fake_add_account_credentials(email="new@example.com", account_uuid="uuid-new"):
    return anthropic_oauth.ImportedCredentials(
        access_token="tok-new-long", refresh_token="ref-new", expires_at=9999, subscription_type="pro"), \
        anthropic_oauth.AccountProfile(
            account_uuid=account_uuid, email=email, display_name="New", org_uuid=None, org_name="Acme",
            has_claude_max=False, has_claude_pro=True)


def test_add_account_full_flow_uses_an_isolated_config_dir(env, monkeypatch, tmp_path, capsys):
    # The whole point of this command: it must NOT touch the default
    # Claude Code session at all — only ever operate through a fresh,
    # isolated CLAUDE_CONFIG_DIR, and remember that dir on the Profile.
    monkeypatch.setattr(cli, "CLAUDE_ACCOUNTS_DIR", tmp_path / "claude-accounts")
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/local/bin/claude")

    captured = {}

    def fake_run(cmd, **kwargs):
        assert [os.path.basename(cmd[0]), *cmd[1:]] == ["claude", "auth", "login"]  # never "logout", never "status" — no other command needed
        captured["env"] = kwargs.get("env")
        return _FakeCompletedProcess(0)

    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    creds, account = _fake_add_account_credentials()
    seen = {}

    def fake_read_credentials(config_dir=None):
        seen["config_dir"] = config_dir
        return creds

    monkeypatch.setattr(anthropic_oauth, "read_claude_code_credentials", fake_read_credentials)
    monkeypatch.setattr(anthropic_oauth, "fetch_account_profile", lambda token: account)

    rc = cli.add_account()
    assert rc == 0

    used_dir = captured["env"]["CLAUDE_CONFIG_DIR"]
    assert used_dir.startswith(str(tmp_path / "claude-accounts"))
    assert str(seen["config_dir"]) == used_dir  # same isolated dir used for login AND for reading credentials back

    profiles = profile_repo.list_profiles()
    assert len(profiles) == 1
    assert profiles[0].name == "new@example.com"
    assert profiles[0].account_uuid == "uuid-new"
    assert profiles[0].plan == "pro"
    assert profiles[0].claude_config_dir == used_dir  # remembered for reuse next time

    out = capsys.readouterr().out
    assert "Added profile" in out
    assert "will NOT log out" in out


def test_add_account_fails_cleanly_when_claude_not_on_path(env, monkeypatch, capsys):
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    rc = cli.add_account()
    assert rc == 1
    assert "not found on PATH" in capsys.readouterr().err


def test_add_account_fails_cleanly_when_login_itself_fails(env, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "CLAUDE_ACCOUNTS_DIR", tmp_path / "claude-accounts")
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/local/bin/claude")
    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **kw: _FakeCompletedProcess(1))  # browser closed, etc.

    rc = cli.add_account()
    assert rc == 1
    assert profile_repo.list_profiles() == []


def test_add_account_run_twice_for_same_account_refreshes_not_duplicates(env, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "CLAUDE_ACCOUNTS_DIR", tmp_path / "claude-accounts")
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/local/bin/claude")
    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **kw: _FakeCompletedProcess(0))

    creds, account = _fake_add_account_credentials()
    monkeypatch.setattr(anthropic_oauth, "read_claude_code_credentials", lambda config_dir=None: creds)
    monkeypatch.setattr(anthropic_oauth, "fetch_account_profile", lambda token: account)

    assert cli.add_account() == 0
    capsys.readouterr()  # discard first run's output
    assert cli.add_account() == 0  # same account, run again (e.g. its token needed a refresh)

    profiles = profile_repo.list_profiles()
    assert len(profiles) == 1  # not a duplicate
    out = capsys.readouterr().out
    assert "Refreshed existing profile" in out


def test_add_account_profile_lookup_failure_does_not_create_a_profile(env, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "CLAUDE_ACCOUNTS_DIR", tmp_path / "claude-accounts")
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/local/bin/claude")
    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **kw: _FakeCompletedProcess(0))

    creds, _ = _fake_add_account_credentials()
    monkeypatch.setattr(anthropic_oauth, "read_claude_code_credentials", lambda config_dir=None: creds)

    def boom(token):
        raise anthropic_oauth.ProfileLookupError("bad token")

    monkeypatch.setattr(anthropic_oauth, "fetch_account_profile", boom)

    rc = cli.add_account()
    assert rc == 1
    assert profile_repo.list_profiles() == []


def test_add_account_never_calls_logout_or_status(env, monkeypatch, tmp_path):
    # Issuing `logout` or `status` would touch the default Claude Code
    # session, which is exactly the side effect this command exists to avoid.
    monkeypatch.setattr(cli, "CLAUDE_ACCOUNTS_DIR", tmp_path / "claude-accounts")
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/local/bin/claude")

    def fake_run(cmd, **kwargs):
        assert "logout" not in cmd and "status" not in cmd
        return _FakeCompletedProcess(0)

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    creds, account = _fake_add_account_credentials()
    monkeypatch.setattr(anthropic_oauth, "read_claude_code_credentials", lambda config_dir=None: creds)
    monkeypatch.setattr(anthropic_oauth, "fetch_account_profile", lambda token: account)

    assert cli.add_account() == 0


def test_cli_aliases_dispatch_to_the_right_command(monkeypatch):
    """`ac` -> add_account, `aca` -> add_codex_account. argparse sets args.cmd
    to the ALIAS typed (not the canonical name), so main() must list each alias
    explicitly — `aca` was inert until it was added to the dispatch."""
    from claude_unlimited import cli
    calls = []
    monkeypatch.setattr(cli, "add_account", lambda: calls.append("add_account") or 0)
    monkeypatch.setattr(cli, "add_codex_account", lambda: calls.append("add_codex_account") or 0)

    assert cli.main(["ac"]) == 0
    assert cli.main(["aca"]) == 0
    assert cli.main(["add-codex-account"]) == 0
    assert calls == ["add_account", "add_codex_account", "add_codex_account"]


def _record_keychain_cleanup(monkeypatch):
    removed = []
    monkeypatch.setattr(anthropic_oauth, "remove_isolated_logins", lambda dirs: removed.extend(dirs) or 0)
    return removed


def test_add_account_run_twice_removes_the_login_dir_it_stopped_using(env, monkeypatch, tmp_path, capsys):
    # The second login lands in a fresh dir and the Profile is repointed at
    # it. The first dir still holds a live refresh token nobody references.
    accounts = tmp_path / "claude-accounts"
    monkeypatch.setattr(cli, "CLAUDE_ACCOUNTS_DIR", accounts)
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/local/bin/claude")
    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **kw: _FakeCompletedProcess(0))
    removed = _record_keychain_cleanup(monkeypatch)
    creds, account = _fake_add_account_credentials()
    monkeypatch.setattr(anthropic_oauth, "read_claude_code_credentials", lambda config_dir=None: creds)
    monkeypatch.setattr(anthropic_oauth, "fetch_account_profile", lambda token: account)

    assert cli.add_account() == 0
    first = profile_repo.list_profiles()[0].claude_config_dir
    assert cli.add_account() == 0
    second = profile_repo.list_profiles()[0].claude_config_dir

    assert first != second
    assert not os.path.exists(first)
    assert os.path.isdir(second)
    assert removed == [first]  # its Keychain entry too, never the live one


def test_add_account_failures_leave_no_login_dir_behind(env, monkeypatch, tmp_path):
    accounts = tmp_path / "claude-accounts"
    monkeypatch.setattr(cli, "CLAUDE_ACCOUNTS_DIR", accounts)
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/local/bin/claude")
    removed = _record_keychain_cleanup(monkeypatch)

    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **kw: _FakeCompletedProcess(1))
    assert cli.add_account() == 1

    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **kw: _FakeCompletedProcess(0))
    creds, _ = _fake_add_account_credentials()
    monkeypatch.setattr(anthropic_oauth, "read_claude_code_credentials", lambda config_dir=None: creds)

    def boom(token):
        raise anthropic_oauth.ProfileLookupError("bad token")

    monkeypatch.setattr(anthropic_oauth, "fetch_account_profile", boom)
    assert cli.add_account() == 1

    assert list(accounts.iterdir()) == []
    assert len(removed) == 2


def _fake_codex_login(monkeypatch, account_id="acct-1", write=True):
    import json

    def fake_run(cmd, **kwargs):
        if write:
            home = kwargs["env"]["CODEX_HOME"]
            with open(os.path.join(home, "auth.json"), "w", encoding="utf-8") as fh:
                json.dump({"tokens": {"access_token": "tok-a", "refresh_token": "ref-a",
                                      "account_id": account_id, "id_token": None}}, fh)
        return _FakeCompletedProcess(0)

    monkeypatch.setattr(cli.subprocess, "run", fake_run)


def test_add_codex_account_run_twice_removes_the_codex_home_it_stopped_using(env, monkeypatch, tmp_path):
    accounts = tmp_path / "codex-accounts"
    monkeypatch.setattr(cli, "CODEX_ACCOUNTS_DIR", accounts)
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/local/bin/codex")
    monkeypatch.setattr(cli, "_prime_via_daemon", lambda profile_id: None)
    _fake_codex_login(monkeypatch)

    assert cli.add_codex_account() == 0
    first = profile_repo.list_profiles()[0].codex_home
    assert cli.add_codex_account() == 0
    profiles = profile_repo.list_profiles()

    assert len(profiles) == 1
    assert profiles[0].codex_home != first
    assert [p.name for p in accounts.iterdir()] == [os.path.basename(profiles[0].codex_home)]


def test_add_codex_account_failures_leave_no_codex_home_behind(env, monkeypatch, tmp_path):
    accounts = tmp_path / "codex-accounts"
    monkeypatch.setattr(cli, "CODEX_ACCOUNTS_DIR", accounts)
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/local/bin/codex")

    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **kw: _FakeCompletedProcess(1))
    assert cli.add_codex_account() == 1
    _fake_codex_login(monkeypatch, write=False)  # login "succeeded" but wrote no auth.json
    assert cli.add_codex_account() == 1

    assert list(accounts.iterdir()) == []
    assert profile_repo.list_profiles() == []


def test_add_codex_account_deletes_auth_json_but_keeps_the_codex_home(env, monkeypatch, tmp_path):
    # The tokens are in the keystore once imported; a plaintext copy left
    # behind is a live refresh token on disk. The dir stays for reauth.
    monkeypatch.setattr(cli, "CODEX_ACCOUNTS_DIR", tmp_path / "codex-accounts")
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/local/bin/codex")
    monkeypatch.setattr(cli, "_prime_via_daemon", lambda profile_id: None)
    _fake_codex_login(monkeypatch)

    assert cli.add_codex_account() == 0
    home = profile_repo.list_profiles()[0].codex_home

    assert os.path.isdir(home)
    assert not os.path.exists(os.path.join(home, "auth.json"))


def test_add_account_deletes_credentials_json_but_keeps_the_login_dir(env, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "CLAUDE_ACCOUNTS_DIR", tmp_path / "claude-accounts")
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/local/bin/claude")

    def fake_run(cmd, **kwargs):  # what `claude auth login` does off macOS
        with open(os.path.join(kwargs["env"]["CLAUDE_CONFIG_DIR"], ".credentials.json"), "w") as fh:
            fh.write("{}")
        return _FakeCompletedProcess(0)

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    creds, account = _fake_add_account_credentials()
    monkeypatch.setattr(anthropic_oauth, "read_claude_code_credentials", lambda config_dir=None: creds)
    monkeypatch.setattr(anthropic_oauth, "fetch_account_profile", lambda token: account)

    assert cli.add_account() == 0
    login_dir = profile_repo.list_profiles()[0].claude_config_dir

    assert os.path.isdir(login_dir)
    assert not os.path.exists(os.path.join(login_dir, ".credentials.json"))


@pytest.fixture
def plain_login(env, monkeypatch, tmp_path):
    """Both logins succeed and write their token file; returns the token files that are left."""
    monkeypatch.setattr(cli, "CLAUDE_ACCOUNTS_DIR", tmp_path / "claude-accounts")
    monkeypatch.setattr(cli, "CODEX_ACCOUNTS_DIR", tmp_path / "codex-accounts")
    monkeypatch.setattr(cli.shutil, "which", lambda name: f"/usr/local/bin/{name}")
    monkeypatch.setattr(cli, "_prime_via_daemon", lambda profile_id: None)

    def fake_run(cmd, env, **kwargs):
        if "CODEX_HOME" in env:
            path = os.path.join(env["CODEX_HOME"], "auth.json")
            text = '{"tokens": {"access_token": "tok-a", "refresh_token": "ref-a", "account_id": "acct-1"}}'
        else:
            path = os.path.join(env["CLAUDE_CONFIG_DIR"], ".credentials.json")
            text = '{"claudeAiOauth": {"accessToken": "tok-new-long", "refreshToken": "ref-new", "expiresAt": 9999}}'
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return _FakeCompletedProcess(0)

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    monkeypatch.setattr(anthropic_oauth, "fetch_account_profile", lambda token: _fake_add_account_credentials()[1])
    return lambda: [p.name for p in tmp_path.glob("*-accounts/*/*") if "tok" in p.read_text(encoding="utf-8")]


@pytest.mark.parametrize("add", [cli.add_account, cli.add_codex_account])
def test_a_login_that_cannot_be_saved_leaves_no_token_file(plain_login, tmp_path, add):
    (tmp_path / "config.json").write_text("{ damaged")
    with pytest.raises(ValueError):
        add()
    assert plain_login() == []


@pytest.mark.parametrize("add", [cli.add_account, cli.add_codex_account])
def test_the_token_file_is_gone_before_the_daemon_is_asked(plain_login, monkeypatch, add):
    # That request can take half a minute, and a closed terminal ends the command without cleaning up.
    left = []
    monkeypatch.setattr(cli, "_prime_via_daemon", lambda profile_id: left.append(plain_login()))
    assert add() == 0
    assert left == [[]]


def test_a_reauth_that_fails_drops_the_token_file_and_keeps_the_login_dir(plain_login, monkeypatch, capsys):
    assert cli.add_account() == 0
    before = profile_repo.list_profiles()
    monkeypatch.setattr(cli, "_fetch_live_profiles", lambda host, port: None)
    monkeypatch.setattr(anthropic_oauth, "fetch_account_profile",
                        lambda token: _fake_add_account_credentials(account_uuid="uuid-other")[1])
    assert cli.reauth(cli.DEFAULT_PORT) == 1
    assert "DIFFERENT account" in capsys.readouterr().err
    assert plain_login() == []
    assert os.path.isdir(before[0].claude_config_dir) and profile_repo.list_profiles() == before


@pytest.mark.parametrize("folder, kept", [
    (".claude", True), ("other/../claude-accounts/a1", False), ("claude-accounts", False)])
def test_a_cancelled_reauth_deletes_a_token_file_only_in_our_own_folder(plain_login, monkeypatch, tmp_path, folder, kept):
    import json

    assert cli.add_account() == 0
    (tmp_path / "other").mkdir()
    (tmp_path / folder).mkdir(exist_ok=True)
    (tmp_path / folder / ".credentials.json").write_text("{}")
    config = json.loads((tmp_path / "config.json").read_text())
    config["profiles"][0]["claude_config_dir"] = str(tmp_path / folder)   # by hand; the API refuses the first
    (tmp_path / "config.json").write_text(json.dumps(config))
    monkeypatch.setattr(cli, "_fetch_live_profiles", lambda host, port: None)
    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, env, **kwargs: _FakeCompletedProcess(1))
    assert cli.reauth(cli.DEFAULT_PORT) == 1
    assert (tmp_path / folder / ".credentials.json").exists() is kept


@pytest.mark.parametrize("hand_set", [True, False])
def test_a_reauth_keeps_a_folder_set_by_hand_and_remembers_a_new_one(plain_login, monkeypatch, tmp_path, hand_set):
    import json

    assert cli.add_account() == 0
    config = json.loads((tmp_path / "config.json").read_text())
    if hand_set:
        folder = tmp_path / ".claude"
        folder.mkdir()
        config["profiles"][0]["claude_config_dir"] = str(folder)
    else:
        folder = None
        config["profiles"][0].pop("claude_config_dir")
    (tmp_path / "config.json").write_text(json.dumps(config))
    [before] = profile_repo.list_profiles()
    profile_repo.secret_store.set_token(before.id, "an-older-login")
    monkeypatch.setattr(cli, "_fetch_live_profiles", lambda host, port: None)

    assert cli.reauth(cli.DEFAULT_PORT) == 0

    [after] = profile_repo.list_profiles()
    assert after.id == before.id
    if folder is not None:
        assert after.claude_config_dir == str(folder)
        assert (folder / ".credentials.json").exists()   # it may be the user's own login
    else:
        assert Path(after.claude_config_dir).parent == tmp_path / "claude-accounts"
        assert not (Path(after.claude_config_dir) / ".credentials.json").exists()
    assert "tok-new-long" in profile_repo.secret_store.get_token(before.id)


def _jwt(claims):
    import base64
    import json
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"e30.{body}.sig"


def _chatgpt_id_token(user_id, email):
    return _jwt({"email": email, "https://api.openai.com/auth": {"chatgpt_user_id": user_id}})


def _codex_login_writing(monkeypatch, auth_data):
    import json

    def fake_run(cmd, **kwargs):
        with open(os.path.join(kwargs["env"]["CODEX_HOME"], "auth.json"), "w", encoding="utf-8") as fh:
            json.dump(auth_data, fh)
        return _FakeCompletedProcess(0)

    monkeypatch.setattr(cli.subprocess, "run", fake_run)


def _login_as(monkeypatch, user_id, email, account_id="acct-team"):
    _codex_login_writing(monkeypatch, {"tokens": {
        "access_token": f"tok-{user_id}", "refresh_token": f"ref-{user_id}", "account_id": account_id,
        "id_token": _chatgpt_id_token(user_id, email)}})


@pytest.fixture
def codex_env(env, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "CODEX_ACCOUNTS_DIR", tmp_path / "codex-accounts")
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/local/bin/codex")
    monkeypatch.setattr(cli, "_prime_via_daemon", lambda profile_id: None)
    return tmp_path / "codex-accounts"


def _stored(profile):
    import claude_unlimited.openai_credential as openai_credential
    return openai_credential.decode(profile_repo.secret_store.get_token(profile.id))


def test_two_users_of_one_chatgpt_workspace_get_their_own_profiles(codex_env, monkeypatch):
    _login_as(monkeypatch, "user-a", "alice@example.com")
    assert cli.add_codex_account() == 0
    _login_as(monkeypatch, "user-b", "bob@example.com")
    assert cli.add_codex_account() == 0
    _login_as(monkeypatch, "user-a", "alice@example.com")  # alice re-adds: refreshed, not duplicated
    assert cli.add_codex_account() == 0

    profiles = profile_repo.list_profiles()
    assert sorted(p.name for p in profiles) == ["alice@example.com", "bob@example.com"]
    # The upstream ChatGPT-Account-ID stays the workspace id for both users.
    assert {_stored(p).account_id for p in profiles} == {"acct-team"}
    assert {_stored(p).access_token for p in profiles} == {"tok-user-a", "tok-user-b"}


def _legacy_row(name, id_token):
    import claude_unlimited.openai_credential as openai_credential
    encoded = openai_credential.encode(openai_credential.StoredOpenAICredential(
        access_token="tok-legacy", refresh_token="ref-legacy", account_id="acct-team", id_token=id_token))
    return profile_repo.create_profile(name=name, kind="codex", credential=encoded, auth_mode="chatgpt_subscription",
                                       account_uuid="acct-team", credential_already_encoded=True)


def test_a_workspace_only_legacy_row_is_reused_only_by_its_own_user(codex_env, monkeypatch):
    legacy = _legacy_row("Work", _chatgpt_id_token("user-a", "alice@example.com"))

    _login_as(monkeypatch, "user-b", "bob@example.com")
    assert cli.add_codex_account() == 0
    assert len(profile_repo.list_profiles()) == 2
    assert _stored(legacy).access_token == "tok-legacy"  # the teammate's row is untouched

    _login_as(monkeypatch, "user-a", "alice@example.com")
    assert cli.add_codex_account() == 0
    profiles = {p.id: p for p in profile_repo.list_profiles()}
    assert len(profiles) == 2
    assert _stored(profiles[legacy.id]).access_token == "tok-user-a"
    assert profiles[legacy.id].account_uuid != "acct-team"  # migrated to the user-scoped key


@pytest.mark.parametrize("name,reused", [("alice@example.com", True), ("Work", False)])
def test_a_legacy_row_without_a_user_id_needs_a_matching_email(codex_env, monkeypatch, name, reused):
    legacy = _legacy_row(name, None)
    _login_as(monkeypatch, "user-a", "alice@example.com")
    assert cli.add_codex_account() == 0
    assert len(profile_repo.list_profiles()) == (1 if reused else 2)
    assert (_stored(legacy).access_token == "tok-user-a") is reused


def test_a_chatgpt_login_never_overwrites_another_kind_with_the_same_stored_id(codex_env, monkeypatch):
    claude = profile_repo.create_profile(name="Claude", kind="oauth", credential="sk-ant-oat-12345678",
                                         account_uuid="acct-1")
    api_key = profile_repo.create_profile(name="Key", kind="codex", credential="sk-openai-12345678",
                                          auth_mode="api_key", account_uuid="acct-1")
    _codex_login_writing(monkeypatch, {"tokens": {"access_token": "tok-new", "account_id": "acct-1"}})
    assert cli.add_codex_account() == 0

    assert len(profile_repo.list_profiles()) == 3
    assert profile_repo.secret_store.get_token(claude.id) == "sk-ant-oat-12345678"
    assert profile_repo.secret_store.get_token(api_key.id) == "sk-openai-12345678"


@pytest.mark.parametrize("auth_data", [
    [],
    {"tokens": None},
    {"tokens": ["tok"]},
    {"tokens": {"access_token": "", "account_id": "acct-1"}},
    {"tokens": {"access_token": None, "account_id": "acct-1"}},
    {"tokens": {"access_token": "tok", "account_id": None}},
    {"tokens": {"access_token": "tok", "account_id": "   "}},
    {"tokens": {"access_token": "tok", "account_id": 42}},
    {"tokens": {"access_token": "tok", "account_id": "acct-1", "id_token": 5}},
])
def test_a_malformed_auth_json_fails_cleanly_and_saves_nothing(codex_env, monkeypatch, capsys, auth_data):
    _codex_login_writing(monkeypatch, auth_data)
    assert cli.add_codex_account() == 1
    assert profile_repo.list_profiles() == []
    assert list(codex_env.iterdir()) == []
    assert "could not read the new account's credentials" in capsys.readouterr().err


def test_reauth_with_only_a_chatgpt_account_explains_how_to_renew_it(codex_env, monkeypatch, capsys):
    _login_as(monkeypatch, "user-a", "alice@example.com")
    assert cli.add_codex_account() == 0
    capsys.readouterr()
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/local/bin/claude")

    assert cli.reauth(port=1) == 0
    out = capsys.readouterr().out
    assert "add-codex-account" in out and "No OAuth" not in out
