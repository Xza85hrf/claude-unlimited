import json
import threading

import pytest

import claude_unlimited.activity as activity
import claude_unlimited.export_import as ei
import claude_unlimited.profiles as profile_repo
from claude_unlimited.config import load_pool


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
    store = FakeSecretStore()
    monkeypatch.setattr(profile_repo, "secret_store", store)
    monkeypatch.setattr(ei, "secret_store", store)
    monkeypatch.setattr("claude_unlimited.config.APP_DIR", tmp_path)
    monkeypatch.setattr("claude_unlimited.config.CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(activity, "APP_DIR", tmp_path)
    monkeypatch.setattr(activity, "ACTIVITY_FILE", tmp_path / "activity.jsonl")
    monkeypatch.setattr(ei, "activity_module", activity)
    return store


def test_export_profiles_requires_passphrase(env):
    profile_repo.create_profile(name="X", kind="oauth", credential="tok-long-enough", account_uuid="u1")
    with pytest.raises(ei.ExportImportError):
        ei.build_export_bundle(include_profiles=True, include_settings=False, include_activity=False)


def test_export_settings_only_needs_no_passphrase_and_is_plaintext(env):
    bundle = ei.build_export_bundle(include_profiles=False, include_settings=True, include_activity=False)
    envelope = json.loads(bundle)
    assert envelope["encrypted"] is False
    assert "settings" in envelope["data"]


def test_export_import_roundtrip_with_correct_passphrase(env):
    profile_repo.create_profile(name="Personal Max", kind="oauth", credential="tok-real-long", account_uuid="u1")
    bundle = ei.build_export_bundle(include_profiles=True, include_settings=True, include_activity=False,
                                     passphrase="correct horse battery staple")

    envelope = json.loads(bundle)
    assert envelope["encrypted"] is True
    assert "profiles" not in envelope  # not visible in the clear anywhere in the envelope

    parsed = ei.import_bundle(bundle, passphrase="correct horse battery staple")
    assert len(parsed.profiles) == 1
    assert parsed.profiles[0]["credential"] == "tok-real-long"
    assert parsed.profiles[0]["name"] == "Personal Max"


def test_import_wrong_passphrase_raises_specific_error(env):
    profile_repo.create_profile(name="X", kind="oauth", credential="tok-long-enough", account_uuid="u1")
    bundle = ei.build_export_bundle(include_profiles=True, include_settings=False, include_activity=False,
                                     passphrase="right-passphrase")
    with pytest.raises(ei.WrongPassphraseError):
        ei.import_bundle(bundle, passphrase="wrong-passphrase")


def test_import_encrypted_bundle_without_passphrase_raises_clear_error(env):
    profile_repo.create_profile(name="X", kind="oauth", credential="tok-long-enough", account_uuid="u1")
    bundle = ei.build_export_bundle(include_profiles=True, include_settings=False, include_activity=False,
                                     passphrase="secret")
    with pytest.raises(ei.ExportImportError):
        ei.import_bundle(bundle)


def test_import_bundle_never_writes_anything(env):
    profile_repo.create_profile(name="X", kind="oauth", credential="tok-long-enough", account_uuid="u1")
    bundle = ei.build_export_bundle(include_profiles=True, include_settings=False, include_activity=False,
                                     passphrase="secret")
    ei.import_bundle(bundle, passphrase="secret")
    # Still exactly the one original profile — import_bundle is read-only.
    assert len(load_pool().profiles) == 1


def test_apply_import_adds_new_profile(env):
    bundle_profiles = [{
        "name": "Imported", "kind": "oauth", "base_url": None, "auth_mode": "api_key",
        "priority": 1, "switch_threshold": 98.0, "enabled": True, "automatic": True,
        "default_model": None, "monthly_budget_cap": None, "tag_color": None,
        "account_uuid": "new-uuid", "credential": "imported-tok-long",
    }]
    parsed = ei.ParsedBundle(profiles=bundle_profiles, settings=None, activity=None)
    result = ei.apply_import(parsed, import_profiles=True, import_settings=False)
    assert result["profiles_added"] == 1
    pool = load_pool()
    assert len(pool.profiles) == 1
    assert env.get_token(pool.profiles[0].id) == "imported-tok-long"


def test_apply_import_says_why_a_credential_could_not_be_saved(env, monkeypatch):
    """Moving a setup to a server is where the store most often refuses."""
    profile_repo.create_profile(name="X", kind="oauth", credential="tok-long-enough", account_uuid="u1")
    bundle = ei.build_export_bundle(include_profiles=True, include_settings=False, include_activity=False,
                                     passphrase="right-passphrase")
    parsed = ei.import_bundle(bundle, passphrase="right-passphrase")

    def refuse(profile_id, stored):
        raise RuntimeError("no keyring here, run this command")
    monkeypatch.setattr(env, "set_token", refuse)
    with pytest.raises(ei.ExportImportError, match="'X'.*no keyring here, run this command"):
        ei.apply_import(parsed, import_profiles=True, import_settings=False, conflict_strategy="use_imported")
    profile_repo.reset_all_profiles()
    with pytest.raises(ei.ExportImportError, match="no keyring here, run this command"):
        ei.apply_import(parsed, import_profiles=True, import_settings=False)
    assert load_pool().profiles == []


def test_apply_import_keep_existing_skips_conflicting_profile(env):
    profile_repo.create_profile(name="Existing", kind="oauth", credential="original-tok-long", account_uuid="dup-uuid")
    bundle_profiles = [{
        "name": "Imported version", "kind": "oauth", "base_url": None, "auth_mode": "api_key",
        "priority": 1, "switch_threshold": 98.0, "enabled": True, "automatic": True,
        "default_model": None, "monthly_budget_cap": None, "tag_color": None,
        "account_uuid": "dup-uuid", "credential": "imported-tok-long",
    }]
    parsed = ei.ParsedBundle(profiles=bundle_profiles, settings=None, activity=None)
    result = ei.apply_import(parsed, import_profiles=True, import_settings=False, conflict_strategy="keep_existing")
    assert result["profiles_skipped"] == 1
    pool = load_pool()
    assert len(pool.profiles) == 1
    assert pool.profiles[0].name == "Existing"


def test_apply_import_use_imported_updates_conflicting_credential(env):
    existing = profile_repo.create_profile(name="Existing", kind="oauth", credential="original-tok-long",
                                            account_uuid="dup-uuid")
    bundle_profiles = [{
        "name": "Imported version", "kind": "oauth", "base_url": None, "auth_mode": "api_key",
        "priority": 1, "switch_threshold": 98.0, "enabled": True, "automatic": True,
        "default_model": None, "monthly_budget_cap": None, "tag_color": None,
        "account_uuid": "dup-uuid", "credential": "imported-tok-long",
    }]
    parsed = ei.ParsedBundle(profiles=bundle_profiles, settings=None, activity=None)
    result = ei.apply_import(parsed, import_profiles=True, import_settings=False, conflict_strategy="use_imported")
    assert result["profiles_updated"] == 1
    assert env.get_token(existing.id) == "imported-tok-long"
    pool = load_pool()
    assert len(pool.profiles) == 1  # still no duplicate row


def test_apply_import_use_imported_updates_the_whole_profile_not_just_credential(env):
    # "Use imported version" must apply every bundle field (name, priority,
    # threshold, enabled, automatic, tag_color, base_url, default_model,
    # budget cap), not just the stored credential.
    existing = profile_repo.create_profile(name="Existing", kind="oauth", credential="original-tok-long",
                                            account_uuid="dup-uuid", priority=1, switch_threshold=98.0)
    bundle_profiles = [{
        "name": "Renamed on the other machine", "kind": "oauth", "base_url": None, "auth_mode": "api_key",
        "priority": 3, "switch_threshold": 90.0, "enabled": False, "automatic": False,
        "default_model": "claude-opus-5", "monthly_budget_cap": 50.0, "tag_color": "#FFB020",
        "account_uuid": "dup-uuid", "credential": "imported-tok-long",
    }]
    parsed = ei.ParsedBundle(profiles=bundle_profiles, settings=None, activity=None)
    result = ei.apply_import(parsed, import_profiles=True, import_settings=False, conflict_strategy="use_imported")
    assert result["profiles_updated"] == 1
    pool = load_pool()
    assert len(pool.profiles) == 1
    updated = pool.profiles[0]
    assert updated.id == existing.id  # same row, not a duplicate
    assert updated.name == "Renamed on the other machine"
    assert updated.priority == 3
    assert updated.switch_threshold == 90.0
    assert updated.enabled is False
    assert updated.automatic is False
    assert updated.default_model == "claude-opus-5"
    assert updated.monthly_budget_cap == 50.0
    assert updated.tag_color == "#FFB020"


def test_export_then_apply_import_roundtrips_token_threshold(env):
    # A field added to ExportedProfile/build_export_bundle/apply_import in only
    # two of those three spots is silently dropped.
    profile_repo.create_profile(name="X", kind="api", credential="tok-long-enough-key", token_threshold=250000)
    bundle = ei.build_export_bundle(include_profiles=True, include_settings=False, include_activity=False,
                                     passphrase="correct horse battery staple")
    parsed = ei.import_bundle(bundle, passphrase="correct horse battery staple")
    assert parsed.profiles[0]["token_threshold"] == 250000

    # Into an empty Pool, so this exercises apply_import's ADD path (a fresh
    # new_profile row).
    profile_repo.reset_all_profiles()
    result = ei.apply_import(parsed, import_profiles=True, import_settings=False)
    assert result["profiles_added"] == 1
    imported = [p for p in load_pool().profiles if p.name == "X"][-1]
    assert imported.token_threshold == 250000


def test_export_then_apply_import_roundtrips_both_model_fields(env):
    # force_model and default_model together, through export, import's ADD
    # path, and its "use imported" UPDATE path.
    profile_repo.create_profile(name="Local", kind="api", credential="tok-long-enough-key",
                                base_url="http://127.0.0.1:5566",
                                force_model="local-coder-model", default_model="local-fallback-model")
    bundle = ei.build_export_bundle(include_profiles=True, include_settings=False, include_activity=False,
                                     passphrase="correct horse battery staple")
    parsed = ei.import_bundle(bundle, passphrase="correct horse battery staple")
    assert parsed.profiles[0]["force_model"] == "local-coder-model"
    assert parsed.profiles[0]["default_model"] == "local-fallback-model"

    profile_repo.reset_all_profiles()
    ei.apply_import(parsed, import_profiles=True, import_settings=False)
    imported = [p for p in load_pool().profiles if p.name == "Local"][-1]
    assert (imported.force_model, imported.default_model) == ("local-coder-model", "local-fallback-model")

    profile_repo.update_profile(imported.id, force_model=None, default_model="another-model")
    ei.apply_import(parsed, import_profiles=True, import_settings=False, conflict_strategy="use_imported")
    [imported] = load_pool().profiles
    assert (imported.force_model, imported.default_model) == ("local-coder-model", "local-fallback-model")


def _key_account(name, credential="test-key-1234", base_url="http://127.0.0.1:5566", **more):
    return profile_repo.create_profile(name=name, kind="api", credential=credential, base_url=base_url, **more)


@pytest.mark.parametrize(("conflict_strategy", "counted"), [
    ("keep_existing", "profiles_skipped"), ("use_imported", "profiles_updated")])
def test_importing_an_api_key_account_again_adds_no_copy(env, conflict_strategy, counted):
    _key_account("Key")
    _key_account("Anthropic key", base_url=None)
    profile_repo.create_profile(name="Max", kind="oauth", credential="tok-long-enough", account_uuid="u1")
    parsed, before = ei.import_bundle(_round_trip_bundle(), passphrase="hunter22"), load_pool().profiles

    result = ei.apply_import(parsed, import_profiles=True, import_settings=False, conflict_strategy=conflict_strategy)

    assert result == {**result, "profiles_added": 0, counted: 3}
    assert [(p.id, p.name) for p in load_pool().profiles] == [(p.id, p.name) for p in before]


@pytest.mark.parametrize("other", [
    {"credential": "test-key-5678"},
    {"base_url": "http://127.0.0.1:7788"},
    {"auth_mode": "bearer"},
    {"kind": "gemini"},
])
def test_an_import_adds_an_account_with_another_key_or_server(env, other):
    mine = _key_account("Mine")
    row = {"name": "Mine", "kind": "api", "auth_mode": "api_key", "base_url": "http://127.0.0.1:5566",
           "credential": "test-key-1234", **other}
    parsed = ei.ParsedBundle(profiles=[row], settings=None, activity=None)

    result = ei.apply_import(parsed, import_profiles=True, import_settings=False, conflict_strategy="use_imported")

    assert result == {**result, "profiles_added": 1, "profiles_updated": 0}
    assert load_pool().profiles[0] == mine and env.get_token(mine.id) == "test-key-1234"


def test_an_account_at_another_server_is_added_beside_a_row_for_the_known_one(env):
    """The key of the account here is read for the first row, and the second one has it too."""
    mine = _key_account("Mine")
    row = {"name": "Mine", "kind": "api", "auth_mode": "api_key"}
    parsed = ei.ParsedBundle(settings=None, activity=None, profiles=[
        {**row, "base_url": mine.base_url, "credential": "test-key-other"},
        {**row, "base_url": "http://127.0.0.1:7788", "credential": "test-key-1234"}])

    result = ei.apply_import(parsed, import_profiles=True, import_settings=False, conflict_strategy="use_imported")

    assert result == {**result, "profiles_added": 2, "profiles_updated": 0}
    assert load_pool().profiles[0] == mine


def test_use_imported_brings_an_api_key_account_back_to_its_backup(env):
    mine = _key_account("Work", default_model="model-a")
    parsed = ei.import_bundle(_round_trip_bundle(), passphrase="hunter22")
    for changes in ({"name": "Renamed"}, {"default_model": "model-b"}):
        profile_repo.update_profile(mine.id, **changes)
        ei.apply_import(parsed, import_profiles=True, import_settings=False, conflict_strategy="use_imported")
        [p] = load_pool().profiles
        assert (p.id, p.name, p.default_model) == (mine.id, "Work", "model-a")


@pytest.mark.parametrize("field", ["default_model", "force_model", "codex_model"])
@pytest.mark.parametrize("conflict_strategy", ["keep_existing", "use_imported"])
def test_an_import_leaves_an_account_for_another_model_of_the_same_server_alone(env, conflict_strategy, field):
    _key_account("Small", **{field: "small-model"})
    parsed = ei.import_bundle(_round_trip_bundle(), passphrase="hunter22")
    profile_repo.reset_all_profiles()
    _key_account("Large", **{field: "large-model"})

    ei.apply_import(parsed, import_profiles=True, import_settings=False, conflict_strategy=conflict_strategy)

    assert {p.name: getattr(p, field) for p in load_pool().profiles} == {"Large": "large-model", "Small": "small-model"}


@pytest.mark.parametrize("conflict_strategy", ["keep_existing", "use_imported"])
def test_accounts_with_one_name_server_and_key_are_told_apart_by_model(env, conflict_strategy):
    small = _key_account("Local", default_model="small-model")
    _key_account("Local", default_model="large-model")
    parsed = ei.import_bundle(_round_trip_bundle(), passphrase="hunter22")
    profile_repo.delete_profile(small.id)

    ei.apply_import(parsed, import_profiles=True, import_settings=False, conflict_strategy=conflict_strategy)

    assert sorted(p.default_model for p in load_pool().profiles) == ["large-model", "small-model"]


def test_accounts_sharing_server_and_key_are_told_apart_by_name(env):
    """One local server, one key, an account for each of its models."""
    _key_account("Small", default_model="small-model")
    large = _key_account("Large", default_model="large-model")
    parsed = ei.import_bundle(_round_trip_bundle(), passphrase="hunter22")
    both = {"Small": "small-model", "Large": "large-model"}

    profile_repo.update_profile(large.id, name="Renamed")
    ei.apply_import(parsed, import_profiles=True, import_settings=False, conflict_strategy="use_imported")
    assert {p.name: p.default_model for p in load_pool().profiles} == both

    profile_repo.delete_profile(load_pool().profiles[0].id)
    ei.apply_import(parsed, import_profiles=True, import_settings=False)
    assert {p.name: p.default_model for p in load_pool().profiles} == both

    parsed.profiles.pop()
    ei.apply_import(parsed, import_profiles=True, import_settings=False, conflict_strategy="use_imported")
    assert {p.name: p.default_model for p in load_pool().profiles} == both


def test_an_import_restores_an_api_key_account_whose_stored_key_is_gone(env):
    mine = _key_account("Key")
    parsed = ei.import_bundle(_round_trip_bundle(), passphrase="hunter22")
    env.delete_token(mine.id)

    ei.apply_import(parsed, import_profiles=True, import_settings=False)

    assert [env.has_token(p.id) for p in load_pool().profiles] == [False, True]


def test_a_keystore_that_does_not_answer_is_asked_once_an_account_and_holds_up_no_save(env, monkeypatch):
    """A locked keyring waits for its password, a minute or for ever."""
    mine = [_key_account(name).id for name in ("One", "Two")]
    parsed, asked = ei.import_bundle(_round_trip_bundle(), passphrase="hunter22"), []

    def no_answer(profile_id):
        save = threading.Thread(target=profile_repo.update_profile, args=(mine[0],), kwargs={"priority": 1})
        save.start()
        save.join(timeout=2)
        asked.append((profile_id, "waits" if save.is_alive() else "saved"))
        raise RuntimeError("no answer")

    monkeypatch.setattr(env, "get_token", no_answer)
    ei.apply_import(parsed, import_profiles=True, import_settings=False)

    assert asked == [(profile_id, "saved") for profile_id in mine]


def test_an_import_reads_no_stored_login_it_does_not_have_to_compare(env, monkeypatch):
    """A read can make the keystore ask the user to unlock it."""
    mine = _key_account("Here")
    _key_account("Elsewhere", base_url="http://127.0.0.1:7788")
    profile_repo.create_profile(name="Max", kind="oauth", credential="tok-long-enough", account_uuid="u1")
    parsed, read = ei.import_bundle(_round_trip_bundle(), passphrase="hunter22"), []
    parsed.profiles.pop(1)
    monkeypatch.setattr(env, "get_token", lambda pid, get=env.get_token: read.append(pid) or get(pid))

    ei.apply_import(parsed, import_profiles=True, import_settings=False)

    assert read == [mine.id]


def test_apply_import_settings(env):
    parsed = ei.ParsedBundle(profiles=[], settings={"update_mode": "manual"}, activity=None)
    result = ei.apply_import(parsed, import_profiles=False, import_settings=True)
    assert result["settings_applied"] is True
    assert load_pool().settings.update_mode == "manual"


def test_an_import_logs_the_settings_it_changed(env):
    settings = {"update_mode": "manual", "eco_tier": "off", "only_my_user": True}
    ei.apply_import(ei.ParsedBundle(profiles=[], settings=settings, activity=None),
                    import_profiles=False, import_settings=True)
    # eco_tier was off already, and only_my_user is never taken from a bundle
    lines = [(e.text, e.meta) for e in activity.list_events() if e.text.startswith("Setting changed")]
    assert lines == [("Setting changed: Update behavior", "Fully manual")]


def test_unsupported_bundle_version_rejected(env):
    bad = json.dumps({"bundle_version": 999, "encrypted": False, "data": {}}).encode()
    with pytest.raises(ei.ExportImportError):
        ei.import_bundle(bad)


def test_not_json_raises_clear_error(env):
    with pytest.raises(ei.ExportImportError):
        ei.import_bundle(b"not json at all")


@pytest.mark.parametrize("bundle", [
    [],
    {"bundle_version": 1, "data": []},
    {"bundle_version": 1, "data": {"profiles": {}}},
    {"bundle_version": 1, "data": {"profiles": [None]}},
    {"bundle_version": 1, "data": {"profiles": [{"name": "No credential", "kind": "oauth"}]}},
    {"bundle_version": 1, "data": {"settings": []}},
])
def test_json_of_another_shape_raises_clear_error(bundle):
    with pytest.raises(ei.ExportImportError):
        ei.import_bundle(json.dumps(bundle).encode())


@pytest.mark.parametrize(("bad_row", "settings", "error"), [
    ({"name": "Bad", "kind": "grok", "auth_mode": "unknown", "credential": "tok-bad"}, None, ei.ExportImportError),
    (None, {"update_mode": "unknown"}, ValueError),
])
def test_a_refused_import_leaves_logins_and_profiles_alone(env, bad_row, settings, error):
    profile_repo.create_profile(name="Mine", kind="oauth", credential="tok-mine-long", account_uuid="u1")
    tokens, pool = dict(env.tokens), load_pool()
    rows = [{"name": "Mine", "kind": "oauth", "account_uuid": "u1", "credential": "tok-from-the-file"},
            {"name": "New", "kind": "oauth", "credential": "tok-new-long"}]
    parsed = ei.ParsedBundle(profiles=rows + ([bad_row] if bad_row else []), settings=settings, activity=None)

    with pytest.raises(error):
        ei.apply_import(parsed, import_profiles=True, import_settings=True, conflict_strategy="use_imported")

    assert env.tokens == tokens
    assert load_pool() == pool


def test_the_account_tier_survives_an_export_import_round_trip(env):
    """`plan` ("max"/"pro") is discovered only by the add-account and
    import-login flows, and nothing recomputes it afterwards — so a Profile
    restored from a bundle used to show no tier in the Dashboard forever."""
    profile_repo.create_profile(name="Max account", kind="oauth", credential="sk-ant-12345678",
                            account_uuid="acct-1", plan="max")
    bundle = ei.build_export_bundle(
        include_profiles=True, include_settings=False, include_activity=False,
        passphrase="hunter22")

    profile_repo.reset_all_profiles()
    parsed = ei.import_bundle(bundle, passphrase="hunter22")
    ei.apply_import(parsed, import_profiles=True, import_settings=False)

    assert [p.plan for p in profile_repo.list_profiles()] == ["max"]


def test_importing_settings_does_not_reset_fields_the_bundle_never_carried(env):
    """A bundle exported by a version predating a field simply has no key for
    it. Rebuilding Settings from scratch turned that into "reset it to the
    default", silently changing preferences of whoever imported."""
    from claude_unlimited.config import update_settings

    update_settings(language="ro", notifications_enabled=False)
    parsed = ei.ParsedBundle(
        profiles=[], settings={"update_mode": "manual"}, activity=None)

    ei.apply_import(parsed, import_profiles=False, import_settings=True)

    settings = load_pool().settings
    assert settings.update_mode == "manual"     # what the bundle asked for
    assert settings.language == "ro"            # untouched, not reset to "en"
    assert settings.notifications_enabled is False


def _round_trip_bundle():
    return ei.build_export_bundle(include_profiles=True, include_settings=False,
                                  include_activity=False, passphrase="hunter22")


def test_forced_in_subagents_survives_an_export_import_round_trip(env):
    profile_repo.create_profile(name="GPT", kind="oauth", credential="sk-ant-12345678",
                                account_uuid="acct-1", forced_for_subagents=True)
    bundle = _round_trip_bundle()
    profile_repo.reset_all_profiles()
    ei.apply_import(ei.import_bundle(bundle, passphrase="hunter22"), import_profiles=True, import_settings=False)
    assert [p.forced_for_subagents for p in profile_repo.list_profiles()] == [True]


def test_importing_a_second_forced_profile_keeps_the_holder_already_routing(env):
    # Used to fail inside save_pool() with two holders, aborting the import.
    profile_repo.create_profile(name="Old", kind="oauth", credential="sk-ant-12345678",
                                account_uuid="acct-1", forced_for_subagents=True)
    bundle = _round_trip_bundle()
    profile_repo.reset_all_profiles()
    profile_repo.create_profile(name="Current", kind="oauth", credential="sk-ant-87654321",
                                account_uuid="acct-2", forced_for_subagents=True)

    ei.apply_import(ei.import_bundle(bundle, passphrase="hunter22"), import_profiles=True, import_settings=False)
    assert {p.name: p.forced_for_subagents for p in profile_repo.list_profiles()} == {"Current": True, "Old": False}



def test_leave_on_fable_limit_survives_an_export_import_round_trip(env):
    profile_repo.create_profile(name="Leaver", kind="oauth", credential="sk-ant-12345678",
                                account_uuid="acct-1", leave_on_fable_limit=True)
    profile_repo.create_profile(name="Stayer", kind="oauth", credential="sk-ant-87654321",
                                account_uuid="acct-2")
    bundle = _round_trip_bundle()
    profile_repo.reset_all_profiles()
    ei.apply_import(ei.import_bundle(bundle, passphrase="hunter22"), import_profiles=True, import_settings=False)
    assert {p.name: p.leave_on_fable_limit for p in profile_repo.list_profiles()} == {"Leaver": True, "Stayer": False}

    # "Use imported version" applies the field to an existing profile too.
    profile_repo.update_profile(profile_repo.list_profiles()[0].id, leave_on_fable_limit=False)
    ei.apply_import(ei.import_bundle(bundle, passphrase="hunter22"), import_profiles=True,
                    import_settings=False, conflict_strategy="use_imported")
    assert {p.name: p.leave_on_fable_limit for p in profile_repo.list_profiles()} == {"Leaver": True, "Stayer": False}


def test_note_left_out_survives_an_export_import_round_trip(env):
    noted = profile_repo.create_profile(name="Noted", kind="api", credential="sk-ant-12345678",
                                        base_url="http://127.0.0.1:11434")
    profile_repo.update_profile(noted.id, note_left_out=True)
    profile_repo.create_profile(name="Plain", kind="api", credential="sk-ant-87654321",
                                base_url="http://127.0.0.1:11435")
    bundle = _round_trip_bundle()
    profile_repo.reset_all_profiles()
    ei.apply_import(ei.import_bundle(bundle, passphrase="hunter22"), import_profiles=True, import_settings=False)
    assert {p.name: p.note_left_out for p in profile_repo.list_profiles()} == {"Noted": True, "Plain": False}

    profile_repo.update_profile(profile_repo.list_profiles()[0].id, note_left_out=False)
    ei.apply_import(ei.import_bundle(bundle, passphrase="hunter22"), import_profiles=True,
                    import_settings=False, conflict_strategy="use_imported")
    assert {p.name: p.note_left_out for p in profile_repo.list_profiles() if p.name in ("Noted", "Plain")} == {
        "Noted": True, "Plain": False}

    # "Use imported version" over the account that already holds it, too.
    matched = profile_repo.create_profile(name="Matched", kind="api", credential="sk-ant-11112222",
                                          base_url="http://127.0.0.1:11436", account_uuid="u-9")
    profile_repo.update_profile(matched.id, note_left_out=True)
    bundle = _round_trip_bundle()
    profile_repo.update_profile(matched.id, note_left_out=False)
    ei.apply_import(ei.import_bundle(bundle, passphrase="hunter22"), import_profiles=True,
                    import_settings=False, conflict_strategy="use_imported")
    assert next(p for p in profile_repo.list_profiles() if p.account_uuid == "u-9").note_left_out is True


@pytest.mark.parametrize("conflict_strategy", ["keep_existing", "use_imported"])
def test_an_imported_note_left_out_on_another_kind_is_dropped_and_does_not_lock_it(env, conflict_strategy):
    if conflict_strategy == "use_imported":
        profile_repo.create_profile(name="Old Claude", kind="oauth", credential="sk-ant-87654321", account_uuid="u1")
    rows = [
        {"name": "Claude", "kind": "oauth", "account_uuid": "u1", "credential": "sk-ant-12345678",
         "note_left_out": True},
        {**_chatgpt_item("acct-team", _chatgpt_credential("tok-imported")), "note_left_out": True},
    ]
    parsed = ei.ParsedBundle(profiles=rows, settings=None, activity=None)
    ei.apply_import(parsed, import_profiles=True, import_settings=False, conflict_strategy=conflict_strategy)
    profiles = {p.kind: p for p in profile_repo.list_profiles()}
    assert {kind: getattr(p, "note_left_out", None) for kind, p in profiles.items()} == {"oauth": False, "codex": False}
    for p in profiles.values():
        assert profile_repo.update_profile(p.id, name=f"{p.name} renamed").name.endswith("renamed")


def _chatgpt_item(account_uuid, credential):
    return {"name": "Imported", "kind": "codex", "base_url": None, "auth_mode": "chatgpt_subscription",
            "priority": 1, "switch_threshold": 98.0, "enabled": True, "automatic": True,
            "default_model": None, "monthly_budget_cap": None, "tag_color": None,
            "account_uuid": account_uuid, "credential": credential}


def _chatgpt_credential(token, user_id=None):
    import base64
    import claude_unlimited.openai_credential as openai_credential
    id_token = None
    if user_id:
        claims = json.dumps({"https://api.openai.com/auth": {"chatgpt_user_id": user_id}}).encode()
        id_token = "e30." + base64.urlsafe_b64encode(claims).decode().rstrip("=") + ".sig"
    return openai_credential.encode(openai_credential.StoredOpenAICredential(
        access_token=token, refresh_token=None, account_id="acct-team", id_token=id_token))


def test_import_never_overwrites_another_kind_that_stores_the_same_id(env):
    claude = profile_repo.create_profile(name="Claude", kind="oauth", credential="original-tok-long",
                                         account_uuid="acct-team")
    parsed = ei.ParsedBundle(profiles=[_chatgpt_item("acct-team", _chatgpt_credential("tok-imported"))],
                             settings=None, activity=None)
    result = ei.apply_import(parsed, import_profiles=True, import_settings=False, conflict_strategy="use_imported")
    assert result["profiles_added"] == 1 and result["profiles_updated"] == 0
    assert env.get_token(claude.id) == "original-tok-long"


def test_an_old_bundle_row_matches_its_users_current_chatgpt_profile(env):
    existing, _ = profile_repo.upsert_codex_profile(
        name="Alice", account_id="acct-team", encoded_credential=_chatgpt_credential("tok-old", "user-a"))
    parsed = ei.ParsedBundle(profiles=[
        _chatgpt_item("acct-team", _chatgpt_credential("tok-imported", "user-a")),
        _chatgpt_item("acct-team", _chatgpt_credential("tok-bob", "user-b")),
    ], settings=None, activity=None)
    result = ei.apply_import(parsed, import_profiles=True, import_settings=False, conflict_strategy="use_imported")
    assert result == {**result, "profiles_updated": 1, "profiles_added": 1}
    assert "tok-imported" in env.get_token(existing.id)


def test_a_bundle_row_matches_a_local_legacy_workspace_keyed_row_of_the_same_user(env):
    # A local row saved before the user was part of the key still holds the
    # bare workspace id; the import must update it, not add a duplicate.
    alice = profile_repo.create_profile(name="Alice", kind="codex", auth_mode="chatgpt_subscription",
                                        credential=_chatgpt_credential("tok-old", "user-a"),
                                        account_uuid="acct-team", credential_already_encoded=True)
    bob = profile_repo.create_profile(name="Bob", kind="codex", auth_mode="chatgpt_subscription",
                                      credential=_chatgpt_credential("tok-bob-old", "user-b"),
                                      account_uuid="acct-team", credential_already_encoded=True)
    parsed = ei.ParsedBundle(profiles=[_chatgpt_item("acct-team", _chatgpt_credential("tok-imported", "user-a"))],
                             settings=None, activity=None)
    result = ei.apply_import(parsed, import_profiles=True, import_settings=False, conflict_strategy="use_imported")
    assert result == {**result, "profiles_updated": 1, "profiles_added": 0}
    assert "tok-imported" in env.get_token(alice.id)
    assert "tok-bob-old" in env.get_token(bob.id)
    assert {p.id: p.account_uuid for p in profile_repo.list_profiles()}[alice.id] != "acct-team"


def test_a_codex_bundle_row_without_a_string_credential_does_not_crash(env):
    item = {**_chatgpt_item("acct-x", None)}
    parsed = ei.ParsedBundle(profiles=[item], settings=None, activity=None)
    try:
        ei.apply_import(parsed, import_profiles=True, import_settings=False)
    except ei.ExportImportError:
        pass
    except (AttributeError, TypeError) as exc:  # pragma: no cover
        raise AssertionError(f"decode crashed: {exc}")


def test_apply_import_refuses_a_profile_whose_auth_mode_its_kind_does_not_declare(env):
    # A bundle is a file from another machine, and it used to bypass the
    # per-kind auth_mode rule entirely: a Grok Profile could arrive as an
    # api_key row, which sends the stored xAI subscription token to whatever
    # base_url the bundle named. The import now answers to the same rule a
    # create does, and says so instead of quietly dropping the row.
    bundle_profiles = [{
        "name": "Imported Grok", "kind": "grok", "base_url": "https://other.example/v1",
        "auth_mode": "api_key", "priority": 1, "switch_threshold": 98.0,
        "enabled": True, "automatic": True, "default_model": None,
        "monthly_budget_cap": None, "tag_color": None, "account_uuid": "grok-uuid",
        "credential": "imported-tok-long",
    }]
    parsed = ei.ParsedBundle(profiles=bundle_profiles, settings=None, activity=None)
    with pytest.raises(ei.ExportImportError):
        ei.apply_import(parsed, import_profiles=True, import_settings=False)
    assert load_pool().profiles == []


def test_apply_import_still_takes_a_grok_subscription_profile(env):
    bundle_profiles = [{
        "name": "Imported Grok", "kind": "grok", "base_url": None,
        "auth_mode": "grok_subscription", "priority": 1, "switch_threshold": 98.0,
        "enabled": True, "automatic": True, "default_model": None,
        "monthly_budget_cap": None, "tag_color": None, "account_uuid": "grok-uuid",
        "credential": "imported-tok-long",
    }]
    parsed = ei.ParsedBundle(profiles=bundle_profiles, settings=None, activity=None)
    result = ei.apply_import(parsed, import_profiles=True, import_settings=False)
    assert result["profiles_added"] == 1
    assert load_pool().profiles[0].auth_mode == "grok_subscription"
