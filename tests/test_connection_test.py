import json

import pytest

from claude_unlimited import connection_test
from claude_unlimited.config import Pool, Profile, save_pool
from claude_unlimited.upstream import UpstreamResponse
from test_openai_bridge import FakeHTTPResponse, _cred, _install_fake_connections, _sse_body


class FakeConnection:
    def close(self):
        pass


class FakeSecretStore:
    def __init__(self, tokens):
        self.tokens = tokens

    def get_token(self, profile_id):
        return self.tokens[profile_id]


@pytest.fixture
def pool_env(monkeypatch, tmp_path):
    monkeypatch.setattr("claude_unlimited.config.APP_DIR", tmp_path)
    monkeypatch.setattr("claude_unlimited.config.CONFIG_FILE", tmp_path / "config.json")
    # test_connection()'s per-Profile throttle lives in a module-level dict, so
    # it leaks across tests in the same process unless reset here.
    monkeypatch.setattr(connection_test, "_last_test_at", {})
    save_pool(Pool(profiles=[
        Profile(id="a", name="A", kind="oauth", automatic=True, enabled=True, account_uuid="uuid-a"),
        Profile(id="b", name="B", kind="api", automatic=True, enabled=True, base_url="https://api.anthropic.com"),
    ]))
    return tmp_path


def test_successful_ping_reports_ok_and_timing(pool_env, monkeypatch):
    monkeypatch.setattr(connection_test, "secret_store", FakeSecretStore({"a": "tok-a"}))

    captured = {}

    def fake_send(req, timeout=None):
        captured["req"] = req
        body = json.dumps({"model": connection_test.TEST_MODEL}).encode()
        return UpstreamResponse(status=200, headers={}, body_chunks=iter([body]), connection=FakeConnection())

    monkeypatch.setattr(connection_test.upstream, "send", fake_send)

    result = connection_test.test_connection("a")

    assert result["ok"] is True
    assert result["status"] == 200
    assert isinstance(result["elapsed_ms"], int)
    assert result["model"] == connection_test.TEST_MODEL

    # The stored credential was used, and the account_uuid was embedded the way
    # Claude Code traffic embeds it (see proxy.py's docstring).
    req = captured["req"]
    assert req.headers["Authorization"] == "Bearer tok-a"
    sent_body = json.loads(req.body)
    assert sent_body["max_tokens"] == 1
    user_id = json.loads(sent_body["metadata"]["user_id"])
    assert user_id["account_uuid"] == "uuid-a"


def test_api_key_profile_never_gets_oauth_metadata(pool_env, monkeypatch):
    monkeypatch.setattr(connection_test, "secret_store", FakeSecretStore({"b": "sk-b"}))

    captured = {}

    def fake_send(req, timeout=None):
        captured["req"] = req
        return UpstreamResponse(status=200, headers={}, body_chunks=iter([b"{}"]), connection=FakeConnection())

    monkeypatch.setattr(connection_test.upstream, "send", fake_send)

    connection_test.test_connection("b")

    req = captured["req"]
    assert req.headers["x-api-key"] == "sk-b"
    assert "Authorization" not in req.headers
    sent_body = json.loads(req.body)
    assert "metadata" not in sent_body


def test_upstream_error_response_is_reported_not_raised(pool_env, monkeypatch):
    monkeypatch.setattr(connection_test, "secret_store", FakeSecretStore({"a": "tok-a"}))

    def fake_send(req, timeout=None):
        body = json.dumps({"error": {"message": "invalid x-api-key"}}).encode()
        return UpstreamResponse(status=401, headers={}, body_chunks=iter([body]), connection=FakeConnection())

    monkeypatch.setattr(connection_test.upstream, "send", fake_send)

    result = connection_test.test_connection("a")

    assert result["ok"] is False
    assert result["status"] == 401
    assert result["message"] == "invalid x-api-key"


def test_unknown_profile_raises(pool_env):
    with pytest.raises(connection_test.ConnectionTestError):
        connection_test.test_connection("does-not-exist")


def test_network_failure_raises_connection_test_error(pool_env, monkeypatch):
    monkeypatch.setattr(connection_test, "secret_store", FakeSecretStore({"a": "tok-a"}))

    def fake_send(req, timeout=None):
        raise OSError("connection reset")

    monkeypatch.setattr(connection_test.upstream, "send", fake_send)

    with pytest.raises(connection_test.ConnectionTestError):
        connection_test.test_connection("a")


