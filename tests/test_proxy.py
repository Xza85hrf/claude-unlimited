import json

import pytest

from claude_unlimited.config import Profile
from claude_unlimited.proxy import (
    ANTHROPIC_DEFAULT_BASE_URL,
    CODEX_MAX_REQUEST_BYTES,
    MESSAGES_MAX_REQUEST_BYTES,
    RequestTooLarge,
    check_request_size,
    max_request_bytes,
    build_upstream_request,
    filter_response_headers,
    request_model,
    resolve_base_url,
    rewrite_model,
)


def oauth_profile(**kw):
    return Profile(id="a", name="Personal Max", kind="oauth", account_uuid="acct-123", **kw)


def api_profile(**kw):
    return Profile(id="b", name="API", kind="api", **kw)


def test_oauth_profile_always_resolves_to_anthropic_even_with_base_url_set():
    p = oauth_profile(base_url="https://should-be-ignored.example")
    assert resolve_base_url(p) == ANTHROPIC_DEFAULT_BASE_URL


def test_api_profile_uses_its_own_base_url():
    p = api_profile(base_url="https://gateway.example/v1")
    assert resolve_base_url(p) == "https://gateway.example/v1"


def test_api_profile_with_no_base_url_defaults_to_anthropic():
    p = api_profile(base_url=None)
    assert resolve_base_url(p) == ANTHROPIC_DEFAULT_BASE_URL


def test_the_query_goes_after_the_path_of_a_base_url():
    req = build_upstream_request(api_profile(base_url="https://gw.example/anthropic/"), "k", "GET", "/v1/files", {}, b"",
                                 query="after_id=x&limit=5")
    assert req.url == "https://gw.example/anthropic/v1/files?after_id=x&limit=5"


def test_strips_inbound_credential_and_hop_by_hop_headers():
    p = oauth_profile()
    req = build_upstream_request(
        p, "real-token-xyz", "POST", "/v1/messages",
        {"Authorization": "Bearer placeholder", "X-Api-Key": "placeholder", "Host": "claude.unlimited",
         "Connection": "keep-alive", "X-Custom": "keep-me"},
        b"{}",
    )
    # The placeholder client-side Authorization is replaced by the stored
    # credential: never both present, never the placeholder leaking upstream.
    assert req.headers["Authorization"] == "Bearer real-token-xyz"
    assert "X-Api-Key" not in req.headers
    assert "Host" not in req.headers
    assert "Connection" not in req.headers
    assert req.headers["X-Custom"] == "keep-me"


def test_strips_accept_encoding_so_upstream_responds_uncompressed():
    # Clients send Accept-Encoding (gzip/br) and Anthropic honors it, but
    # usage_tracking.py cannot parse compressed SSE bytes as text, so every
    # such request would record no usage. Dropping the header costs nothing on
    # a loopback proxy; the client still gets a valid, if larger, response.
    p = oauth_profile()
    req = build_upstream_request(
        p, "real-token-xyz", "POST", "/v1/messages",
        {"Accept-Encoding": "gzip, deflate, br", "X-Custom": "keep-me"},
        b"{}",
    )
    assert "Accept-Encoding" not in req.headers
    assert req.headers["X-Custom"] == "keep-me"


def test_oauth_profile_gets_bearer_auth_header():
    p = oauth_profile()
    req = build_upstream_request(p, "sk-real-oauth-token", "POST", "/v1/messages", {}, b"{}")
    assert req.headers["Authorization"] == "Bearer sk-real-oauth-token"
    assert "x-api-key" not in req.headers


def test_api_key_mode_gets_x_api_key_header_not_bearer():
    p = api_profile(auth_mode="api_key")
    req = build_upstream_request(p, "sk-ant-real-key", "POST", "/v1/messages", {}, b"{}")
    assert req.headers["x-api-key"] == "sk-ant-real-key"
    assert "Authorization" not in req.headers


def test_bearer_mode_gateway_gets_authorization_bearer():
    p = api_profile(auth_mode="bearer")
    req = build_upstream_request(p, "gw-token", "POST", "/v1/messages", {}, b"{}")
    assert req.headers["Authorization"] == "Bearer gw-token"


