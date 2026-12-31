import json
import threading
import urllib.error
import urllib.request

import pytest

import claude_unlimited.config as config
import claude_unlimited.daemon as daemon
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
def running_server(monkeypatch, tmp_path):
    monkeypatch.setattr(profile_repo, "secret_store", FakeSecretStore())
    monkeypatch.setattr("claude_unlimited.config.APP_DIR", tmp_path)
    monkeypatch.setattr("claude_unlimited.config.CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr("claude_unlimited.gateway.runtime_state.RUNTIME_STATE_FILE", tmp_path / "runtime_state.json")
    monkeypatch.setattr("claude_unlimited.activity.APP_DIR", tmp_path)
    monkeypatch.setattr("claude_unlimited.activity.ACTIVITY_FILE", tmp_path / "activity.jsonl")

    server = daemon.make_server(host="127.0.0.1", port=0)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{port}", daemon._CSRF_TOKEN, tmp_path
    finally:
        server.shutdown()
        t.join(timeout=2)
        server.server_close()


def _request(url, method="GET", body=None, headers=None):
    headers = headers or {}
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_get_settings_defaults(running_server):
    base, _, _ = running_server
    status, body = _request(f"{base}/api/settings")
    assert status == 200
    assert body["settings"]["update_mode"] == "auto_download"


def test_patch_settings_updates_and_persists(running_server):
    base, token, _ = running_server
    status, body = _request(f"{base}/api/settings", "PATCH", {"update_mode": "manual"},
                             headers={"X-CSRF-Token": token})
    assert status == 200
    assert body["settings"]["update_mode"] == "manual"

    status, body = _request(f"{base}/api/settings")
    assert body["settings"]["update_mode"] == "manual"


def test_patch_settings_rejects_invalid_update_mode(running_server):
    base, token, _ = running_server
    status, body = _request(f"{base}/api/settings", "PATCH", {"update_mode": "yolo"},
                             headers={"X-CSRF-Token": token})
    assert status == 400


@pytest.mark.parametrize("method, path", [
    ("PATCH", "/api/settings"),
    ("PATCH", "/api/profiles/a"),
    ("POST", "/api/profiles"),
    ("POST", "/api/profiles/a/credential"),
    ("POST", "/api/service/install"),
    ("POST", "/api/update/install"),
    ("POST", "/api/export"),
    ("POST", "/api/import/preview"),
    ("POST", "/api/import/apply"),
])
@pytest.mark.parametrize("body", [["a"], "a"], ids=["list", "text"])
def test_a_body_that_is_not_an_object_gets_a_400(running_server, method, path, body):
    base, token, _ = running_server
    config.save_pool(config.Pool(profiles=[config.Profile(id="a", name="A", kind="oauth")]))
    status, answer = _request(base + path, method, body, headers={"X-CSRF-Token": token})
    assert (status, answer["message"]) == (400, "The request body must be a JSON object.")


def test_an_update_request_that_cannot_be_read_gets_a_400(running_server):
    base, token, _ = running_server
    req = urllib.request.Request(f"{base}/api/update/install", data=b"{bad", method="POST", headers={"X-CSRF-Token": token})
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(req, timeout=10)
    assert refused.value.code == 400


@pytest.mark.parametrize("padding,expected", [(0, 200), (1_000_000, 400)], ids=["read", "over-the-limit"])
def test_patch_settings_reads_a_body_sent_in_chunks(running_server, padding, expected):
    base, token, _ = running_server
    # A body urllib has no length for goes out with Transfer-Encoding: chunked.
    parts = iter([b'{"update_mode":', b" " * (padding or 1), b'"manual"}'])
    req = urllib.request.Request(f"{base}/api/settings", data=parts, method="PATCH", headers={"X-CSRF-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            status = resp.status
    except urllib.error.HTTPError as e:
        status = e.code
    assert status == expected
    _, body = _request(f"{base}/api/settings")
    assert (body["settings"]["update_mode"] == "manual") == (expected == 200)


def test_patch_settings_requires_csrf(running_server):
    base, _, _ = running_server
    status, body = _request(f"{base}/api/settings", "PATCH", {"update_mode": "manual"})
    assert status == 403


def test_distribute_sessions_default_is_off_and_round_trips(running_server):
    """It changes how every session consumes accounts, so it must ship OFF and
    only ever be on because someone turned it on."""
    base, token, _ = running_server
    status, body = _request(f"{base}/api/settings")
    assert body["settings"]["distribute_sessions_default"] is False

    status, body = _request(f"{base}/api/settings", "PATCH",
                             {"distribute_sessions_default": True},
                             headers={"X-CSRF-Token": token})
    assert status == 200
    assert body["settings"]["distribute_sessions_default"] is True

    _, body = _request(f"{base}/api/settings")
    assert body["settings"]["distribute_sessions_default"] is True

    _, body = _request(f"{base}/api/settings", "PATCH",
                        {"distribute_sessions_default": False},
                        headers={"X-CSRF-Token": token})
    assert body["settings"]["distribute_sessions_default"] is False


def test_get_locales_lists_available_and_current(running_server):
    base, _, _ = running_server
    status, body = _request(f"{base}/api/locales")
    assert status == 200
    assert "en" in body["available"]
    assert "es" in body["available"]
    assert body["current"] == "en"
    assert body["names"]["es"] == "Español"


def test_get_specific_locale_strings(running_server):
    base, _, _ = running_server
    status, body = _request(f"{base}/api/locales/es")
    assert status == 200
    assert body["strings"]["nav.overview"] == "Resumen"


def test_get_unknown_locale_404s(running_server):
    base, _, _ = running_server
    status, body = _request(f"{base}/api/locales/zz")
    assert status == 404
    assert body["error"] == "unknown_locale"


def test_get_locale_rejects_path_traversal(running_server):
    base, _, _ = running_server
    status, body = _request(f"{base}/api/locales/..%2F..%2F..%2Fetc%2Fpasswd")
    assert status == 404


def test_patch_settings_language_updates_and_persists(running_server):
    base, token, _ = running_server
    status, body = _request(f"{base}/api/settings", "PATCH", {"language": "es"},
                             headers={"X-CSRF-Token": token})
    assert status == 200
    assert body["settings"]["language"] == "es"

    status, body = _request(f"{base}/api/locales")
    assert body["current"] == "es"


def test_patch_settings_rejects_invalid_language(running_server):
    base, token, _ = running_server
    status, body = _request(f"{base}/api/settings", "PATCH", {"language": "not-a-real-locale"},
                             headers={"X-CSRF-Token": token})
    assert status == 400


def test_reset_removes_all_profiles_and_credentials(running_server):
    base, token, _ = running_server
    _request(f"{base}/api/profiles", "POST",
             {"name": "A", "kind": "oauth", "credential": "long-enough-token", "account_uuid": "u1"},
             headers={"X-CSRF-Token": token})
    _request(f"{base}/api/profiles", "POST",
             {"name": "B", "kind": "oauth", "credential": "long-enough-token", "account_uuid": "u2"},
             headers={"X-CSRF-Token": token})

    status, body = _request(f"{base}/api/reset", "POST", {}, headers={"X-CSRF-Token": token})
    assert status == 200
    assert body["removed"] == 2

    status, body = _request(f"{base}/api/profiles")
    assert body["profiles"] == []


def test_reset_requires_csrf(running_server):
    base, _, _ = running_server
    status, body = _request(f"{base}/api/reset", "POST", {})
    assert status == 403


def test_fable_limit_all_profiles_is_off_and_round_trips(running_server):
    """The global override for every profile's "leave when Fable is spent"
    switch. It moves sessions between accounts, so it ships OFF and is only
    ever on because someone turned it on."""
    base, token, _ = running_server
    status, body = _request(f"{base}/api/settings")
    assert body["settings"]["fable_limit_all_profiles"] is False
    # The retired pool-wide per-model-divert key is gone from the wire...
    retired = "model_limit_" + "routing"
    assert retired not in body["settings"]

    status, body = _request(f"{base}/api/settings", "PATCH",
                             {"fable_limit_all_profiles": True},
                             headers={"X-CSRF-Token": token})
    assert status == 200
    assert body["settings"]["fable_limit_all_profiles"] is True

    _, body = _request(f"{base}/api/settings")
    assert body["settings"]["fable_limit_all_profiles"] is True

    status, body = _request(f"{base}/api/settings", "PATCH",
                             {"fable_limit_all_profiles": "yes"},
                             headers={"X-CSRF-Token": token})
    assert status == 400

    # ...and is not a settings field any more.
    status, body = _request(f"{base}/api/settings", "PATCH", {retired: True},
                             headers={"X-CSRF-Token": token})
    assert status == 400


def test_context_1m_accepts_force_1m_and_the_preview_says_so(running_server):
    """The fourth value: 1M on every route. The preview carries the guard
    block only when a codex account is in the route, so on this empty pool
    it is just the decision."""
    base, csrf, _ = running_server
    status, body = _request(f"{base}/api/settings", "PATCH", {"context_1m": "force_1m"},
                            headers={"X-CSRF-Token": csrf})
    assert status == 200, body
    status, body = _request(f"{base}/api/settings")
    assert body["settings"]["context_1m"] == "force_1m"
    assert body["context_1m_preview"] == {"enabled": True, "reason": "forced_1m"}
    status, body = _request(f"{base}/api/settings", "PATCH", {"context_1m": "force_2m"},
                            headers={"X-CSRF-Token": csrf})
    assert status == 400


def _logged(base):
    """What Activity says about the settings, oldest first."""
    _, body = _request(f"{base}/api/activity?category=config")
    return [(e["text"], e["meta"]) for e in reversed(body["events"])]


@pytest.mark.parametrize("change,name,value", [
    ({"return_to_preferred": True}, "Go back to your first-choice account when it's free", "on"),
    ({"keep_usage_fresh": False}, "Keep usage up to date", "off"),
    ({"notify_rotated": True}, "Notifications → Profile rotated", "on"),
    ({"update_mode": "manual"}, "Update behavior", "Fully manual"),
    ({"eco_tier": "light"}, "ECO mode", "Light"),
    ({"speech_level": "ultra"}, "Speech level", "Ultra"),
    ({"context_1m": "prefer_200k"}, "Context window for cu code", "Prefer 200K"),
    ({"language": "de"}, "Dashboard language", "Deutsch"),
])
def test_a_changed_setting_is_one_activity_line_in_the_words_of_the_page(running_server, change, name, value):
    base, token, _ = running_server
    for _ in range(2):   # the second time nothing changes
        assert _request(f"{base}/api/settings", "PATCH", change, headers={"X-CSRF-Token": token})[0] == 200
    assert _logged(base) == [(f"Setting changed: {name}", value)]


def test_every_value_of_every_setting_can_be_logged(running_server):
    """A name or a choice without a text would only be a line that is missing."""
    from claude_unlimited import activity, config, i18n

    base, token, _ = running_server
    choices = {"update_mode": config.UPDATE_MODES, "eco_tier": config.ECO_TIERS, "speech_level": config.SPEECH_LEVELS,
               "context_1m": config.CONTEXT_1M_MODES, "language": i18n.list_locales()}
    tables = {"model_parity", "grok_model_parity", "gemini_model_parity"}
    # only_my_user=True asks which user the connection comes from: tests/test_only_my_user.py
    for field in set(config._SETTINGS_FIELDS) - tables - {"only_my_user"}:
        for value in choices.get(field, (True, False)):
            changes, lines = getattr(config.load_pool().settings, field) != value, len(_logged(base))
            status, body = _request(f"{base}/api/settings", "PATCH", {field: value}, headers={"X-CSRF-Token": token})
            assert (status, body["settings"][field]) == (200, value)
            assert len(_logged(base)) - lines == changes, f"{field}: {value}"
    config.update_settings(only_my_user=True)
    # Read here and not over HTTP: where no lookup of the user exists (Windows), the daemon now refuses everyone.
    last = activity.list_events()[0]
    assert (last.text, last.meta) == ("Setting changed: Only my user account", "on")


def test_settings_changed_together_get_a_line_each_and_a_refused_change_none(running_server):
    base, token, _ = running_server
    headers = {"X-CSRF-Token": token}
    assert _request(f"{base}/api/settings", "PATCH", {"eco_tier": "light", "speech_level": "loud"}, headers)[0] == 400
    assert _logged(base) == []
    _request(f"{base}/api/settings", "PATCH", {"eco_tier": "light", "speech_level": "off", "update_mode": "manual"}, headers)
    assert sorted(_logged(base)) == [("Setting changed: ECO mode", "Light"), ("Setting changed: Update behavior", "Fully manual")]


@pytest.mark.parametrize("field,path,target,column", [
    ("model_parity", "codex", "gpt-6.1-sol", "OpenAI/Codex model"),
    ("grok_model_parity", "grok", "grok-9", "Grok model"),
    ("gemini_model_parity", "gemini", "gemini-9", "Gemini model"),
])
def test_the_model_table_is_logged_as_the_rows_that_changed(running_server, field, path, target, column):
    base, token, _ = running_server
    text = f"Setting changed: Models parity → {column}"
    rows = _request(f"{base}/api/{path}/model-map")[1]["defaults"]

    def saved(table):
        _request(f"{base}/api/settings", "PATCH", {field: table}, headers={"X-CSRF-Token": token})
        return _logged(base)

    assert saved(rows) == []   # the page's Save without an edit: what applied already
    first, *others = rows
    log = saved([{**first, "model": target, "effort": "low"}, *others])
    assert log == [(text, f"{first['claude_model']} → {target} (effort low)")]
    assert saved([*others, {**first, "model": target, "effort": "low"}])[1:] == [(text, "order of the models")]
    assert saved(others)[2:] == [(text, f"{first['claude_model']} removed")]
    assert saved([])[3:] == [(text, f"{first['claude_model']} → {first['model']} (effort {first['effort']})")]


def test_the_effort_claude_is_told_shows_in_the_changed_row(running_server):
    base, token, _ = running_server
    row = {"claude_model": "claude-opus-5", "model": "gpt-6.1-sol", "effort": "high"}
    for claude_effort in (None, "xhigh"):
        _request(f"{base}/api/settings", "PATCH", {"model_parity": [{**row, "claude_effort": claude_effort}]},
                 headers={"X-CSRF-Token": token})
    assert _logged(base)[-1][1] == "claude-opus-5 → gpt-6.1-sol (effort high, Claude effort xhigh)"


def test_a_model_table_damaged_by_hand_can_be_replaced(running_server):
    """There is no reading the old rows to say which ones changed. The save counts, not the line."""
    base, token, app_dir = running_server
    (app_dir / "config.json").write_text(json.dumps(
        {"profiles": [], "settings": {"model_parity": [{"claude_model": 5, "model": "gpt-5.5"}]}}))
    rows = [{"claude_model": "claude-opus-5", "model": "gpt-6.1-sol", "effort": "low"}]
    status, body = _request(f"{base}/api/settings", "PATCH", {"model_parity": rows}, headers={"X-CSRF-Token": token})
    assert (status, body["settings"]["model_parity"]) == (200, rows)