CREATED = {"type": "response.created", "response": {"model": "gpt-6-luna"}}
DELTA = {"type": "response.output_text.delta", "delta": "pong"}


def _test_a_chatgpt_account(monkeypatch, response):
    save_pool(Pool(profiles=[Profile(id="c", name="C", kind="codex", automatic=True, enabled=True,
                                     auth_mode="chatgpt_subscription")]))
    monkeypatch.setattr(connection_test, "secret_store", FakeSecretStore({"c": _cred()}))
    conns = _install_fake_connections(monkeypatch, [response])
    return connection_test.test_connection("c"), conns[0]


@pytest.mark.parametrize("events,message", [
    ([CREATED, {"type": "response.failed", "response": {"error": {
        "code": "insufficient_quota", "message": "You exceeded your current quota."}}}],
     "You exceeded your current quota."),
    ([CREATED], "The provider's stream ended before the answer was complete."),
])
def test_a_stream_that_fails_after_its_200_is_not_a_working_connection(pool_env, monkeypatch, events, message):
    result, _ = _test_a_chatgpt_account(
        monkeypatch, FakeHTTPResponse(200, {"x-codex-plan-type": "plus"}, _sse_body(events)))
    assert result["ok"] is False
    assert (result["status"], result["message"]) == (200, message)
    assert result["headers"] == {"x-codex-plan-type": "plus"}     # the account's usage is read from these


def test_the_test_ends_with_the_first_piece_of_the_answer(pool_env, monkeypatch):
    # A whole answer can take long: ChatGPT is not told max_tokens.
    left = [CREATED, {"type": "response.output_item.added", "item": {"type": "message"}}, DELTA, DELTA, DELTA]

    class EventByEvent(FakeHTTPResponse):
        def read1(self, n):
            return _sse_body([left.pop(0)])

    result, conn = _test_a_chatgpt_account(monkeypatch, EventByEvent(200, {}, b""))
    assert left == [DELTA, DELTA] and conn.closed
    assert result["ok"] is True
    assert result["model"] == "gpt-6-luna"     # the one that answered


@pytest.mark.parametrize("response", [{}, {"model": None}])
def test_an_answer_that_names_no_model_shows_the_one_that_was_asked(pool_env, monkeypatch, response):
    result, _ = _test_a_chatgpt_account(monkeypatch, FakeHTTPResponse(200, {}, _sse_body([
        {"type": "response.created", "response": response}, {"type": "response.completed", "response": {}}])))
    assert (result["ok"], result["model"]) == (True, "gpt-6-luna")


def test_an_answer_that_is_complete_without_a_text_still_counts(pool_env, monkeypatch):
    result, _ = _test_a_chatgpt_account(monkeypatch, FakeHTTPResponse(200, {}, _sse_body([
        CREATED, {"type": "response.incomplete", "response": {"incomplete_details": {"reason": "max_output_tokens"}}}])))
    assert result["ok"] is True


@pytest.mark.parametrize("force,default,expected", [
    ("forced-m", "default-m", "forced-m"),     # real traffic sends the forced model
    (None, "default-m", "default-m"),
    (None, None, connection_test.TEST_MODEL),
])
def test_an_api_profile_is_probed_with_the_model_it_is_configured_for(pool_env, monkeypatch, force, default, expected):
    save_pool(Pool(profiles=[Profile(id="c", name="C", kind="api", automatic=True, enabled=True,
                                     base_url="http://127.0.0.1:8000", force_model=force,
                                     default_model=default)]))
    monkeypatch.setattr(connection_test, "secret_store", FakeSecretStore({"c": "sk-c"}))
    sent = {}

    def fake_send(req, timeout=None):
        sent["model"] = json.loads(req.body)["model"]
        return UpstreamResponse(status=200, headers={}, body_chunks=iter([b"{}"]), connection=FakeConnection())

    monkeypatch.setattr(connection_test.upstream, "send", fake_send)
    result = connection_test.test_connection("c")
    assert sent["model"] == expected
    assert result["model"] == expected


def test_a_network_failure_names_the_profiles_own_host(pool_env, monkeypatch):
    save_pool(Pool(profiles=[Profile(id="c", name="C", kind="api", automatic=True, enabled=True,
                                     base_url="http://127.0.0.1:8000")]))
    monkeypatch.setattr(connection_test, "secret_store", FakeSecretStore({"c": "sk-c"}))

    def fake_send(req, timeout=None):
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(connection_test.upstream, "send", fake_send)
    with pytest.raises(connection_test.ConnectionTestError, match="127.0.0.1"):
        connection_test.test_connection("c")