def test_account_uuid_rewritten_inside_nested_user_id_json_for_oauth():
    # metadata.user_id is itself a JSON-encoded string containing account_uuid,
    # not the account uuid directly. Other fields inside it must survive
    # untouched.
    p = Profile(id="a", name="Personal Max", kind="oauth", account_uuid="the-real-account-uuid")
    inner = json.dumps({"account_uuid": "stale-uuid", "session_id": "keep-me"})
    body = json.dumps({"model": "claude-sonnet-4-5", "metadata": {"user_id": inner}}).encode()
    req = build_upstream_request(p, "tok", "POST", "/v1/messages", {}, body)
    parsed = json.loads(req.body)
    inner_parsed = json.loads(parsed["metadata"]["user_id"])
    assert inner_parsed["account_uuid"] == "the-real-account-uuid"
    assert inner_parsed["session_id"] == "keep-me"
    assert req.headers["Content-Length"] == str(len(req.body))


def test_account_uuid_not_rewritten_for_api_kind_profiles():
    p = api_profile()
    inner = json.dumps({"account_uuid": "whatever"})
    body = json.dumps({"metadata": {"user_id": inner}}).encode()
    req = build_upstream_request(p, "tok", "POST", "/v1/messages", {}, body)
    assert req.body == body  # untouched — api-kind has no account_uuid concept


IDS = {"device_id": "dev-1", "account_uuid": "acct-1", "session_id": "ses-1"}


def _ids_body(user_id):
    return json.dumps({"model": "m", "metadata": {"user_id": user_id, "other": 1}, "messages": []}).encode()


@pytest.mark.parametrize("path", ["/v1/messages", "/v1/messages?beta=true", "/v1/messages/count_tokens"])
@pytest.mark.parametrize("base_url", ["https://openrouter.ai/api", "http://127.0.0.1:5566", "https://notanthropic.com"])
def test_another_provider_gets_neither_the_account_nor_the_device_id(base_url, path):
    req = build_upstream_request(api_profile(base_url=base_url), "tok", "POST", path, {}, _ids_body(json.dumps(IDS)))
    sent = json.loads(req.body)
    assert json.loads(sent["metadata"].pop("user_id")) == {"session_id": "ses-1"}
    assert sent == {"model": "m", "metadata": {"other": 1}, "messages": []}
    assert b"acct-1" not in req.body and b"dev-1" not in req.body
    assert req.headers["Content-Length"] == str(len(req.body))


@pytest.mark.parametrize("profile", [
    api_profile(), api_profile(base_url=""), api_profile(base_url="https://api.anthropic.com"),
    api_profile(base_url="https://API.Anthropic.com/")])
def test_an_api_account_at_anthropic_keeps_every_id(profile):
    body = _ids_body(json.dumps(IDS))
    assert build_upstream_request(profile, "tok", "POST", "/v1/messages", {}, body).body == body


@pytest.mark.parametrize("body", [
    _ids_body("user_device_id_account_uuid"), _ids_body(json.dumps(["account_uuid"])), _ids_body(json.dumps({"session_id": "device_id"})),
    _ids_body({"device_id": "dev-1"}), _ids_body(None), _ids_body("[" * 100_000 + "device_id"),
    b'{"metadata": "device_id"}', b'["device_id"]', b'{"device_id"', b"\xff device_id", b""])
def test_a_user_id_in_any_other_form_is_passed_on_as_it_came(body):
    req = build_upstream_request(api_profile(base_url="https://openrouter.ai/api"), "tok", "POST", "/v1/messages", {}, body)
    assert req.body == body


def test_account_uuid_rewrite_skipped_outside_v1_messages_path():
    p = oauth_profile()
    inner = json.dumps({"account_uuid": "stale"})
    body = json.dumps({"metadata": {"user_id": inner}}).encode()
    req = build_upstream_request(p, "tok", "POST", "/v1/oauth/token", {}, body)
    assert req.body == body


def test_non_json_body_passes_through_unchanged_not_a_crash():
    p = oauth_profile()
    req = build_upstream_request(p, "tok", "POST", "/v1/messages", {}, b"not json at all")
    assert req.body == b"not json at all"


def test_body_missing_metadata_passes_through_unchanged():
    p = oauth_profile()
    body = json.dumps({"model": "x"}).encode()
    req = build_upstream_request(p, "tok", "POST", "/v1/messages", {}, body)
    assert req.body == body


def test_user_id_not_a_json_string_passes_through_unchanged():
    # user_id present but not the expected nested-JSON-string shape: pass it
    # through rather than guessing or corrupting it.
    p = oauth_profile()
    body = json.dumps({"metadata": {"user_id": "plain-string-not-json"}}).encode()
    req = build_upstream_request(p, "tok", "POST", "/v1/messages", {}, body)
    assert req.body == body


def test_user_id_json_without_account_uuid_key_passes_through_unchanged():
    p = oauth_profile()
    inner = json.dumps({"session_id": "abc"})  # no account_uuid key at all
    body = json.dumps({"metadata": {"user_id": inner}}).encode()
    req = build_upstream_request(p, "tok", "POST", "/v1/messages", {}, body)
    assert req.body == body


def test_oversized_body_rejected():
    import pytest
    p = oauth_profile()
    with pytest.raises(RequestTooLarge):
        build_upstream_request(p, "tok", "POST", "/v1/messages", {}, b"x" * (MESSAGES_MAX_REQUEST_BYTES + 1))


def test_request_too_large_is_still_a_value_error_for_older_callers():
    assert issubclass(RequestTooLarge, ValueError)


def test_messages_api_limit_is_32mb_not_the_old_20mb():
    # Anthropic's documented Messages API limit. The old 20 MB cap rejected
    # image-heavy sessions the provider would have taken.
    assert MESSAGES_MAX_REQUEST_BYTES >= 32_000_000
    assert max_request_bytes(oauth_profile()) == MESSAGES_MAX_REQUEST_BYTES
    assert max_request_bytes(api_profile()) == MESSAGES_MAX_REQUEST_BYTES


def test_codex_limit_is_openais_50mb_payload():
    assert CODEX_MAX_REQUEST_BYTES >= 50_000_000
    assert max_request_bytes(Profile(id="c", name="C", kind="codex")) == CODEX_MAX_REQUEST_BYTES


def test_body_up_to_the_limit_builds_for_oauth_and_api():
    body = b"x" * MESSAGES_MAX_REQUEST_BYTES
    for p in (oauth_profile(), api_profile()):
        assert build_upstream_request(p, "tok", "POST", "/v1/messages", {}, body).body == body


def test_check_request_size_boundary():
    import pytest
    p = oauth_profile()
    check_request_size(p, b"x" * MESSAGES_MAX_REQUEST_BYTES)
    with pytest.raises(RequestTooLarge):
        check_request_size(p, b"x" * (MESSAGES_MAX_REQUEST_BYTES + 1))


def test_request_model_reads_the_top_level_model_field():
    body = json.dumps({"model": "claude-opus-5", "messages": []}).encode()
    assert request_model(body) == "claude-opus-5"


def test_request_model_returns_none_for_non_json_body():
    assert request_model(b"not json") is None


def test_request_model_returns_none_when_field_missing_or_not_a_string():
    assert request_model(json.dumps({"messages": []}).encode()) is None
    assert request_model(json.dumps({"model": 5}).encode()) is None


def test_rewrite_model_swaps_the_field_preserving_everything_else():
    body = json.dumps({"model": "claude-opus-5", "messages": [{"role": "user", "content": "hi"}]}).encode()
    rewritten = rewrite_model(body, "claude-sonnet-5")
    parsed = json.loads(rewritten)
    assert parsed["model"] == "claude-sonnet-5"
    assert parsed["messages"] == [{"role": "user", "content": "hi"}]


def test_rewrite_model_passes_through_non_json_body_unchanged():
    assert rewrite_model(b"not json", "claude-sonnet-5") == b"not json"


def test_rewrite_model_passes_through_body_without_model_field_unchanged():
    body = json.dumps({"messages": []}).encode()
    assert rewrite_model(body, "claude-sonnet-5") == body


def test_filter_response_headers_only_keeps_allowlist():
    headers = {
        "Anthropic-Ratelimit-Unified-5h-Utilization": "0.61",
        "Anthropic-Ratelimit-Unified-5h-Reset": "1787191800",
        "Set-Cookie": "should-never-pass-through",
        "X-Request-Id": "also-dropped",
    }
    filtered = filter_response_headers(headers)
    assert filtered == {
        "anthropic-ratelimit-unified-5h-utilization": "0.61",
        "anthropic-ratelimit-unified-5h-reset": "1787191800",
    }


# ---- Claude-side reasoning effort injection (output_config.effort) ----

def _body(**kw):
    base = {"model": "claude-fable-5-1", "messages": []}
    base.update(kw)
    return json.dumps(base).encode()


def test_claude_effort_is_injected_for_oauth_messages():
    req = build_upstream_request(oauth_profile(), "tok", "POST", "/v1/messages", {},
                                 _body(), claude_effort="xhigh")
    assert json.loads(req.body)["output_config"] == {"effort": "xhigh"}
    assert req.headers["Content-Length"] == str(len(req.body))


def test_claude_effort_is_injected_for_api_messages():
    req = build_upstream_request(api_profile(), "sk", "POST", "/v1/messages", {},
                                 _body(), claude_effort="high")
    assert json.loads(req.body)["output_config"]["effort"] == "high"


def test_claude_effort_merges_into_an_existing_output_config():
    body = _body(output_config={"format": {"type": "json"}})
    req = build_upstream_request(oauth_profile(), "tok", "POST", "/v1/messages", {},
                                 body, claude_effort="max")
    oc = json.loads(req.body)["output_config"]
    assert oc["effort"] == "max"
    assert oc["format"] == {"type": "json"}  # existing keys preserved


def test_claude_effort_none_leaves_the_body_untouched():
    body = _body()
    req = build_upstream_request(oauth_profile(), "tok", "POST", "/v1/messages", {},
                                 body, claude_effort=None)
    assert req.body == body
    assert "output_config" not in json.loads(req.body)


def test_claude_effort_is_not_injected_off_the_messages_path():
    body = _body()
    req = build_upstream_request(oauth_profile(), "tok", "POST", "/v1/count_tokens", {},
                                 body, claude_effort="high")
    assert "output_config" not in json.loads(req.body)


def test_claude_effort_and_account_uuid_rewrite_coexist():
    p = oauth_profile()
    body = json.dumps({
        "model": "claude-fable-5-1", "messages": [],
        "metadata": {"user_id": json.dumps({"account_uuid": "old", "session": "s"})},
    }).encode()
    req = build_upstream_request(p, "tok", "POST", "/v1/messages", {}, body, claude_effort="high")
    parsed = json.loads(req.body)
    assert parsed["output_config"]["effort"] == "high"
    assert json.loads(parsed["metadata"]["user_id"])["account_uuid"] == "acct-123"
    assert json.loads(parsed["metadata"]["user_id"])["session"] == "s"  # preserved


def test_claude_effort_passthrough_on_a_non_json_body():
    req = build_upstream_request(oauth_profile(), "tok", "POST", "/v1/messages", {},
                                 b"not json", claude_effort="high")
    assert req.body == b"not json"


# ---- which upstreams may be plain http -------------------------------------
# One rule, two enforcers: profiles.py refuses to SAVE a bad base_url and
# upstream.py refuses to SEND to one. They read the same module so a Profile
# can never be accepted and then rejected at request time.

from claude_unlimited import net_scope, upstream
from claude_unlimited.proxy import UpstreamRequest


@pytest.mark.parametrize("url,allow_http", [
    ("http://localhost:11434/v1/messages", True),
    ("http://192.168.1.50:5566/v1/messages", True),
    ("http://mac-mini.local:8000/v1/messages", True),     # an mDNS name
    ("http://api.example.com/v1/messages", True),         # any host: the user's call
    ("https://api.anthropic.com/v1/messages", False),
])
def test_https_always_and_http_when_the_request_allows_it(url, allow_http, monkeypatch):
    opened = {}

    class _Conn:
        def __init__(self, host, port, timeout=None):
            opened.update(host=host, port=port)

        def request(self, *a, **k):
            pass

        def getresponse(self):
            class _R:
                status = 200

                def getheaders(self):
                    return []

                def read(self, _n):
                    return b""
            return _R()

    monkeypatch.setattr(upstream.http.client, "HTTPConnection", _Conn)
    monkeypatch.setattr(upstream.http.client, "HTTPSConnection", _Conn)
    upstream.send(UpstreamRequest(method="POST", url=url, headers={}, body=b"{}", allow_http=allow_http))
    assert opened  # it got as far as opening a connection


def test_plain_http_is_refused_unless_the_request_allows_it():
    # Only an API profile's request carries allow_http; an OAuth token never
    # goes over plain http, whatever a hand-edited config says.
    with pytest.raises(ValueError):
        upstream.send(UpstreamRequest(method="POST", url="http://127.0.0.1/v1/messages",
                                      headers={}, body=b"{}"))


def test_only_an_api_profile_request_may_use_http():
    from claude_unlimited.config import Profile
    from claude_unlimited.proxy import build_upstream_request
    api = Profile(id="a", name="A", kind="api", base_url="http://mac-mini.local:8000")
    oauth = Profile(id="o", name="O", kind="oauth")
    assert build_upstream_request(api, "k", "POST", "/v1/messages", {}, b"{}").allow_http is True
    assert build_upstream_request(oauth, "t", "POST", "/v1/messages", {}, b"{}").allow_http is False


def test_the_save_rule_depends_on_the_profile_kind():
    for url in ("http://127.0.0.1:1234", "http://mac-mini.local:8000", "http://1.1.1.1",
                "https://api.anthropic.com"):
        net_scope.validate(url)                                   # API profile
    net_scope.validate("https://api.openai.com/v1", allow_http=False)
    with pytest.raises(net_scope.InvalidUpstreamURL):
        net_scope.validate("http://127.0.0.1:1234", allow_http=False)   # Codex


def test_a_dead_address_is_skipped_quickly_instead_of_eating_the_request_timeout(monkeypatch):
    # An address that never answers (IPv6 on a server listening on IPv4
    # only) used to hold the connect for the whole request timeout.
    import socket
    tried = []

    class _Sock:
        def __init__(self, family, kind, proto):
            self.family = family

        def settimeout(self, t):
            tried.append(("timeout", self.family, t))

        def bind(self, a):
            pass

        def connect(self, addr):
            if self.family == socket.AF_INET6:
                raise socket.timeout("timed out")

        def close(self):
            pass

    monkeypatch.setattr(upstream.socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::1", 5566, 0, 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.10", 5566)),
    ])
    monkeypatch.setattr(upstream.socket, "socket", _Sock)
    sock = upstream._connect(("mac-mini.local", 5566), 120)
    assert sock.family == socket.AF_INET
    assert ("timeout", socket.AF_INET6, upstream.CONNECT_TIMEOUT_SECONDS) in tried
    assert tried[-1] == ("timeout", socket.AF_INET, 120)   # the request keeps its full timeout


def test_every_upstream_connection_uses_the_fast_connect():
    conn = upstream.open_connection("http", "mac-mini.local", 5566, 120)
    assert conn._create_connection is upstream._connect
    assert upstream.open_connection("https", "api.anthropic.com", None, 120)._create_connection is upstream._connect


def test_ipv6_link_local_is_tried_last(monkeypatch):
    import socket
    order = []

    class _Sock:
        def __init__(self, family, kind, proto):
            pass

        def settimeout(self, t):
            pass

        def connect(self, addr):
            order.append(addr[0])
            raise OSError("refused")

        def close(self):
            pass

    monkeypatch.setattr(upstream.socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fe80::1", 5566, 0, 14)),
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::1", 5566, 0, 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.10", 5566)),
    ])
    monkeypatch.setattr(upstream.socket, "socket", _Sock)
    with pytest.raises(OSError):
        upstream._connect(("mac-mini.local", 5566), 120)
    assert order == ["2001:db8::1", "192.0.2.10", "fe80::1"]


def test_relay_passes_each_sse_event_on_as_it_arrives():
    # Over a real chunked response: read(CHUNK_SIZE) would wait for 64 KB, so
    # the first small event would only arrive when the stream ended. The
    # server holds the stream open until the relay has yielded that event.
    import http.server
    import threading

    first_seen = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for event, wait in ((b"data: one\n\n", True), (b"data: two\n\n", False)):
                self.wfile.write(b"%x\r\n%s\r\n" % (len(event), event))
                self.wfile.flush()
                if wait:
                    first_seen.wait(5)
            self.wfile.write(b"0\r\n\r\n")

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.handle_request, daemon=True).start()
    try:
        resp = upstream.send(UpstreamRequest(method="POST", url=f"http://127.0.0.1:{server.server_port}/v1/messages",
                                             headers={}, body=b"{}", allow_http=True), timeout=5)
        stream = iter(resp.body_chunks)
        assert next(stream) == b"data: one\n\n"
        first_seen.set()
        assert b"".join(stream) == b"data: two\n\n"
        resp.connection.close()
    finally:
        first_seen.set()
        server.server_close()


# --- what a provider is not sent -------------------------------------------------

def test_cookies_proxy_credentials_and_our_own_marker_stay_here():
    ours = {"Cookie": "a=b", "Proxy-Authorization": "Basic eA==", "X-Claude-Unlimited-Session": "s"}
    theirs = {"X-Claude-Code-Session-Id": "s-1", "anthropic-beta": "x"}
    for profile in (oauth_profile(), api_profile(base_url="https://gateway.example")):
        sent = build_upstream_request(profile, "sk-key-0001", "POST", "/v1/messages", {**ours, **theirs}, b"{}").headers
        assert not set(ours) & set(sent) and theirs.items() <= sent.items()


# ---- "Tell the model what was left out" (note_left_out) --------------------

_PDF = {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": "JVBERi0="}}
_URL_IMAGE = {"type": "image", "source": {"type": "url", "url": "https://example.com/a.png"}}
_BASE64_IMAGE = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}}
_TOOL = {"name": "get_time", "description": "the time", "input_schema": {"type": "object", "properties": {}}}


def _left_out():
    p = api_profile(base_url="http://127.0.0.1:11434")
    p.note_left_out = True
    return p


def _sent(profile, body, path="/v1/messages"):
    return json.loads(build_upstream_request(profile, "k", "POST", path, {}, body).body)


def _texts(blocks):
    return [block["text"] for block in blocks if block["type"] == "text"]


def test_off_by_default_a_pdf_a_url_image_and_a_forced_tool_go_out_as_they_are():
    body = _body(messages=[{"role": "user", "content": [_PDF, _URL_IMAGE]}], tools=[_TOOL],
                 tool_choice={"type": "tool", "name": "get_time"})
    req = build_upstream_request(api_profile(base_url="http://127.0.0.1:11434"), "k", "POST", "/v1/messages", {}, body)
    assert req.body == body


@pytest.mark.parametrize("in_a_tool_result", [False, True])
def test_a_pdf_becomes_a_note_that_says_it_was_left_out(in_a_tool_result):
    pdf = {"type": "tool_result", "tool_use_id": "t1", "content": [_PDF]} if in_a_tool_result else _PDF
    body = _body(system="Be brief.", messages=[{"role": "user", "content": [{"type": "text", "text": "read this"}, pdf]}])
    sent = _sent(_left_out(), body)
    blocks = sent["messages"][0]["content"]
    assert blocks[0] == {"type": "text", "text": "read this"} and sent["system"] == "Be brief."
    note = blocks[1]["content"][0] if in_a_tool_result else blocks[1]
    assert note["type"] == "text" and "PDF" in note["text"] and "left out" in note["text"]


def test_a_url_image_becomes_a_note_and_attached_images_stay():
    mark = {"type": "ephemeral"}
    body = _body(messages=[{"role": "user", "content": [{**_URL_IMAGE, "cache_control": mark}, _BASE64_IMAGE]}])
    blocks = _sent(_left_out(), body)["messages"][0]["content"]
    assert blocks[0]["type"] == "text" and "URL" in blocks[0]["text"] and "left out" in blocks[0]["text"]
    assert blocks[0]["cache_control"] == mark
    assert blocks[1] == _BASE64_IMAGE


def test_a_pdf_by_url_becomes_a_note_and_plain_text_documents_stay():
    by_url = {"type": "document", "source": {"type": "url", "url": "https://example.com/a.pdf"}}
    text = {"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": "the notes"}}
    base64_text = {"type": "document", "source": {"type": "base64", "media_type": "text/plain", "data": "aGVsbG8="}}
    blocks = _sent(_left_out(), _body(messages=[{"role": "user", "content": [by_url, text, base64_text]}]))[
        "messages"][0]["content"]
    assert blocks[0]["type"] == "text" and "PDF" in blocks[0]["text"]
    assert blocks[1:] == [text, base64_text]


@pytest.mark.parametrize("forced", [{"type": "tool", "name": "get_time"}, {"type": "any"}])
def test_a_forced_tool_becomes_a_sentence_in_the_system_prompt(forced):
    body = _body(system=[{"type": "text", "text": "Be brief.", "cache_control": {"type": "ephemeral"}}],
                 messages=[{"role": "user", "content": "hi"}], tools=[_TOOL], tool_choice=forced)
    sent = _sent(_left_out(), body)
    assert sent["tool_choice"] == {"type": "auto"} and sent["tools"] == [_TOOL]
    assert sent["system"][0] == {"type": "text", "text": "Be brief.", "cache_control": {"type": "ephemeral"}}
    sentence = sent["system"][1]["text"]
    assert "tool" in sentence and ("get_time" in sentence) == (forced["type"] == "tool")


def test_a_string_or_missing_system_prompt_takes_the_sentence_too():
    choice = {"type": "tool", "name": "get_time"}
    as_string = _sent(_left_out(), _body(system="Be brief.", messages=[], tools=[_TOOL], tool_choice=choice))
    assert as_string["system"] == "Be brief.\n\nCall the get_time tool now."
    without = _sent(_left_out(), _body(messages=[], tools=[_TOOL], tool_choice=choice))
    assert without["system"] == "Call the get_time tool now."


def test_a_forced_tool_keeps_the_rest_of_its_choice():
    body = _body(messages=[], tools=[_TOOL],
                 tool_choice={"type": "tool", "name": "get_time", "disable_parallel_tool_use": True})
    assert _sent(_left_out(), body)["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}


@pytest.mark.parametrize("choice", [{"type": "auto"}, {"type": "none"}, {"type": "auto", "disable_parallel_tool_use": True}])
def test_a_tool_choice_that_is_not_forced_is_left_alone(choice):
    body = _body(messages=[{"role": "user", "content": "hi"}], tools=[_TOOL], tool_choice=choice)
    assert build_upstream_request(_left_out(), "k", "POST", "/v1/messages", {}, body).body == body


def test_only_an_api_profile_that_turned_it_on_is_rewritten():
    body = _body(messages=[{"role": "user", "content": [_PDF]}], tools=[_TOOL], tool_choice={"type": "tool", "name": "get_time"})
    oauth = oauth_profile()
    oauth.note_left_out = True
    for profile, rewritten in ((oauth, False), (_left_out(), True)):
        assert (build_upstream_request(profile, "k", "POST", "/v1/messages", {}, body).body != body) is rewritten


def test_a_body_that_is_not_json_or_not_for_a_turn_comes_back_as_it_was():
    p = _left_out()
    assert build_upstream_request(p, "k", "POST", "/v1/messages", {}, b"not json").body == b"not json"
    body = _body(messages=[{"role": "user", "content": [_PDF]}])
    assert build_upstream_request(p, "k", "POST", "/v1/messages/count_tokens", {}, body).body == body


def test_the_length_of_a_rewritten_body_is_sent_and_an_untouched_one_is_not_rebuilt():
    changed = build_upstream_request(_left_out(), "k", "POST", "/v1/messages", {},
                                     _body(messages=[{"role": "user", "content": [_PDF]}]))
    assert changed.headers["Content-Length"] == str(len(changed.body))
    for untouched in (json.dumps({"model": "m", "messages": [{"role": "user", "content": "hi"}]},
                                 separators=(",", ":")).encode(), b'{"model":"m"}',
                      b'{"model":"m","messages":"hi"}', b'{"model":"m","messages":5}',
                      b'{"model":"m","messages":[1,{},{"content":"hi"},{"content":["x"]}]}'):
        assert build_upstream_request(_left_out(), "k", "POST", "/v1/messages", {}, untouched).body == untouched


def test_a_note_keeps_the_letters_and_half_a_surrogate_pair_goes_out_as_an_escape():
    text = '{"messages": [{"role": "user", "content": [{"type": "text", "text": "Zażółć 你好%s"}, %s]}]}'
    for extra in ("", "\\ud83d"):
        body = (text % (extra, json.dumps(_PDF))).encode()
        sent = build_upstream_request(_left_out(), "k", "POST", "/v1/messages", {}, body).body
        assert json.loads(sent)["messages"][0]["content"][0] == json.loads(body)["messages"][0]["content"][0]
        assert b"left out" in sent and ("你好".encode() in sent) == (not extra)


# ---- answers the provider breaks off ---------------------------------------

_BEGUN = (b'event: message_start\ndata: {"type":"message_start","message":{"stop_reason":null}}\n\n'
          b'event: content_block_delta\ndata: {"type":"content_block_delta","delta":{"text":"half an ans"}}\n\n')
_ENDED = (b'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"end_turn"}}\n\n'
          b'event: message_stop\ndata: {"type":"message_stop"}\n\n')
_HALF_EVENT = b'event: content_block_delta\ndata: {"type":"content_blo'


def _relayed(raw_response: bytes, path: str = "/v1/messages") -> bytes:
    """What the relay yields for one raw HTTP response that the server sends
    before it closes the connection."""
    import socket
    import threading

    listener = socket.create_server(("127.0.0.1", 0))

    def serve():
        conn, _ = listener.accept()
        with conn:
            request = b""
            while not request.endswith(b"\r\n\r\n{}"):   # closing on unread bytes resets the connection
                request += conn.recv(65536)
            conn.sendall(raw_response)

    threading.Thread(target=serve, daemon=True).start()
    try:
        resp = upstream.send(UpstreamRequest(
            method="POST", url=f"http://127.0.0.1:{listener.getsockname()[1]}{path}",
            headers={}, body=b"{}", allow_http=True), timeout=5)
        try:
            return b"".join(resp.body_chunks)
        finally:
            resp.connection.close()
    finally:
        listener.close()


def _response(framing: str, body: bytes, content_type: str = "text/event-stream") -> bytes:
    head = f"HTTP/1.1 200 OK\r\nContent-Type: {content_type}\r\n".encode()
    if framing == "chunked":
        return head + b"Transfer-Encoding: chunked\r\n\r\n%x\r\n%s\r\n" % (len(body), body)   # no last chunk
    if framing == "length":
        return head + b"Content-Length: %d\r\n\r\n%s" % (len(body) + 500, body)
    return head + b"Connection: close\r\n\r\n" + body


@pytest.mark.parametrize("framing", ["chunked", "length", "until close"])
def test_a_stream_that_breaks_off_ends_with_an_error_event(framing):
    """The client got its 200 and half an answer, and then nothing: no
    message_stop, and no word that the rest is missing."""
    import json
    out = _relayed(_response(framing, _BEGUN + _HALF_EVENT))
    assert out.startswith(_BEGUN)
    # The unfinished event is dropped: glued to it, the error would be no event.
    event, data = out[len(_BEGUN):].decode().strip().split("\n")
    assert event == "event: error"
    payload = json.loads(data.removeprefix("data: "))
    assert (payload["type"], payload["error"]["type"]) == ("error", "api_error")
    assert "before the answer was complete" in payload["error"]["message"]


@pytest.mark.parametrize("framing", ["chunked", "length", "until close"])
@pytest.mark.parametrize("body", [
    _BEGUN + _ENDED,
    (_BEGUN + _ENDED).replace(b"\n", b"\r\n"),
    _BEGUN + _ENDED[:-1],                                # the last blank line is missing
    _BEGUN + b'event: error\ndata: {"type":"error","error":{"type":"overloaded_error"}}\n\n',
])
def test_a_stream_that_is_whole_is_relayed_byte_for_byte(framing, body):
    assert _relayed(_response(framing, body)) == body


def test_a_text_that_quotes_the_end_of_a_stream_does_not_end_it():
    quoted = b'event: content_block_delta\ndata: {"type":"content_block_delta","delta":{"text":"{\\"type\\":\\"message_stop\\"}"}}\n\n'
    assert b"event: error" in _relayed(_response("until close", _BEGUN + quoted))


def test_a_content_type_in_capitals_is_an_event_stream_as_well():
    assert b"event: error" in _relayed(_response("until close", _BEGUN, "Text/Event-Stream; Charset=UTF-8"))


def test_an_event_stream_that_is_not_a_turns_is_not_judged_by_its_events():
    assert _relayed(_response("until close", _BEGUN), path="/v1/other") == _BEGUN


def test_a_json_body_shorter_than_announced_raises():
    with pytest.raises(upstream.http.client.IncompleteRead):
        _relayed(_response("length", b'{"content": [{"ty', "application/json"))
